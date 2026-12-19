"""Outbound Home Assistant bridge with an opt-in, locally bounded switch pilot."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import logging
import os
import re
from pathlib import Path
import secrets
import tempfile
from urllib.parse import urlsplit
from uuid import uuid4
from typing import Literal
import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("smartiflex.bridge")
logger.setLevel(logging.INFO)
_handler = logging.StreamHandler()
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(_handler)
logger.propagate = False
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
STATE_PATH = DATA_DIR / "state.json"
CSRF = secrets.token_urlsafe(32)
VERSION = "0.9.17"
HOUR = 3600
MAX_DURATION_SECONDS = 4 * HOUR
CLOUD_URL = "https://flex.smarti.dev"
runtime = {"connection": "UNKNOWN", "last_sync": None, "error": None, "cloud_control_enabled": False, "active_dispatch_ids": [], "control_lease_at": None, "execution_notifications": [], "execution_notifications_checked_at": None, "execution_notifications_available": True}
state_lock = asyncio.Lock()
control_lock = asyncio.Lock()
blocked_local_ids = set()


def utcnow():
    return datetime.now(timezone.utc)


def execution_notifications(payload):
    """Bound display-only notices; never pass commands or credentials into the UI."""
    incoming = payload.get("execution_notifications", [])
    if not isinstance(incoming, list):
        return []
    result, seen = [], set()
    for item in incoming:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k] for k in ("id", "title", "message")):
            continue
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        notice = {key: str(item.get(key) or "")[:limit] for key, limit in (
            ("id", 200), ("state", 80), ("severity", 40), ("title", 240), ("message", 2000),
            ("period_from", 80), ("period_to", 80), ("contract_name", 240))}
        notice["incident"] = item.get("incident") is True
        devices = item.get("devices") if isinstance(item.get("devices"), list) else []
        notice["devices"] = [{"id": str(d.get("id") or "")[:200], "device_name": str(d.get("device_name") or "")[:240]}
                             for d in devices[:100] if isinstance(d, dict)]
        result.append(notice)
        if len(result) == 20:
            break
    return result


def update_execution_notifications(payload):
    available = payload.get("execution_notifications_available") is not False
    runtime["execution_notifications_available"] = available
    if available:
        runtime["execution_notifications"] = execution_notifications(payload)
        runtime["execution_notifications_checked_at"] = utcnow().isoformat()


def parse_time(value):
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("Timezone required")
    return t.astimezone(timezone.utc)


def duration_setting(seconds):
    """Normalize saved choices only. A live command retains its own expiry."""
    if type(seconds) is not int or seconds <= 0:
        return seconds
    return max(HOUR, min(MAX_DURATION_SECONDS, seconds // HOUR * HOUR))


class StateUnavailable(ValueError):
    """No trustworthy configuration. The independent restore journal is still usable."""


STORAGE_ERROR = ("SMARTi Flex kan ikke lese det lokale oppsettet. Ny styring og paring er stanset. "
                 "Kontroller enhetene i Home Assistant. Gjenopprett SMARTi Flex fra en fungerende "
                 "sikkerhetskopi i Home Assistant fra før feilen. Ikke slett appen.")
STORAGE_IO_ERROR = ("SMARTi Flex får ikke lest eller lagret oppsettet. Ny styring og paring er stanset. "
                    "Kontroller enhetene og ledig lagringsplass i Home Assistant. Appen prøver igjen automatisk.")


def storage_failure(message):
    if runtime.get("error") != message:
        logger.error("%s", message)
    runtime.update(connection="OFFLINE", error=message, cloud_control_enabled=False,
                   active_dispatch_ids=[], market_dispatch_ids=[], control_lease_at=None,
                   execution_notifications=[], execution_notifications_checked_at=None)
    return StateUnavailable(message)


def optional_bytes(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def digest(data):
    return hashlib.sha256(data).hexdigest().encode("ascii")


def validate_state(state):
    if (not isinstance(state, dict) or not isinstance(state.get("bindings"), list)
            or not isinstance(state.get("processed", {}), dict)
            or not isinstance(state.get("discarded_recovery_ids", []), list)
            or any(not valid_uuid(k) for k in state.get("discarded_recovery_ids", []))
            or state.get("portal_managed", 2) not in (1, 2)
            or any(not isinstance(state.get(k, ""), str) for k in ("token", "installation_id", "cloud_url"))):
        raise ValueError("Invalid configuration")
    ids = set()
    for binding in state["bindings"]:
        if (not isinstance(binding, dict) or not isinstance(binding.get("local_id"), str)
                or not binding["local_id"] or binding["local_id"] in ids
                or not isinstance(binding.get("entity_id", ""), str)
                or type(binding.get("recovery_version", 0)) is not int or binding.get("recovery_version", 0) < 0
                or not isinstance(binding.get("pending_consent", {}), dict)
                or ("pending_consent" in binding and type(binding["pending_consent"].get("enabled")) is not bool)
                or any(type(binding[k]) is not bool for k in ("control_consent", "local_enabled",
                       "physical_control_enabled", "pending_remove", "needs_sync", "recovery_hold",
                       "registration_conflict", "confirmed_new") if k in binding)):
            raise ValueError("Invalid binding")
        ids.add(binding["local_id"])
    return state


def require_unreadable(data):
    # Either file could contain a newer revocation after an interrupted save
    # or a downgrade. Never replace a different, syntactically complete JSON.
    if data is None:
        return
    try:
        json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return
    raise ValueError("Conflicting configurations")


def recover_legacy_whitespace(data):
    # A tab is legal between tokens, but forbidden inside JSON strings.
    # Accept only missing separator spaces in the exact old encoder format.
    # Never invent a missing value or complete a truncated document.
    candidate = validate_state(json.loads(data.replace(b"\0", b"\t")))
    if candidate.get("portal_managed") != 2 or json.dumps(candidate, allow_nan=False).encode() != data.replace(b"\0", b" "):
        raise ValueError("Incomplete legacy configuration")
    atomic_bytes(STATE_PATH.with_name("state.corrupt.json"), data)
    save_state(candidate)
    runtime["storage_recovered"] = True
    logger.warning("Recovered legacy configuration with damaged JSON whitespace")
    return candidate


def read_snapshot():
    primary = optional_bytes(STATE_PATH)
    backup_path = STATE_PATH.with_name("state.backup.json")
    checksum_path = STATE_PATH.with_name("state.sha256")
    checksum = optional_bytes(checksum_path)
    backup = optional_bytes(backup_path)
    if backup is None and checksum is None:
        if primary is None:
            return None
        # Pre-0.9.15 installations have only state.json. Do not change a
        # healthy file on upgrade or attempt to infer a missing value.
        try:
            state = validate_state(json.loads(primary))
        except json.JSONDecodeError:
            if b"\0" in primary:
                return recover_legacy_whitespace(primary)
            raise
        atomic_bytes(backup_path, primary)
        atomic_bytes(checksum_path, digest(primary))
        return state
    primary_digest = digest(primary) if primary is not None else None
    if primary is not None and (checksum == primary_digest or primary == backup):
        # Identical copies complete a save interrupted before the checksum rename.
        state = validate_state(json.loads(primary))
        if backup != primary:
            require_unreadable(backup)
            atomic_bytes(backup_path, primary)
        if checksum != primary_digest:
            atomic_bytes(checksum_path, primary_digest)
        return state
    if backup is None or checksum != digest(backup):
        raise ValueError("No verified snapshot")
    state = validate_state(json.loads(backup))
    require_unreadable(primary)
    if primary is not None:
        atomic_bytes(STATE_PATH.with_name("state.corrupt.json"), primary)
    atomic_bytes(STATE_PATH, backup)
    runtime["storage_recovered"] = True
    logger.warning("Restored local configuration from verified mirror")
    return state


def load_state():
    try:
        state = read_snapshot()
    except OSError:
        raise storage_failure(STORAGE_IO_ERROR) from None
    except (ValueError, RecursionError):
        raise storage_failure(STORAGE_ERROR) from None
    if runtime.get("error") in (STORAGE_ERROR, STORAGE_IO_ERROR):
        runtime["error"] = None
    if state is None:
        return {"bindings": [], "processed": {}}
    legacy = state.get("portal_managed") != 2
    repaired = legacy
    for binding in state.get("bindings", []):
        if binding.get("recovery_hold") or binding.get("registration_conflict"):
            # Only an acknowledged edit can release a recovered mapping.
            binding.update(local_enabled=False, physical_control_enabled=False)
            continue
        # Older repair paths must not reopen a disconnected or revoked binding.
        can_restore_permission = bool(state.get("token") and not binding.get("pending_consent")
            and binding.get("control_consent", True) and not binding.get("pending_remove")
            and binding.get("entity_id", "").startswith(("switch.", "climate.")))
        if legacy:
            binding.update(local_enabled=not binding.get("pending_remove"),
                           physical_control_enabled=can_restore_permission, portal_managed=True)
        if binding.get("revision") and not binding.get("edit_permission_repaired") and not binding.get("pending_remove"):
            binding["physical_control_enabled"] = can_restore_permission
            binding["edit_permission_repaired"] = True
            repaired = True
        # No configuration replay, new grant or revision. A queued revocation
        # keeps its request ID and version, including while disconnected.
        for settings in (binding, binding.get("pending_consent")):
            if settings and "max_duration_seconds" in settings:
                seconds = settings["max_duration_seconds"]
                normalized = duration_setting(seconds)
                if normalized != seconds:
                    settings["max_duration_seconds"] = normalized
                    repaired = True
    if repaired:
        state["portal_managed"] = 2
        save_state(state)
    return state


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def save_state(state):
    try:
        data = json.dumps(validate_state(state), allow_nan=False, separators=(",", ":")).encode()
        # Replace the mirror BEFORE committing a new primary. An interrupted
        # write must never leave an old grant eligible for recovery.
        atomic_bytes(STATE_PATH.with_name("state.backup.json"), data)
        atomic_bytes(STATE_PATH, data)
        atomic_bytes(STATE_PATH.with_name("state.sha256"), digest(data))
    except OSError:
        raise storage_failure(STORAGE_IO_ERROR) from None
    except (ValueError, TypeError, RecursionError):
        raise storage_failure(STORAGE_ERROR) from None


def load_control():
    path = STATE_PATH.with_name("control.json")
    return json.loads(path.read_text()) if path.exists() else {"commands": {}, "outbox": []}


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def read_legacy_field(decoder, text, key, pos):
    try:
        return decoder.raw_decode(text, pos)
    except json.JSONDecodeError as error:
        # Skip a whole display cache with a missing scalar. Verify its other
        # delimiters using the JSON parser. The cache itself is discarded.
        if (key not in ("portal_consent", "control_status", "ha_status")
                or error.pos <= pos or error.msg != "Expecting value"):
            raise
        end = re.compile(r"[\x00\s]*(?=[,}\]])").match(text, error.pos)
        if not end:
            raise
        patched = text[:error.pos] + "null" + text[end.end():]
        cache, after = decoder.raw_decode(patched, pos)
        if not isinstance(cache, dict) or after <= error.pos + 4:
            raise
        return None, after + len(text) - len(patched)


def legacy_rows(text):
    """Walk the old encoder's array from its start, never search for devices in arbitrary text."""
    prefix = '{"bindings": ['
    if not text.startswith(prefix):
        return [], True
    decoder = json.JSONDecoder(object_pairs_hook=unique_fields)
    rows, pos = [], len(prefix)
    while text.startswith("{", pos):
        row = {}
        pos += 1
        while True:
            try:
                key, pos = decoder.raw_decode(text, pos)
                if not isinstance(key, str) or key in row or not text.startswith(": ", pos):
                    raise ValueError("Unknown binding format")
                pos += 2
                value, pos = read_legacy_field(decoder, text, key, pos)
            except json.JSONDecodeError:
                return rows + [row], True
            row[key] = value
            if text.startswith("}", pos):
                rows.append(row)
                pos += 1
                break
            if not text.startswith(", ", pos):
                return rows, True
            pos += 2
        if text.startswith("]", pos):
            return rows, False
        if not text.startswith(", ", pos):
            break
        pos += 2
    return rows, True


def valid_uuid(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value))


def recovery_binding(row, *, from_cloud=False):
    # Whitelist identity and display fields only. No old secrets, device
    # commands, queued grants, revisions or server permissions are reused.
    if not isinstance(row, dict) or row.get("pending_remove") or not all(valid_uuid(row.get(k)) for k in ("local_id", "device_id")):
        return None
    if from_cloud:
        version = row.get("consent_version")
        if type(version) is not int or version < 0:
            return None
        # Only the person in HA can identify the local switch and sensor.
        mapping = {"entity_id": "", "power_entity": "", "recovery_version": version}
    else:
        if not all(isinstance(row.get(k), str) and 0 < len(row[k]) <= 200
                   and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", row[k]) for k in ("entity_id", "power_entity")):
            return None
        if not row["entity_id"].startswith(("switch.", "climate.", "number.")):
            return None
        mapping = {k: row[k] for k in ("entity_id", "power_entity")}
    name = row.get("name")
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 120:
        return None
    watts = row.get("estimated_w")
    duration = row.get("max_duration_seconds")
    return {**mapping, **{k: row[k] for k in ("name", "device_id", "local_id")},
            "estimated_w": watts if type(watts) is int and 0 < watts <= 1_000_000 else None,
            "kind": row.get("kind") if isinstance(row.get("kind"), str) and re.fullmatch(r"[A-Z_]{1,32}", row["kind"]) else None,
            "max_duration_seconds": duration if type(duration) is int and duration in (3600, 7200, 10800, 14400) else HOUR,
            "local_enabled": False, "control_consent": False, "physical_control_enabled": False,
            "portal_managed": True, "recovery_hold": True}


def offer_cloud_devices(state, rows):
    reported = set()
    if not isinstance(rows, list):
        return reported
    # An interrupted registration may already have committed in the cloud.
    # Let the normal idempotent retry obtain its server ID. Never replace a
    # retained mapping, pending removal or unacknowledged configuration.
    known_local = {b["local_id"]: b for b in state["bindings"]}
    known_server = {b.get("device_id") for b in state["bindings"]}
    known_server.update(state.get("discarded_recovery_ids", []))
    for row in rows:
        candidate = recovery_binding(row, from_cloud=True)
        if not candidate:
            continue
        reported.add(candidate["local_id"])
        existing = known_local.get(candidate["local_id"])
        if (existing and existing.get("device_id") == candidate["device_id"]
                and existing.get("recovery_hold") and "recovery_version" not in existing):
            # A local recovery from 0.9.16 predates version checks. A pending
            # grant cannot be upgraded to a newer consent without review.
            if existing.get("needs_sync"):
                existing.update(needs_sync=False, control_consent=False, recovery_conflict=True)
            existing["recovery_version"] = candidate["recovery_version"]
        if candidate["local_id"] in known_local or candidate["device_id"] in known_server:
            continue
        state["bindings"].append(candidate)
        known_local[candidate["local_id"]] = candidate
        known_server.add(candidate["device_id"])
    return reported


def requires_new_confirmation(state):
    return bool(state.get("discarded_recovery_ids") or state.get("unresolved_recovery")) or any(
        b.get("recovery_hold") for b in state["bindings"])


def recovery_installation(text, bindings, journal):
    commands = list(journal["commands"].values())
    if any(c["state"] not in ("RESTORED", "REJECTED") for c in commands):
        return None
    known = {c["installation_id"] for c in commands + journal["outbox"] if c.get("installation_id")}
    # The old file ended with the connection fields after the simulation log.
    # A truncated file can instead be tied to an installation by an exact
    # three-way match with a completed local command.
    tail = text.rpartition(', "cloud_url": ')
    if tail[1] and len(tail[2]) < 1024 and tail[2].endswith("}"):
        try:
            connection = json.loads('{"cloud_url": ' + tail[2], object_pairs_hook=unique_fields)
        except json.JSONDecodeError:
            connection = {}
        if (connection.get("cloud_url") == CLOUD_URL and valid_uuid(connection.get("installation_id"))
                and set(connection) <= {"cloud_url", "installation_id", "portal_managed", "token"}):
            site = connection["installation_id"]
            return site if not known or known == {site} else None
    if len(known) == 1:
        site = next(iter(known))
        ids = {(b["local_id"], b["device_id"], b["entity_id"]) for b in bindings}
        if valid_uuid(site) and any(c.get("installation_id") == site and
                (c.get("local_id"), c.get("device_id"), c.get("entity_id")) in ids for c in commands):
            return site
    return None


def inspect_legacy(journal):
    """Report a safe diagnostic and a local preview. Reading never changes a file."""
    try:
        if any(optional_bytes(STATE_PATH.with_name(name)) is not None
               for name in ("state.backup.json", "state.sha256")):
            return "En lagret kopi kan ikke bekreftes. Begge filene er bevart.", None
        original = STATE_PATH.read_bytes()
        text = original.decode("utf-8", errors="replace")
        try:
            json.loads(text)
        except json.JSONDecodeError as error:
            problem = ("Filen slutter midt i oppsettet" if error.pos == len(text)
                       else "Uleselige data i oppsettet")
            diagnostic = f"{problem} ved tegn {error.pos + 1} ({len(original)} byte)."
        else:
            return "Oppsettet har et ukjent format.", None
        if len(original) > 16 * 1024 * 1024:
            return diagnostic, None
        rows, partial = legacy_rows(text)
        bindings = [b for row in rows if (b := recovery_binding(row))]
        if not bindings:
            return diagnostic + " Ingen komplette enhetskoblinger funnet.", None
        for field in ("local_id", "device_id", "entity_id", "power_entity"):
            if len({b[field] for b in bindings}) != len(bindings):
                return diagnostic + " Flere enheter har samme kobling.", None
        site = recovery_installation(text, bindings, journal)
        if not site:
            return diagnostic + " Kan ikke bekrefte opprinnelig anlegg eller avsluttet styring.", None
        key = hmac.digest(CSRF.encode(), original + site.encode(), "sha256").hex()
        preview = {"key": key, "partial": partial or len(bindings) != len(rows),
                   "devices": [{k: b[k] for k in ("name", "entity_id", "power_entity")} for b in bindings]}
        candidate = {"portal_managed": 2, "installation_id": site, "bindings": bindings, "processed": {}}
        return diagnostic, (preview, candidate, original)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return "Kan ikke bekrefte enhetskoblingene i den lokale filen.", None


def save_control(journal):
    # Never discard an unresolved restore or an unacknowledged result.
    pending = {r["command_id"] for r in journal["outbox"]}
    completed = [key for key, value in journal["commands"].items() if value["state"] in ("RESTORED", "REJECTED") and key not in pending]
    for key in completed[:-1000]:
        del journal["commands"][key]
    atomic_bytes(STATE_PATH.with_name("control.json"), json.dumps(journal).encode())


def queue_control_result(journal, command_id, status, error=None, **evidence):
    result = {"status": status, "evidence": evidence}
    if error:
        result["error"] = error
    entry = journal["commands"][command_id]
    entry["result"] = result
    if not any(item["command_id"] == command_id and item["result"] == result for item in journal["outbox"]):
        journal["outbox"].append({"id": str(uuid4()), "command_id": command_id, "installation_id": entry.get("installation_id"), "result": result})


def cloud_control_current():
    try:
        return runtime.get("cloud_control_enabled") is True and 0 <= (utcnow() - parse_time(runtime["control_lease_at"])).total_seconds() <= 45
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def locally_permitted(binding, journal):
    return bool(not binding.get("recovery_hold") and binding.get("physical_control_enabled") is True and binding.get("local_enabled") and not binding.get("needs_sync")
        and binding.get("local_id") not in blocked_local_ids and binding.get("entity_id", "").startswith(("switch.", "climate."))
        and not any(c["state"] == "RESTORE_FAILED" and (c.get("local_id") == binding.get("local_id") or c.get("entity_id") == binding.get("entity_id")) for c in journal["commands"].values()))


def control_ready(binding, entity, journal):
    return bool(locally_permitted(binding, journal) and entity and (entity.get("state") == "on" if binding.get("entity_id", "").startswith("switch.") else entity.get("state") not in (None, "off", "unknown", "unavailable") and "off" in entity.get("attributes", {}).get("hvac_modes", []))
        and not any(c["state"] not in ("RESTORED", "REJECTED") and (c.get("local_id") == binding.get("local_id") or c.get("entity_id") == binding.get("entity_id")) for c in journal["commands"].values()))



def cloud_url(value):
    value = value.strip()
    parsed = urlsplit(value)
    local_test = parsed.scheme == "http" and os.getenv("SMARTIFLEX_ALLOW_LOCAL_HTTP") == "1" and parsed.hostname in ("localhost", "127.0.0.1")
    if parsed.hostname in ("localhost", "127.0.0.1", "::1") and not local_test:
        raise ValueError("localhost peker på Home Assistant-appen selv. Bruk HTTPS-adressen til SMARTi-backenden på Macen eller serveren.")
    if parsed.hostname and parsed.hostname.endswith(".ui.nabu.casa"):
        raise ValueError("Dette er Home Assistants Nabu Casa-adresse. Bruk HTTPS-adressen til SMARTi Flex-backenden i stedet.")
    if (parsed.scheme != "https" and not local_test) or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("Bruk en HTTPS-adresse uten sti, brukernavn eller parametere")
    return value.rstrip("/")


def power_sample(entity, max_age=45, hold=False):
    """Preserve sensor time; held states get a separate HA check time."""
    try:
        value = Decimal(entity["state"])
        unit = entity.get("attributes", {}).get("unit_of_measurement")
        if not value.is_finite() or unit not in ("W", "kW"):
            return None
        value *= 1000 if unit == "kW" else 1
        observed = parse_time(entity.get("last_reported") or entity["last_updated"])
        if (utcnow() - observed).total_seconds() < -10 or (not hold and (utcnow() - observed).total_seconds() > max_age):
            return None
        watts = int(value.to_integral_value())
        if abs(watts) > 10_000_000:
            return None
        return {"power_w": watts, "observed_at": observed.isoformat(), **({"checked_at": utcnow().isoformat()} if hold else {})}
    except (KeyError, ValueError, InvalidOperation, TypeError, AttributeError):
        return None


def reporting_mode(entity, previous=None):
    """Infer reports vs value changes, never use elapsed time to infer cadence.

    A periodic sensor can stall, and an on-change sensor can change just now.
    Classification is diagnostic only; measurement freshness is checked separately.
    Older HA integrations may not supply enough evidence yet.
    """
    previous = previous or {}
    try:
        observed = parse_time(entity.get('last_reported') or entity['last_updated'])
        changed = parse_time(entity['last_changed']) if entity.get('last_changed') else None
        updated = parse_time(entity['last_updated']) if entity.get('last_updated') else None
        if observed > utcnow() + timedelta(seconds=10):
            return 'unknown'
        # last_reported also advances when HA receives the same value again.
        if (updated and observed > updated) or (changed and observed > changed):
            return 'periodic'
        previous_observed = previous.get('sensor_observed_at')
        if previous_observed and observed > parse_time(previous_observed):
            if Decimal(entity['state']) == Decimal(previous['sensor_state']):
                return 'periodic'
        if previous.get('detected_reporting_mode') == 'periodic':
            return 'periodic'
        if changed and observed == changed:
            return 'on_change'
    except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
        pass
    return previous.get('detected_reporting_mode', 'unknown')


def sensor_observation(entity, previous=None):
    """Keep physical state changes distinct from HA reports and bridge checks."""
    previous = previous or {}
    observed = entity.get('last_reported') or entity.get('last_updated')
    changed = previous.get('sensor_value_changed_at')
    try:
        if entity.get('last_changed') and parse_time(entity['last_changed']) <= parse_time(observed):
            changed = parse_time(entity['last_changed']).isoformat()
        elif previous.get('sensor_state') is not None and Decimal(entity['state']) != Decimal(previous['sensor_state']):
            changed = parse_time(observed).isoformat()
    except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
        pass
    return {'reporting_mode': 'auto', 'detected_reporting_mode': reporting_mode(entity, previous),
            'sensor_state': str(entity.get('state', 'ukjent'))[:100],
            'sensor_unit': entity.get('attributes', {}).get('unit_of_measurement', ''),
            'sensor_observed_at': observed, 'sensor_value_changed_at': changed}


async def sensor_insight(entity_id):
    entities = {e['entity_id']: e for e in await ha_states()}
    entity = entities.get(entity_id)
    if not entity or entity.get('attributes', {}).get('unit_of_measurement') not in ('W', 'kW'):
        raise HTTPException(422, 'Velg en effektsensor i W eller kW.')
    end = utcnow()
    start = end - timedelta(days=365)
    result = {'reporting_mode': reporting_mode(entity), 'suggested_w': None,
              'period_from': start.isoformat(), 'period_to': end.isoformat(), 'periods': 0,
              'message': 'Ingen egnet historikk. Oppgi maksimal effekt manuelt.'}
    token = os.getenv('SUPERVISOR_TOKEN')
    if not token:
        return result
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            response = await client.post('http://supervisor/core/api/services/recorder/get_statistics',
                params={'return_response': ''}, headers={'Authorization': f'Bearer {token}'},
                json={'statistic_ids': [entity_id], 'start_time': start.isoformat(), 'end_time': end.isoformat(),
                      'period': 'day', 'types': ['max'], 'units': {'power': 'W'}})
            response.raise_for_status()
            rows = response.json().get('service_response', {}).get('statistics', {}).get(entity_id, [])
        values = []
        for row in rows:
            value = row.get('max')
            if value is None or isinstance(value, bool):
                continue
            value = Decimal(str(value))
            if value.is_finite() and 0 < value <= 1_000_000:
                values.append(value)
        if values:
            result.update(suggested_w=int(max(values).to_integral_value(rounding='ROUND_CEILING')),
                          periods=len(values), message='Forslag fra høyeste registrerte effekt i tilgjengelig historikk siste 365 dager. Kontroller før du lagrer; dette er ikke nødvendigvis merkeskilteffekt.')
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, InvalidOperation):
        result['message'] = 'Kunne ikke hente egnet langtidshistorikk. Oppgi maksimal effekt manuelt.'
    return result


def measurement_status(entity):
    if not entity:
        return "Fant ikke effektsensoren. Velg en ny under Rediger."
    if entity.get("state") in ("unknown", "unavailable", None):
        return "Effektsensoren er utilgjengelig i Home Assistant."
    if entity.get("attributes", {}).get("unit_of_measurement") not in ("W", "kW"):
        return "Sensoren må vise effekt i W eller kW."
    return "Ingen gyldig måling fra siste døgn. Kontroller verdien og oppdateringene i Home Assistant."


def evaluate_command(command, binding, consent, *, physical_enabled=False):
    """Validate local and server permission before any service is called."""
    if not binding or binding.get("recovery_hold") or not binding.get("local_enabled") or binding.get("needs_sync"):
        return {"status": "REJECTED", "error": "Local participation is disabled"}
    if not consent or not consent.get("enabled") or consent.get("consent_version") != command.get("consent_version"):
        return {"status": "REJECTED", "error": "Consent changed or is unavailable"}
    try:
        end, start = parse_time(command["expires_at"]), parse_time(command["period_from"])
        # Always honor a stricter live server limit during a staged upgrade.
        server_limit = consent["constraints"]["max_duration_seconds"]
        if type(server_limit) is not int:
            raise ValueError("Invalid server limit")
        limit = min(server_limit, duration_setting(server_limit))
        if not binding.get("portal_managed"):
            limit = min(limit, binding["max_duration_seconds"])
        if end <= utcnow() or start > utcnow() or not 0 < (end-start).total_seconds() <= limit:
            return {"status": "REJECTED", "error": "Command timing exceeds local constraints"}
    except (KeyError, ValueError, TypeError, AttributeError):
        return {"status": "REJECTED", "error": "Invalid command timing"}
    if command.get("command") == "VERIFY_CONNECTION" and command.get("simulation") is True:
        return {"status": "SIMULATED"}
    if (command.get("command") == "REDUCE_LOAD" and command.get("simulation") is False
        and physical_enabled is True and binding.get("physical_control_enabled") is True and binding.get("local_id") not in blocked_local_ids
        and binding.get("entity_id", "").startswith(("switch.", "climate."))):
        return {"status": "READY"}
    return {"status": "REJECTED", "error": "Physical control is not permitted for this device"}


async def ha_states():
    token = os.getenv("SUPERVISOR_TOKEN")
    if not token:
        raise ValueError("Supervisor access is not available")
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        response = await client.get("http://supervisor/core/api/states", headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        return response.json()


async def ha_entity(entity_id):
    if not entity_id.startswith(("switch.", "climate.")) or any(c in entity_id for c in ("/", "?", "#")):
        raise ValueError("Only local switch and climate entities are supported")
    token = os.getenv("SUPERVISOR_TOKEN")
    if not token:
        raise ValueError("Supervisor access is not available")
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        response = await client.get("http://supervisor/core/api/states/" + entity_id, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        entity = response.json()
        if entity.get("entity_id") != entity_id:
            raise ValueError("Unexpected Home Assistant entity")
        return entity


async def ha_switch(entity_id, service):
    if service not in ("turn_on", "turn_off") or not entity_id.startswith("switch."):
        raise ValueError("Unsupported local service")
    token = os.getenv("SUPERVISOR_TOKEN")
    if not token:
        raise ValueError("Supervisor access is not available")
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        response = await client.post("http://supervisor/core/api/services/switch/" + service,
            headers={"Authorization": f"Bearer {token}"}, json={"entity_id": entity_id})
        response.raise_for_status()
        states = response.json()
        return next((e for e in states if e.get("entity_id") == entity_id), None) if isinstance(states, list) else None


CLIMATE_SETTINGS = {"temperature": ("set_temperature", "temperature"),
    "target_temp_low": ("set_temperature", "target_temp_low"), "target_temp_high": ("set_temperature", "target_temp_high"),
    "preset_mode": ("set_preset_mode", "preset_mode"), "fan_mode": ("set_fan_mode", "fan_mode"),
    "swing_mode": ("set_swing_mode", "swing_mode"), "swing_horizontal_mode": ("set_swing_horizontal_mode", "swing_horizontal_mode"),
    "humidity": ("set_humidity", "humidity")}


def prior_state(entity):
    return {"state": entity["state"], "attributes": {k: v for k, v in entity.get("attributes", {}).items()
        if k in CLIMATE_SETTINGS and v is not None}} if entity["entity_id"].startswith("climate.") else {"state": entity["state"], "attributes": {}}


def matches_prior(entity, prior):
    return entity.get("state") == prior["state"] and all(entity.get("attributes", {}).get(k) == v for k, v in prior.get("attributes", {}).items())


async def ha_climate(entity_id, service, data):
    if not entity_id.startswith("climate.") or service not in {"set_hvac_mode", *(v[0] for v in CLIMATE_SETTINGS.values())}:
        raise ValueError("Unsupported climate service")
    token = os.getenv("SUPERVISOR_TOKEN")
    if not token:
        raise ValueError("Supervisor access is not available")
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        response = await client.post("http://supervisor/core/api/services/climate/" + service,
            headers={"Authorization": f"Bearer {token}"}, json={"entity_id": entity_id, **data})
        response.raise_for_status()
        states = response.json()
        return next((e for e in states if e.get("entity_id") == entity_id), None) if isinstance(states, list) else None


async def turn_off(entity_id):
    return await ha_climate(entity_id, "set_hvac_mode", {"hvac_mode": "off"}) if entity_id.startswith("climate.") else await ha_switch(entity_id, "turn_off")


async def confirmed_state(entity_id, predicate, *, expires_at=None):
    """A service response is acceptance, not synchronous device confirmation."""
    try:
        async with asyncio.timeout(8):
            for attempt in range(25):
                if expires_at and utcnow() >= parse_time(expires_at):
                    raise ValueError("Activation expired while awaiting HA confirmation")
                entity = await ha_entity(entity_id)
                if expires_at and utcnow() >= parse_time(expires_at):
                    raise ValueError("Activation expired while awaiting HA confirmation")
                if predicate(entity):
                    return entity
                await asyncio.sleep(0.25)
    except TimeoutError:
        pass
    raise ValueError("HA state was not confirmed within the verification window")


class RestoreManualChange(ValueError):
    """A newer explicit HA action must not be overwritten by restoration."""


def manual_restore_change(item, entity):
    if not entity.get("context", {}).get("user_id"):
        return False
    signature = state_signature(entity)
    if signature in (item.get("off_signature"), item.get("restore_signature")):
        return False
    context_id = entity.get("context", {}).get("id")
    # Service actions can carry Supervisor's non-null user_id. Only the exact
    # response-owned context is exempt, never every action by that same user.
    return not (context_id and context_id in item.get("restore_context_ids", []))


def record_restore_response(item, changed, journal):
    if not isinstance(changed, dict) or changed.get("entity_id") != item["entity_id"]:
        return  # An absent/ambiguous response supplies no ownership evidence.
    item["restore_signature"] = state_signature(changed)
    context_id = changed.get("context", {}).get("id")
    if isinstance(context_id, str) and context_id:
        owned = [v for v in item.get("restore_context_ids", []) if isinstance(v, str) and v != context_id]
        item["restore_context_ids"] = (owned + [context_id])[-16:]
    if changed.get("state") == "off":
        item["off_signature"] = state_signature(changed)
    save_control(journal)


async def restore_state(item, entity, journal, command_id):
    if not item["entity_id"].startswith("climate."):
        changed = await ha_switch(item["entity_id"], "turn_off" if item.get("prior_state", {}).get("state") == "off" else "turn_on")
        record_restore_response(item, changed, journal)
        return True
    prior = item["prior_state"]
    wrote = False
    grouped = {}
    for key, value in prior["attributes"].items():
        if entity.get("attributes", {}).get(key) != value:
            service, field = CLIMATE_SETTINGS[key]
            grouped.setdefault(service, {})[field] = value
    for service, data in grouped.items():
        current = await ha_entity(item["entity_id"])
        if current.get("state") in (None, "unknown", "unavailable"):
            raise ValueError("HA state is unavailable during restoration")
        if manual_restore_change(item, current):
            raise RestoreManualChange()
        if all(current.get("attributes", {}).get(k) == v for k, v in data.items()):
            continue
        changed = await ha_climate(item["entity_id"], service, data)
        wrote = True
        record_restore_response(item, changed, journal)
    current = await ha_entity(item["entity_id"])
    if current.get("state") in (None, "unknown", "unavailable"):
        raise ValueError("HA state is unavailable during restoration")
    if manual_restore_change(item, current):
        raise RestoreManualChange()
    if matches_prior(current, prior):
        return wrote  # Avoid reapplying an already-restored mode and resetting settings.
    changed = await ha_climate(item["entity_id"], "set_hvac_mode", {"hvac_mode": prior["state"]})
    record_restore_response(item, changed, journal)
    return True


def state_signature(entity):
    result = {"changed": entity.get("last_changed"), "context": entity.get("context", {}).get("id")}
    if entity.get("entity_id", "").startswith("climate."):
        result["settings"] = {k: v for k, v in entity.get("attributes", {}).items() if k in CLIMATE_SETTINGS}
    return result


RESTORE_REASONS = frozenset({"explicit_local_stop", "activation_ended", "local_permission_or_binding_changed",
                            "server_control_disabled", "server_dispatch_stopped"})


def restore_diagnostics(item):
    attempts = item.get("restore_attempts", 0)
    evidence = {"restore_attempts": min(1_000_000, max(0, attempts)) if type(attempts) is int else 0}
    if item.get("restore_reason") in RESTORE_REASONS:
        evidence["restore_reason"] = item["restore_reason"]
    return evidence


def restore_failed(journal, command_id, message):
    item = journal["commands"][command_id]
    item["state"] = "RESTORE_FAILED"
    item["local_error"] = message
    queue_control_result(journal, command_id, "RESTORE_FAILED", message, restored=False, **restore_diagnostics(item))
    save_control(journal)


def restore_done(journal, command_id, *, source="already_matching"):
    item = journal["commands"][command_id]
    item["state"] = "RESTORED"
    item.pop("local_error", None)
    queue_control_result(journal, command_id, "RESTORED", restored=True, observed_at=utcnow().isoformat(),
                         restore_source=source if source in ("automatic", "already_matching") else "already_matching",
                         **restore_diagnostics(item))
    save_control(journal)


async def restore_pending(*, force=False, local_id=None, preserve_active=False):
    """Independent of cloud retries, pairing, and the main synchronization lock."""
    async with control_lock:
        journal = load_control()
        try:
            bindings = {b["local_id"]: b for b in load_state()["bindings"]}
        except (ValueError, KeyError, TypeError):
            bindings = {}  # Corrupt/missing permission data must not extend a lease.
            force = True

        async def restore_one(command_id, item):
            binding = bindings.get(item["local_id"], {})
            # A planned process restart must not terminate a confirmed lease.
            # Keep the durable original state; expiry is still absolute.
            if (preserve_active and not item.get("stop_reason") and item["state"] in ("ACTIVE", "PREPARED") and item.get("hold_off")
                    and utcnow() < parse_time(item["expires_at"])
                    and locally_permitted(binding, journal)
                    and binding.get("entity_id") == item["entity_id"]):
                return
            # The durable grant expires at the agreed end, not when telemetry
            # stalls. Only an explicit server/local stop can shorten it.
            reason = item.get("stop_reason")
            if force:
                reason = "explicit_local_stop"
            elif utcnow() >= parse_time(item["expires_at"]):
                reason = "activation_ended"
            elif not locally_permitted(binding, journal) or binding.get("entity_id") != item["entity_id"]:
                reason = "local_permission_or_binding_changed"
            elif runtime.get("control_lease_at") is not None:
                if not runtime.get("cloud_control_enabled"):
                    reason = "server_control_disabled"
                elif command_id not in runtime.get("active_dispatch_ids", []):
                    reason = "server_dispatch_stopped"
            holding = not reason and item["state"] in ("ACTIVE", "PREPARED") and item.get("hold_off")
            if reason and not item.get("restore_reason"):
                item["restore_reason"] = reason
                logger.info("Restoring command %s: reason=%s expires_at=%s", command_id, reason, item["expires_at"])
                save_control(journal)
            try:
                entity = await ha_entity(item["entity_id"])
                prior = item.get("prior_state", {"state": "on", "attributes": {}})
                if holding and utcnow() >= parse_time(item["expires_at"]):
                    holding = False
                    item["restore_reason"] = "activation_ended"
                    logger.info("Restoring command %s: reason=activation_ended", command_id)
                if holding:
                    if entity.get("state") in (None, "unknown", "unavailable"):
                        item["local_error"] = "Kan ikke bekrefte avslått tilstand. Prøver igjen."
                        save_control(journal)
                        return
                    if entity.get("state") != "off":
                        item["reassert_attempt_at"] = utcnow().isoformat()
                        save_control(journal)
                        await turn_off(item["entity_id"])
                        entity = await ha_entity(item["entity_id"])
                        item["reassert_count"] = item.get("reassert_count", 0) + 1
                        logger.info("Reasserted off for active command %s", command_id)
                    if entity.get("state") != "off":
                        item["local_error"] = "Enheten bekreftet ikke avslått tilstand. Prøver igjen."
                    else:
                        item["off_signature"] = state_signature(entity)
                        item.pop("local_error", None)
                        if item["state"] == "PREPARED":
                            item["state"] = "ACTIVE"
                            queue_control_result(journal, command_id, "EXECUTED", physical_execution=True, observed_at=utcnow().isoformat())
                    save_control(journal)
                    return
                if matches_prior(entity, prior):
                    # The user/another automation may have already restored it.
                    restore_done(journal, command_id)
                    return
                if entity.get("state") in (None, "unknown", "unavailable"):
                    restore_failed(journal, command_id, "Enheten er utilgjengelig. Tilbakeføring forsøkes når den svarer igjen.")
                    return
                if manual_restore_change(item, entity):
                    restore_failed(journal, command_id, "Manuell endring oppdaget. Kontroller ønsket tilstand i Home Assistant.")
                    return
                # Integration context changes alone do not prove human input.
                # Retry partial restoration too (e.g. mode restored, settings not).
                if item.get("restore_next_attempt_at") and utcnow() < parse_time(item["restore_next_attempt_at"]):
                    return
                attempts = item.get("restore_attempts", 0) + 1
                item["restore_attempts"] = attempts
                item["restore_last_attempt_at"] = utcnow().isoformat()
                delay = (2, 5, 10, 30, 60)[min(attempts - 1, 4)]
                item["restore_next_attempt_at"] = (utcnow() + timedelta(seconds=delay)).isoformat()
                save_control(journal)
                logger.info("Restoration attempt %s for command %s", attempts, command_id)
                wrote = await restore_state(item, entity, journal, command_id)
                after = await confirmed_state(item["entity_id"], lambda value: matches_prior(value, prior))
                if not matches_prior(after, prior):
                    restore_failed(journal, command_id, "Enheten bekreftet ikke på. Kontroller den i Home Assistant.")
                    return
                restore_done(journal, command_id, source="automatic" if wrote else "already_matching")
            except RestoreManualChange:
                restore_failed(journal, command_id, "Manuell endring oppdaget. Kontroller ønsket tilstand i Home Assistant.")
            except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
                if holding:
                    # A failed reassertion is not a request to restore the load.
                    # Retain the original state and retry on the next watchdog tick.
                    # Expiry and explicit revocation checks still run each time.
                    item["local_error"] = "Kunne ikke holde enheten avslått. Prøver igjen under aktiveringen."
                    item["hold_retry_count"] = item.get("hold_retry_count", 0) + 1
                    logger.warning("Off enforcement will retry for command %s (%s)", command_id, type(error).__name__)
                    save_control(journal)
                    return
                restore_failed(journal, command_id, "Kunne ikke gjenopprette enheten. Prøver igjen; kontroller Home Assistant.")

        # Independent switches must not wait in line behind an unavailable HA
        # entity. Journal updates are synchronous under the one journal lock;
        # await every task, including failures, before releasing that lock.
        outcomes = await asyncio.gather(*(restore_one(command_id, item) for command_id, item in list(journal["commands"].items())
            if item["state"] not in ("RESTORED", "REJECTED") and (not local_id or item["local_id"] == local_id)), return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome


async def execute_physical(command, binding, consent):
    async with control_lock:
        journal = load_control()
        command_id = command["id"]
        if command_id in journal["commands"]:
            return  # Durable execution history prevents a second turn_off.
        decision = evaluate_command(command, binding, consent, physical_enabled=cloud_control_current())
        if decision["status"] == "READY" and command_id not in runtime.get("active_dispatch_ids", []):
            decision = {"status": "REJECTED", "error": "Server control permission is no longer current"}
        if decision["status"] == "READY":
            try:
                entity = await ha_entity(binding["entity_id"])
                already_off = entity.get("state") == "off" and locally_permitted(binding, journal) and not any(
                    c["state"] not in ("RESTORED", "REJECTED") and c.get("entity_id") == binding["entity_id"] for c in journal["commands"].values())
                if not control_ready(binding, entity, journal) and not already_off:
                    decision = {"status": "REJECTED", "error": "Enheten må være på og uten uavklart tidligere styring"}
            except (httpx.HTTPError, ValueError, TypeError):
                decision = {"status": "REJECTED", "error": "Enheten kunne ikke kontrolleres i Home Assistant"}
            if decision["status"] == "READY":
                # Network reads may have crossed expiry or a local pause.
                decision = evaluate_command(command, binding, consent, physical_enabled=cloud_control_current())
                if decision["status"] == "READY" and command_id not in runtime.get("active_dispatch_ids", []):
                    decision = {"status": "REJECTED", "error": "Server control permission is no longer current"}
        if decision["status"] != "READY":
            journal["commands"][command_id] = {"state": "REJECTED", "installation_id": load_state().get("installation_id")}
            queue_control_result(journal, command_id, "REJECTED", decision.get("error", "Unsupported command"))
            save_control(journal)
            return
        # This independent journal is fsynced before the external effect. It is
        # retained on disconnect/edit and the watchdog restores after restart.
        item = {"state": "PREPARED", "installation_id": load_state().get("installation_id"), "entity_id": binding["entity_id"], "local_id": binding["local_id"],
            "device_id": command["device_id"], "expires_at": command["expires_at"], "prepared_at": utcnow().isoformat(), "prior_state": prior_state(entity), "hold_off": True}
        journal["commands"][command_id] = item
        save_control(journal)
        try:
            if entity.get("state") == "off":
                item["state"] = "ACTIVE"
                queue_control_result(journal, command_id, "EXECUTED", physical_execution=False, already_off=True, observed_at=utcnow().isoformat())
                save_control(journal)
                return
            changed = await turn_off(binding["entity_id"])
            # Capture action-owned identity before a verification read, so a
            # subsequent manual change cannot become our restoration target.
            if changed and changed.get("state") == "off":
                item["off_signature"] = state_signature(changed)
                save_control(journal)
            after = await confirmed_state(binding["entity_id"], lambda value: value.get("state") == "off", expires_at=command["expires_at"])
            if after.get("state") != "off":
                raise ValueError("Switch did not confirm off")
            # HA integrations may update context/attributes asynchronously while
            # remaining off. The confirmed off state is our restoration identity.
            item["off_signature"] = state_signature(after)
            item["state"] = "ACTIVE"
            queue_control_result(journal, command_id, "EXECUTED", physical_execution=True, observed_at=utcnow().isoformat())
            save_control(journal)
        except (httpx.HTTPError, ValueError, TypeError):
            # HA may have applied OFF despite losing its response. The durable
            # grant remains valid; the watchdog confirms/retries OFF until expiry.
            item["local_error"] = "Venter på bekreftet avslått tilstand. Prøver igjen under aktiveringen."
            logger.warning("Off confirmation pending for command %s until %s", command_id, item["expires_at"])
            save_control(journal)


async def flush_control_results(client):
    while True:
        async with control_lock:
            installation_id = load_state().get("installation_id")
            outbox = [item for item in load_control()["outbox"] if item.get("installation_id") == installation_id]
            if not outbox:
                return
            item = outbox[0]
        response = await client.post(f"/api/agent/commands/{item['command_id']}/result", json=item["result"])
        response.raise_for_status()
        async with control_lock:
            journal = load_control()
            journal["outbox"] = [r for r in journal["outbox"] if r["id"] != item["id"]]
            save_control(journal)


async def restore_watchdog():
    # Cloud outage/backoff must not extend a physical action. A process or HA
    # host outage cannot be timed out by software that is no longer running.
    while True:
        try:
            await restore_pending()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error("Local restoration failed (%s)", type(error).__name__)
            runtime["error"] = "Lokal gjenoppretting trenger tilsyn. Kontroller bryterne i Home Assistant."
        await asyncio.sleep(2)


def cloud_configuration(binding):
    # Explicit allowlist. HA entity and sensor identifiers stay local.
    payload = {k: binding[k] for k in ("local_id", "name", "kind", "capabilities", "estimated_w", "max_duration_seconds")}
    payload.update(management_source="home_assistant", control_consent=binding.get("control_consent", False))
    if binding["estimated_w"] > 0:
        payload["installed_w"] = binding["estimated_w"]
    return payload


async def _synchronize():
    async with state_lock:
        state = load_state()
        if not state.get("token"):
            return
        base = cloud_url(state["cloud_url"])
        async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {state['token']}"}, timeout=10, follow_redirects=False) as client:
            entities = {e["entity_id"]: e for e in await ha_states()}
            reported_local_ids = set()
            supports_recovery = False
            async def heartbeat():
                nonlocal supports_recovery
                journal = load_control()
                ready = [b["device_id"] for b in state["bindings"] if b.get("device_id") and locally_permitted(b, journal) and entities.get(b.get("entity_id"), {}).get("state") not in (None, "unknown", "unavailable") and (not b.get("entity_id", "").startswith("climate.") or "off" in entities.get(b.get("entity_id"), {}).get("attributes", {}).get("hvac_modes", []))]
                states = []
                for b in state["bindings"]:
                    if b.get("recovery_hold") or b.get("registration_conflict"):
                        continue
                    entity = entities.get(b.get("entity_id"), {})
                    b["ha_status"] = {"state": str(entity.get("state", "unavailable"))[:60], "action": str(entity.get("attributes", {}).get("hvac_action") or "")[:60], "checked_at": utcnow().isoformat()}
                    if b.get("device_id"):
                        states.append({"device_id": b["device_id"], "state": b["ha_status"]["state"], "action": b["ha_status"]["action"]})
                reply = await client.post("/api/agent/heartbeat", json={"version": VERSION, "control_ready_device_ids": ready, "device_states": states})
                reply.raise_for_status()
                payload = reply.json()
                active = payload.get("active_dispatch_ids")
                runtime.update(cloud_control_enabled=payload.get("physical_control_enabled") is True and isinstance(active, list),
                    active_dispatch_ids=active if isinstance(active, list) else [], market_dispatch_ids=payload.get("market_dispatch_ids", []), control_lease_at=utcnow().isoformat())
                async with control_lock:
                    journal = load_control()  # The watchdog may have changed it while heartbeat awaited.
                    for command_id, item in journal["commands"].items():
                        if item["state"] in ("ACTIVE", "PREPARED") and isinstance(active, list):
                            if payload.get("physical_control_enabled") is False:
                                item["stop_reason"] = "server_control_disabled"
                            elif command_id not in active:
                                item["stop_reason"] = "server_dispatch_stopped"
                    save_control(journal)
                permissions = {d["id"]: d for d in payload["devices"]}
                supports_recovery = isinstance(payload.get("recovery_devices"), list)
                reported_local_ids.update(offer_cloud_devices(state, payload.get("recovery_devices")))
                # During a control operation the server can withhold a
                # candidate. Don't interpret that as a clean installation.
                known = {b.get("device_id") for b in state["bindings"]}
                state["unresolved_recovery"] = any(
                    did not in known and not any(d.get("constraints", {}).get(key)
                        for key in ("ha_removed", "portal_removed", "partner_registered"))
                    for did, d in permissions.items())
                runtime["connection_status"] = payload.get("connection_status")
                update_execution_notifications(payload)
                for b in state["bindings"]:
                    permission = permissions.get(b.get("device_id"))
                    if b.get("recovery_hold"):
                        if "recovery_version" in b:
                            flags = (permission or {}).get("constraints", {})
                            if not permission or flags.get("portal_removed") or flags.get("ha_removed"):
                                b.update(needs_sync=False, control_consent=False, recovery_unavailable=True)
                            elif not b.get("needs_sync"):
                                # A pending revision must retry with the original version
                                # even if the server committed it but its ACK was lost.
                                b.pop("recovery_unavailable", None)
                                version = permission.get("consent_version")
                                if type(version) is int and version >= 0:
                                    b["recovery_version"] = version
                        continue
                    if permission:
                        if permission.get("constraints", {}).get("portal_removed"):
                            b.update(pending_remove=True, local_enabled=False,
                                physical_control_enabled=False, control_consent=False)
                            b.pop("pending_consent", None)
                            b.pop("needs_sync", None)
                        # Only the revision is required for the next consent
                        # request. The full planning history stays on the server.
                        b["portal_consent"] = {"consent_version": permission["consent_version"]}
                        b["control_status"] = permission.get("control_status")
                        if not b.get("pending_consent") and not b.get("needs_sync") and not b.get("pending_remove"):
                            b["control_consent"] = permission["enabled"]
                            b["physical_control_enabled"] = permission["enabled"] and b.get("entity_id", "").startswith(("switch.", "climate."))
                            b["max_duration_seconds"] = duration_setting(permission["constraints"]["max_duration_seconds"])
                save_state(state)
                return permissions
            consents = await heartbeat()
            await restore_pending()
            await flush_control_results(client)
            for binding in list(state["bindings"]):
                try:
                    if binding.get("recovery_hold"):
                        # A rolled-back server accepts unknown fields, so a 200
                        # alone cannot confirm that recovery_version was checked.
                        if valid_uuid(binding["local_id"]) and (
                                not supports_recovery or "recovery_version" not in binding):
                            continue
                        existing = consents.get(binding.get("device_id"))
                        if not existing or not binding.get("needs_sync") or binding.get("pending_remove"):
                            continue
                        constraints = existing.get("constraints", {})
                        if constraints.get("portal_removed") or constraints.get("ha_removed"):
                            continue
                    if binding.get("pending_remove"):
                        if any(c.get("local_id") == binding["local_id"] and c["state"] not in ("RESTORED", "REJECTED") for c in load_control()["commands"].values()):
                            # Keep the binding available to the restoration watchdog.
                            continue
                        if binding.get("device_id"):
                            response = await client.post(f"/api/agent/devices/{binding['device_id']}/disconnect")
                            response.raise_for_status()
                        state["bindings"].remove(binding)
                        save_state(state)
                        continue
                    if binding.get("registration_conflict"):
                        continue
                    if not binding.get("device_id"):
                        # Pre-upgrade queued registrations never bypass the API's
                        # duplicate check. Re-evaluate after the first heartbeat.
                        confirmed = binding.get("confirmed_new") or ("confirmed_new" in binding and not requires_new_confirmation(state))
                        # A candidate surfaced after the user opened the wizard.
                        # Only retry if the cloud already has this exact UUID.
                        needs_review = (requires_new_confirmation(state) and not confirmed
                                        and binding["local_id"] not in reported_local_ids)
                        config = cloud_configuration(binding)
                        if confirmed:
                            config["confirmed_new"] = True
                        response = None if needs_review else await client.post("/api/agent/devices", json=config)
                        if response is None or response.status_code == 409:
                            binding.update(registration_conflict=True, local_enabled=False,
                                           physical_control_enabled=False, control_consent=False)
                            save_state(state)
                            continue
                        response.raise_for_status()
                        binding["device_id"] = response.json()["id"]
                        binding.pop("confirmed_new", None)
                        save_state(state)
                    if binding.get("needs_sync"):
                        config = cloud_configuration(binding)
                        if "recovery_version" in binding:
                            config["recovery_version"] = binding["recovery_version"]
                        response = await client.post(f"/api/agent/devices/{binding['device_id']}/configuration", json={**config, "revision": binding["revision"]})
                        if "recovery_version" in binding and response.status_code in (404, 409):
                            # A conflicting edit must be reconfirmed against the
                            # new version, never retried with a refreshed grant.
                            binding.update(needs_sync=False, control_consent=False, recovery_conflict=True)
                            save_state(state)
                            continue
                        response.raise_for_status()
                        if binding.get("recovery_hold"):
                            try:
                                ack = response.json()
                            except ValueError:
                                continue
                            if not isinstance(ack, dict) or ack.get("ok") is not True:
                                continue
                        binding["needs_sync"] = False
                        if binding.pop("recovery_hold", False):
                            binding.pop("recovery_version", None)
                            binding["local_enabled"] = True
                        else:
                            consents.pop(binding["device_id"], None)
                        blocked_local_ids.discard(binding["local_id"])
                        save_state(state)
                    pending_consent = binding.get("pending_consent")
                    if pending_consent:
                        response = await client.post(f"/api/agent/devices/{binding['device_id']}/consent", json=pending_consent)
                        if response.status_code == 409:
                            # Do not overwrite a newer portal grant/revocation with an old grant.
                            if pending_consent["enabled"]:
                                binding.pop("pending_consent", None)
                                binding["consent_error"] = "Tillatelsen ble endret i SMARTi Flex. Kontroller status og gi samtykke på nytt."
                            else:
                                pending_consent["version"] = consents[binding["device_id"]]["consent_version"]
                        else:
                            response.raise_for_status()
                            permission_reply = response.json()
                            binding["portal_consent"] = {"consent_version": permission_reply["consent_version"]}
                            binding["control_consent"] = permission_reply["enabled"]
                            binding["physical_control_enabled"] = permission_reply["enabled"] and binding.get("entity_id", "").startswith(("switch.", "climate."))
                            binding.pop("pending_consent", None)
                            binding.pop("consent_error", None)
                            blocked_local_ids.discard(binding["local_id"])
                        save_state(state)
                    permission = consents.get(binding.get("device_id"))
                    if permission and permission.get("constraints", {}).get("measurements_enabled") is False:
                        binding["measurement_status"] = "Måledeling er pauset i SMARTi Flex."
                        binding["portal_measurements_paused"] = True
                        continue
                    binding["portal_measurements_paused"] = False
                    if not binding.get("local_enabled"):
                        binding["measurement_status"] = "Deling er pauset lokalt."
                        continue
                    entity = entities.get(binding["power_entity"], {})
                    binding.update(sensor_observation(entity, binding))
                    # Send every valid current value regardless of inferred cadence.
                    # Old reports retain their sensor timestamp and get a separate
                    # successful HA check, never invented fresh market capacity.
                    sample = power_sample(entity) or power_sample(entity, hold=True)
                    if not sample:
                        binding["measurement_status"] = measurement_status(entity)
                        continue
                    binding["last_observed_at"] = sample["observed_at"]
                    binding["last_power_w"] = sample["power_w"]
                    sample_id = hashlib.sha256((binding["local_id"] + binding.get("revision", "") + sample.get("checked_at", sample["observed_at"]) + str(sample["power_w"])).encode()).hexdigest()
                    response = await client.post("/api/agent/telemetry", json={**sample, "sample_id": sample_id, "device_id": binding["device_id"]})
                    response.raise_for_status()
                    binding["last_upload_at"] = utcnow().isoformat()
                    age = (utcnow() - parse_time(sample["observed_at"])).total_seconds()
                    binding["measurement_status"] = "Videreført verdi · kontrollert i Home Assistant nå." if sample.get("checked_at") else "Måling mottatt av SMARTi." if age <= 45 else "Siste måling mottatt av SMARTi, men den er for gammel for fleksibilitet."
                except httpx.HTTPError as error:
                    code = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                    binding["measurement_status"] = f"SMARTi avviste synkroniseringen (HTTP {code}). Prøv igjen eller kontroller serveren." if code else "Kunne ikke sende til SMARTi. Prøver igjen automatisk."
            # The following heartbeat persists all measurement updates together.
            # Permission, configuration and device-ID changes were saved immediately.
            consents = await heartbeat()
            await restore_pending()
            response = await client.get("/api/agent/commands")
            response.raise_for_status()
            commands = response.json()
            if any(c.get("simulation") is False for c in commands):
                consents = await heartbeat()
                await restore_pending()
            for command in commands:
                if command.get("simulation") is False:
                    binding = next((b for b in state["bindings"] if b.get("device_id") == command["device_id"]), None)
                    await execute_physical(command, binding, consents.get(command["device_id"]))
                    continue
                processed = state.setdefault("processed", {})
                result = processed.get(command["id"])
                if not result:
                    binding = next((b for b in state["bindings"] if b.get("device_id") == command["device_id"]), None)
                    result = evaluate_command(command, binding, consents.get(command["device_id"]))
                    processed[command["id"]] = result
                    # Durable before ACK. Bound local history; the server enforces expiry.
                    state["processed"] = dict(list(processed.items())[-1000:])
                    save_state(state)
                response = await client.post(f"/api/agent/commands/{command['id']}/result", json=result)
                if response.status_code != 409:
                    response.raise_for_status()
            await restore_pending()
            await flush_control_results(client)
            runtime.update(connection="ONLINE", last_sync=utcnow().isoformat(), error=None)


async def synchronize():
    try:
        await _synchronize()
    except Exception:
        # A telemetry/result upload failure is not a server cancellation. Keep
        # the last confirmed lease until its existing freshness deadline. The
        # independent watchdog still restores on expiry or explicit revocation.
        await restore_pending()
        raise


async def worker():
    backoff = 15
    while True:
        try:
            await synchronize()
            backoff = 15
        except asyncio.CancelledError:
            raise
        except StateUnavailable:
            # Already reported, and the restore watchdog runs independently.
            backoff = 15
        except Exception as error:
            # No URLs, response bodies, customer values or credentials in logs.
            runtime.update(connection="OFFLINE", error="Forbindelsen kunne ikke oppdateres. Kontroller server og tilkobling.")
            logger.warning("Synchronization failed (%s, http_status=%s)", type(error).__name__, error.response.status_code if isinstance(error, httpx.HTTPStatusError) else "n/a")
            backoff = min(backoff * 2, 120)
        await asyncio.sleep(backoff)


@asynccontextmanager
async def lifespan(_):
    # Reconcile durable commands with the server BEFORE the restoration
    # watchdog sees the empty in-memory lease after a process restart.
    while True:
        try:
            await _synchronize()
            break
        except StateUnavailable:
            # Start Ingress in recovery mode. restore_pending below checks the
            # separate command journal even without readable bindings.
            break
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            logger.warning("Waiting for restart reconciliation (%s)", type(error).__name__)
            # HA/Core or the server can still be starting. Do not fabricate a
            # cancellation from that outage. Expired commands are restored.
            await restore_pending(force=True, preserve_active=True)
            active = any(c.get("state") == "ACTIVE" and c.get("hold_off")
                         and utcnow() < parse_time(c["expires_at"])
                         for c in load_control()["commands"].values())
            if not active:
                break
            await asyncio.sleep(2)
    await restore_pending()
    task = asyncio.create_task(worker())
    watchdog = asyncio.create_task(restore_watchdog())
    try:
        yield
    finally:
        task.cancel()
        watchdog.cancel()
        await asyncio.gather(task, watchdog, return_exceptions=True)
        await restore_pending(force=True, preserve_active=True)
        runtime.update(cloud_control_enabled=False, active_dispatch_ids=[])


app = FastAPI(title="SMARTi Flex Home Assistant App", lifespan=lifespan)


@app.exception_handler(StateUnavailable)
async def state_unavailable(request: Request, error: StateUnavailable):
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.middleware("http")
async def ingress_only(request: Request, call_next):
    allowed = {"172.30.32.2"}
    if os.getenv("SMARTIFLEX_ALLOW_LOCAL_HTTP") == "1":
        allowed |= {"127.0.0.1", "::1", "testclient"}
    if not request.client or request.client.host not in allowed:
        return Response(status_code=403)
    if request.method != "GET" and not secrets.compare_digest(request.headers.get("x-csrf-token", ""), CSRF):
        return Response(status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/", response_class=HTMLResponse)
def ui():
    return Path(__file__).with_name("index.html").read_text().replace("__CSRF__", CSRF)


@app.get("/logo.png")
def logo():
    return FileResponse(Path(__file__).with_name("logo.png"), media_type="image/png")


@app.get("/app.js")
def script():
    return FileResponse(Path(__file__).with_name("app.js"), media_type="text/javascript")


@app.get("/theme.js")
async def theme_script():
    return FileResponse(Path(__file__).with_name("theme.js"), media_type="text/javascript")


@app.get("/style.css")
def stylesheet():
    return FileResponse(Path(__file__).with_name("style.css"), media_type="text/css")


@app.get("/status")
async def status():
    async with state_lock:
        try:
            state = load_state()
        except StateUnavailable as error:
            journal = load_control()
            faults = [{"error": c["local_error"]} for c in journal["commands"].values()
                      if c.get("local_error") and c["state"] not in ("RESTORED", "REJECTED")]
            diagnostic, offer = inspect_legacy(journal) if str(error) == STORAGE_ERROR else ("", None)
            message = ("Det lokale oppsettet er skadet. Styring og måledeling er stanset. "
                       "Du kan gjenopprette lesbare koblinger nedenfor eller bruke en sikkerhetskopi fra før feilen."
                       if offer else str(error))
            return {"storage_error": True, "error": message, "connection": "OFFLINE",
                    "storage_diagnostic": diagnostic, "recovery": offer[0] if offer else None,
                    "version": VERSION, "last_sync": None, "paired": False, "bindings": [],
                    "physical_control_enabled": False, "cloud_control_enabled": False,
                    "execution_notifications": [], "execution_notifications_available": False,
                    "controls": faults, "pending_control_results": len(journal["outbox"])}
        journal = load_control()
        controls = [{"market_active": bool(command_id in runtime.get("market_dispatch_ids", []) and command_id in runtime.get("active_dispatch_ids", []) and cloud_control_current() and c["state"] == "ACTIVE" and not c.get("local_error") and parse_time(c["expires_at"]) > utcnow()), "device_id": c.get("device_id"), "local_id": c.get("local_id"), "status": c["state"], "expires_at": c.get("expires_at"), "error": c.get("local_error"), "restore_attempts": c.get("restore_attempts", 0), "restore_next_attempt_at": c.get("restore_next_attempt_at")} for command_id, c in journal["commands"].items() if c["state"] not in ("RESTORED", "REJECTED")]
        return {**runtime, "requires_new_confirmation": requires_new_confirmation(state),
                "execution_notifications": runtime.get("execution_notifications", []) if state.get("token") else [], "version": VERSION, "paired": bool(state.get("token")), "cloud_url": state.get("cloud_url"), "bindings": state["bindings"], "physical_control_enabled": cloud_control_current(), "controls": controls, "pending_control_results": len(journal["outbox"])}


class RecoveryRequest(BaseModel):
    key: str = Field(pattern="^[a-f0-9]{64}$", max_length=64)


@app.post("/recover")
async def recover(body: RecoveryRequest):
    # The browser can confirm the exact preview, never supply bindings or
    # credentials. Re-check the journal and file while holding both locks.
    async with state_lock, control_lock:
        try:
            load_state()
        except StateUnavailable as error:
            if str(error) != STORAGE_ERROR:
                raise
        else:
            raise HTTPException(409, "Oppsettet kan leses igjen. Oppdater siden.")
        _, offer = inspect_legacy(load_control())
        if not offer or not secrets.compare_digest(offer[0]["key"], body.key):
            raise HTTPException(409, "Oppsettet har endret seg. Kontroller listen på nytt.")
        _, state, original = offer
        archive = STATE_PATH.with_name("state.pre-recovery.json")
        try:
            previous = optional_bytes(archive)
            if previous is None:
                atomic_bytes(archive, original)
            if archive.read_bytes() != original or STATE_PATH.read_bytes() != original:
                raise HTTPException(409, "Den lagrede originalen avviker. Ingen koblinger er endret.")
            # The legacy file has no sidecars. Commit the inactive mappings
            # first so even an interrupted write can retry or seed the mirror.
            data = json.dumps(validate_state(state), allow_nan=False, separators=(",", ":")).encode()
            atomic_bytes(STATE_PATH, data)
        except OSError:
            raise storage_failure(STORAGE_IO_ERROR) from None
        load_state()
        runtime.update(connection="OFFLINE", error=None, last_sync=None, storage_recovered=False)
        logger.info("Recovered unpaired device mappings with sharing and control disabled")
        return {"ok": True}


class PairRequest(BaseModel):
    code: str = Field(min_length=30, max_length=128)


@app.post("/pair")
async def pair(body: PairRequest):
    base = CLOUD_URL
    async with state_lock:
        state = load_state()
        if state.get("token"):
            raise HTTPException(409, "Koble fra den eksisterende installasjonen først")
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            try:
                payload = {"code": body.code}
                if state.get("installation_id"):
                    payload["expected_installation_id"] = state["installation_id"]
                response = await client.post(base + "/api/agent/pair", json=payload)
                response.raise_for_status()
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 401:
                    raise HTTPException(400, "Engangskoden er ugyldig, utløpt eller tilhører et annet anlegg. Lag en ny kode for det opprinnelige anlegget i SMARTi-portalen. Enhetsoppsettet er bevart.")
                if error.response.status_code == 429:
                    raise HTTPException(429, "For mange tilkoblingsforsøk. Vent ett minutt og prøv igjen.")
                raise HTTPException(400, "SMARTi Flex avviste tilkoblingen. Kontroller engangskoden og prøv igjen.")
            except httpx.HTTPError:
                raise HTTPException(400, "Kunne ikke nå SMARTi Flex. Kontroller internettforbindelsen og prøv igjen.")
        try:
            paired = response.json()
            if not isinstance(paired, dict) or not all(isinstance(paired.get(k), str) and paired[k] for k in ("token", "installation_id")):
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(400, "SMARTi Flex svarte ikke som forventet. Prøv igjen senere.")
        if state.get("installation_id") and paired["installation_id"] != state["installation_id"]:
            # Also protect retained bindings when an older server ignores the guard.
            raise HTTPException(409, "Koden tilhører et annet anlegg. Bruk det opprinnelige anlegget for å beholde enhetsoppsettet.")
        state.update(cloud_url=base, token=paired["token"], installation_id=paired["installation_id"])
        state.pop("discarded_recovery_ids", None)
        offer_cloud_devices(state, paired.get("recovery_devices"))
        runtime.update(execution_notifications=[], execution_notifications_checked_at=None, execution_notifications_available=True)
        save_state(state)
        return {"paired": True}


@app.post("/disconnect")
async def disconnect():
    runtime.update(cloud_control_enabled=False, active_dispatch_ids=[], control_lease_at=None, execution_notifications=[], execution_notifications_checked_at=None, execution_notifications_available=True)
    await restore_pending(force=True)
    async with state_lock:
        state = load_state()
        state.pop("token", None)
        for binding in state["bindings"]:
            # Never replay an unsent grant after disconnect/revocation. Keep IDs,
            # sensors, configuration and command history for the same installation.
            if binding.get("pending_consent", {}).get("enabled"):
                binding.pop("pending_consent", None)
            binding.pop("portal_consent", None)
            if binding.get("recovery_hold"):
                binding["needs_sync"] = False
            binding.update(control_consent=False, physical_control_enabled=False)
        save_state(state)
        runtime.update(connection="UNKNOWN", last_sync=None, error=None)
    return {"ok": True}


@app.get('/sensor-insight')
async def get_sensor_insight(entity_id: str):
    return await sensor_insight(entity_id)


@app.get("/entities")
async def entities():
    try:
        states = await ha_states()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Home Assistant er ikke tilgjengelig")
    result = []
    for entity in states:
        domain = entity["entity_id"].split(".")[0]
        attributes = entity.get("attributes", {})
        unit = attributes.get("unit_of_measurement")
        if domain not in ("switch", "climate", "number") and unit not in ("W", "kW"):
            continue
        sample = power_sample(entity)
        result.append({"entity_id": entity["entity_id"], "name": attributes.get("friendly_name", entity["entity_id"]), "unit": unit, "domain": domain, "power_w": sample["power_w"] if sample else None})
    return result


class BindingRequest(BaseModel):
    confirm_recovery: bool = Field(default=False, strict=True, exclude=True)
    recovery_version: int | None = Field(default=None, strict=True, ge=0, exclude=True)
    confirmed_new: bool = Field(default=False, strict=True, exclude=True)
    control_consent: bool = False
    kind: Literal["HEAT_PUMP", "EV_CHARGER", "OVEN", "WATER_HEATER", "UNDERFLOOR_HEATING", "BATTERY", "HVAC", "SAUNA", "GENERIC_LOAD"] | None = None
    # Accept legacy clients, but never let their mode override automatic sampling.
    reporting_mode: Literal["auto", "periodic", "on_change"] = "auto"
    entity_id: str = Field(max_length=200)
    power_entity: str = Field(max_length=200)
    name: str = Field(min_length=1, max_length=120)
    estimated_w: int = Field(ge=1, le=1_000_000)
    max_duration_seconds: int = Field(strict=True, ge=HOUR, le=MAX_DURATION_SECONDS, multiple_of=HOUR)


async def binding_selection(body):
    if body.name.strip() in (body.entity_id, body.power_entity):
        raise HTTPException(422, "Velg et visningsnavn som ikke er ID-en til enheten eller effektsensoren.")
    try:
        items = {e["entity_id"]: e for e in await ha_states()}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Home Assistant er ikke tilgjengelig")
    domain = body.entity_id.split(".")[0]
    if body.entity_id not in items or domain not in ("switch", "climate", "number") or items.get(body.power_entity, {}).get("attributes", {}).get("unit_of_measurement") not in ("W", "kW"):
        raise HTTPException(422, "Velg en støttet enhet og en effektsensor i W eller kW")
    return items, domain


@app.post("/bindings")
async def bind(body: BindingRequest):
    if body.confirm_recovery or body.recovery_version is not None:
        raise HTTPException(409, "Åpne den eksisterende enheten for å kontrollere koblingen.")
    items, domain = await binding_selection(body)
    capabilities = {"switch": ["TURN_ON", "TURN_OFF"], "climate": ["SET_TEMPERATURE"], "number": []}[domain]
    async with state_lock:
        state = load_state()
        if not state.get("token"):
            raise HTTPException(409, "Koble til SMARTi først")
        if requires_new_confirmation(state) and not body.confirmed_new:
            raise HTTPException(409, "Kontroller enhetene som finnes fra før, eller bekreft at dette er en annen enhet.")
        if any(b["entity_id"] == body.entity_id or b["power_entity"] == body.power_entity for b in state["bindings"]):
            raise HTTPException(409, "Enheten eller effektsensoren er allerede valgt")
        state["bindings"].append({**body.model_dump(), **sensor_observation(items[body.power_entity]),
                                  "confirmed_new": body.confirmed_new, "local_id": str(uuid4()), "device_id": None,
                                  "kind": body.kind or "GENERIC_LOAD", "capabilities": capabilities + ["READ_POWER"],
                                  "local_enabled": True, "physical_control_enabled": body.control_consent and domain in ("switch", "climate"),
                                  "portal_managed": True})
        save_state(state)
    await sync_now()
    return {"ok": True}


async def sync_now():
    try:
        await synchronize()
    except (httpx.HTTPError, ValueError, KeyError):
        runtime.update(connection="OFFLINE", error="Endringen er lagret lokalt og venter på forbindelse til SMARTi. Prøver igjen automatisk.")


class ParticipationRequest(BaseModel):
    enabled: bool


@app.post("/bindings/{local_id}/participation")
async def participation(local_id: str, body: ParticipationRequest):
    raise HTTPException(409, "Administrer måledeling og styring i SMARTi Flex-portalen.")


@app.post("/bindings/{local_id}/control")
async def local_control(local_id: str, body: ParticipationRequest):
    # Revoke the local execution gate before waiting on network synchronization.
    if not body.enabled:
        blocked_local_ids.add(local_id)
    async with state_lock:
        state = load_state()
        binding = next((b for b in state["bindings"] if b["local_id"] == local_id), None)
        if not binding or binding.get("pending_remove"):
            raise HTTPException(404)
        if binding.get("recovery_hold"):
            raise HTTPException(409, "Kontroller koblingen til enheten og måleren først.")
        if body.enabled and not binding.get("entity_id", "").startswith(("switch.", "climate.")):
            raise HTTPException(422, "Denne enhetstypen støtter ikke styring ennå")
        permission = binding.get("portal_consent")
        if not permission or not binding.get("device_id"):
            raise HTTPException(409, "Vent til enheten er synkronisert før du endrer tillatelsen")
        binding["control_consent"] = body.enabled
        binding["physical_control_enabled"] = False
        binding["pending_consent"] = {"enabled": body.enabled, "version": permission["consent_version"], "request_id": str(uuid4()), "max_duration_seconds": binding["max_duration_seconds"]}
        binding.pop("consent_error", None)
        save_state(state)
    if not body.enabled:
        await restore_pending(force=True, local_id=local_id)
    await sync_now()
    return {"ok": True}


@app.post("/bindings/{local_id}/remove")
async def remove_binding(local_id: str, discard_recovery: bool = False):
    blocked_local_ids.add(local_id)
    await restore_pending(force=True, local_id=local_id)
    async with state_lock:
        state = load_state()
        binding = next((b for b in state["bindings"] if b["local_id"] == local_id), None)
        if not binding:
            raise HTTPException(404)
        if any(c.get("local_id") == local_id and c["state"] not in ("RESTORED", "REJECTED") for c in load_control()["commands"].values()):
            raise HTTPException(409, "Styringen må gjenopprettes før enheten kan fjernes. Kontroller enheten i Home Assistant.")
        if binding.get("registration_conflict") and not binding.get("device_id"):
            state["bindings"].remove(binding)
            save_state(state)
            return {"ok": True, "local_only": True}
        if binding.get("recovery_hold") or discard_recovery:
            if not binding.get("recovery_hold") or not discard_recovery or binding.get("needs_sync"):
                raise HTTPException(409, "Kontroller statusen på koblingen på nytt.")
            # A salvaged identifier is not evidence of which server record to disconnect.
            if valid_uuid(binding.get("device_id")):
                state.setdefault("discarded_recovery_ids", []).append(binding["device_id"])
            state["bindings"].remove(binding)
            save_state(state)
            return {"ok": True, "local_only": True}
        binding.update(pending_remove=True, local_enabled=False, physical_control_enabled=False)
        save_state(state)
    return {"ok": True, "pending": True}


@app.post("/bindings/{local_id}/edit")
async def edit_binding(local_id: str, body: BindingRequest):
    items, domain = await binding_selection(body)
    blocked_local_ids.add(local_id)
    await restore_pending(force=True, local_id=local_id)
    async with state_lock:
        state = load_state()
        binding = next((b for b in state["bindings"] if b["local_id"] == local_id), None)
        if not binding:
            raise HTTPException(404)
        if binding.get("recovery_hold") and not state.get("token"):
            raise HTTPException(409, "Koble til samme anlegg før du kontrollerer enheten.")
        if binding.get("recovery_hold") and valid_uuid(local_id) and "recovery_version" not in binding:
            raise HTTPException(409, "Venter på bekreftelse fra SMARTi Flex. Prøv igjen når enheten er tilgjengelig.")
        if binding.get("registration_conflict") or binding.get("recovery_unavailable"):
            raise HTTPException(409, "Koblingen kan ikke brukes. Oppdater listen og kontroller enheten i SMARTi Flex.")
        if body.recovery_version != binding.get("recovery_version"):
            raise HTTPException(409, "Tillatelsen er endret. Åpne enheten og kontroller koblingen på nytt.")
        if bool(binding.get("recovery_hold")) != body.confirm_recovery:
            raise HTTPException(409, "Kontroller koblingen og bekreft deling av målinger.")
        if any(b["local_id"] != local_id and (b["entity_id"] == body.entity_id or b["power_entity"] == body.power_entity) for b in state["bindings"]):
            raise HTTPException(409, "Enheten eller målingen brukes allerede av en annen enhet")
        if any(c.get("local_id") == local_id and c["state"] not in ("RESTORED", "REJECTED") for c in load_control()["commands"].values()):
            raise HTTPException(409, "Tidligere styring må tilbakeføres før du endrer entitet. Kontroller enheten i Home Assistant.")
        observation = sensor_observation(items[body.power_entity], binding if binding.get('power_entity') == body.power_entity else None)
        binding.update(body.model_dump(exclude_none=True))
        binding.pop("recovery_conflict", None)
        binding.update(observation)
        binding["physical_control_enabled"] = not binding.get("recovery_hold") and body.control_consent and domain in ("switch", "climate")
        binding["edit_permission_repaired"] = True
        binding.update(revision=str(uuid4()), needs_sync=True, kind=body.kind or binding.get("kind", "GENERIC_LOAD"), capabilities={"switch": ["TURN_ON", "TURN_OFF"], "climate": ["SET_TEMPERATURE"], "number": []}[domain] + ["READ_POWER"], measurement_status="Endringen venter på synkronisering med SMARTi.")
        for key in ("last_observed_at", "last_power_w", "last_upload_at"):
            binding.pop(key, None)
        save_state(state)
    await restore_pending(force=True, local_id=local_id)
    await sync_now()
    return {"ok": True}
