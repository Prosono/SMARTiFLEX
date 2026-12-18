"""Regression tests for an unreadable HA App configuration after restart."""
import asyncio
from datetime import timedelta
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def restart(tmp_path, monkeypatch):
    path = Path(os.environ.get("SMARTIFLEX_BRIDGE_TEST_PATH", Path(__file__).resolve().parents[1] / "smartiflex/bridge.py"))
    monkeypatch.setenv("SMARTIFLEX_ALLOW_LOCAL_HTTP", "1")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    def forbid_network(*args, **kwargs):
        pytest.fail("Storage recovery must stay local")

    monkeypatch.setattr(httpx, "AsyncClient", forbid_network)

    def start():
        # Re-importing the bridge registers a fresh stream handler each time.
        monkeypatch.setattr(logging.getLogger("smartiflex.bridge"), "handlers", [])
        spec = importlib.util.spec_from_file_location("bridge_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        monkeypatch.setattr(module, "DATA_DIR", tmp_path)
        monkeypatch.setattr(module, "STATE_PATH", tmp_path / "state.json")
        return module

    return start


@pytest.fixture
def corrupt_state(tmp_path):
    # A pre-upgrade installation, with no backup. Reproduce the log's offset
    # using synthetic data and a truncated binding, without calling save_state.
    data = (b'{"installation_id":"installation-1","token":"test-secret",'
            b'"bindings":[{"local_id":"local-switch","entity_id":"switch.heater",'
            b'"physical_control_enabled":').ljust(157290)
    with pytest.raises(json.JSONDecodeError) as error:
        json.loads(data)
    assert error.value.pos == 157290
    (tmp_path / "state.json").write_bytes(data)
    return data


def test_unreadable_state_reports_offline_across_restarts(restart, corrupt_state):
    for _ in range(2):
        bridge = restart()
        with TestClient(bridge.app, raise_server_exceptions=False) as client:
            bridge.runtime.update(connection="ONLINE", cloud_control_enabled=True,
                                  active_dispatch_ids=["old"], market_dispatch_ids=["old"],
                                  control_lease_at=bridge.utcnow().isoformat(),
                                  execution_notifications=[{"id": "old"}])
            response = client.get("/status")
            assert response.status_code == 200
            status = response.json()
            assert status["storage_error"] is True
            assert status["connection"] == "OFFLINE"
            assert status["paired"] is False
            assert status["bindings"] == []
            assert status["physical_control_enabled"] is False
            assert not status.get("active_dispatch_ids")
            assert not status.get("market_dispatch_ids")
            assert not status.get("execution_notifications")
            assert not status.get("control_lease_at")
            assert not status.get("cloud_control_enabled")
            assert "sikkerhetskop" in status["error"].lower()
            assert "test-secret" not in response.text
            assert "switch.heater" not in response.text
        assert bridge.STATE_PATH.read_bytes() == corrupt_state


def test_corrupt_state_does_not_permit_new_pairing(restart, corrupt_state):
    bridge = restart()
    with TestClient(bridge.app, raise_server_exceptions=False) as client:
        response = client.post("/pair", headers={"X-CSRF-Token": bridge.CSRF}, json={"code": "p" * 40})
        assert response.status_code == 503
        assert "test-secret" not in response.text
        assert "p" * 40 not in response.text
    assert bridge.STATE_PATH.read_bytes() == corrupt_state


@pytest.mark.parametrize("on_startup", [False, True], ids=["watchdog", "restart-reconciliation"])
def test_restore_held_switch_and_keep_outbox_with_corrupt_state(restart, corrupt_state, monkeypatch, on_startup):
    bridge = restart()
    now = bridge.utcnow()
    entity = {"entity_id": "switch.heater", "state": "off", "last_changed": now.isoformat(),
              "context": {"id": "our-off", "user_id": None}}
    journal = bridge.load_control()
    journal["commands"]["dispatch-1"] = {
        "state": "ACTIVE", "hold_off": True, "installation_id": "installation-1",
        "local_id": "local-switch", "device_id": "switch-id", "entity_id": "switch.heater",
        "expires_at": (now + timedelta(minutes=10)).isoformat(), "prepared_at": now.isoformat(),
        "prior_state": {"state": "on", "attributes": {}}, "off_signature": bridge.state_signature(entity),
    }
    bridge.queue_control_result(journal, "dispatch-1", "EXECUTED", physical_execution=True, observed_at=now.isoformat())
    bridge.save_control(journal)
    pending = journal["outbox"][0]
    calls = []

    async def read(entity_id):
        assert entity_id == entity["entity_id"]
        return dict(entity)

    async def act(entity_id, service):
        calls.append(service)
        entity.update(state="on", context={"id": "our-on", "user_id": None})
        return await read(entity_id)

    bridge = restart()
    monkeypatch.setattr(bridge, "ha_entity", read)
    monkeypatch.setattr(bridge, "ha_switch", act)
    asyncio.run(bridge.restore_pending(force=on_startup, preserve_active=on_startup))
    assert calls == ["turn_on"]
    asyncio.run(bridge.restore_pending())
    assert calls == ["turn_on"]
    restored = bridge.load_control()
    assert restored["commands"]["dispatch-1"]["state"] == "RESTORED"
    assert restored["outbox"][0] == pending
    assert [entry["result"]["status"] for entry in restored["outbox"]] == ["EXECUTED", "RESTORED"]
    assert bridge.STATE_PATH.read_bytes() == corrupt_state


def snapshot(enabled=False):
    return {"portal_managed": 2, "installation_id": "same-home", "bindings": [
        {"local_id": "local-switch", "entity_id": "switch.test", "local_enabled": True,
         "physical_control_enabled": enabled, "control_consent": enabled, "max_duration_seconds": 3600}],
        "processed": {"already-handled": {"status": "SIMULATED"}}}


@pytest.mark.parametrize("bad_primary", [b"", b'{"bindings": ', b"\xff\x00", None])
def test_verified_recovery_after_upgrade_and_restart(restart, tmp_path, bad_primary):
    bridge = restart()
    state = snapshot()
    state["bindings"][0]["pending_consent"] = {"enabled": False, "version": 7, "request_id": "revoke"}
    raw = json.dumps(state).encode()
    bridge.STATE_PATH.write_bytes(raw)  # installed by 0.9.14
    assert bridge.load_state() == state
    assert (tmp_path / "state.backup.json").read_bytes() == raw
    if bad_primary is None:
        bridge.STATE_PATH.unlink()
    else:
        bridge.STATE_PATH.write_bytes(bad_primary)
    bridge = restart()
    status = asyncio.run(bridge.status())
    assert status["storage_recovered"] and not status["physical_control_enabled"]
    assert bridge.STATE_PATH.read_bytes() == raw
    if bad_primary is not None:
        assert (tmp_path / "state.corrupt.json").read_bytes() == bad_primary
    for path in tmp_path.glob("state*"):
        assert path.stat().st_mode & 0o077 == 0
    assert restart().load_state() == state


def test_disconnect_replaces_both_copies_before_recovery(restart, tmp_path):
    bridge = restart()
    bridge.save_state({**snapshot(True), "token": "old-secret"})
    asyncio.run(bridge.disconnect())
    assert b"old-secret" not in (tmp_path / "state.backup.json").read_bytes()
    bridge.STATE_PATH.write_bytes(b"")
    state = restart().load_state()
    assert "token" not in state
    assert not state["bindings"][0]["physical_control_enabled"]
    assert state["installation_id"] == "same-home"


@pytest.mark.parametrize("target", ["state.backup.json", "state.json"])
def test_conflicting_valid_files_never_replay_a_grant(restart, tmp_path, target):
    bridge = restart()
    bridge.save_state(snapshot(True))
    (tmp_path / target).write_text(json.dumps(snapshot(False)))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert asyncio.run(restart().status())["storage_error"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize("damage", ["old-copy", "bad-copy", "no-checksum", "wrong-checksum"])
def test_corruption_never_uses_unverified_backup(restart, tmp_path, damage):
    bridge = restart()
    bridge.save_state(snapshot(False))
    bridge.STATE_PATH.write_bytes(b"truncated")
    if damage == "old-copy":
        (tmp_path / "state.backup.json").write_text(json.dumps(snapshot(True)))
    elif damage == "bad-copy":
        (tmp_path / "state.backup.json").write_bytes(b"damaged")
    elif damage == "no-checksum":
        (tmp_path / "state.sha256").unlink()
    else:
        (tmp_path / "state.sha256").write_bytes(b"wrong")
    assert asyncio.run(restart().status())["storage_error"]
    assert bridge.STATE_PATH.read_bytes() == b"truncated"


def test_repairs_only_provable_legacy_separator_damage_at_log_position(restart, tmp_path):
    bridge = restart()
    state = {**snapshot(), "padding": "", "token": "synthetic"}
    marker = b' "synthetic"'
    state["padding"] = "x" * (157290 - json.dumps(state).encode().index(marker))
    damaged = json.dumps(state).encode().replace(marker, b'\0"synthetic"')
    with pytest.raises(json.JSONDecodeError) as error:
        json.loads(damaged)
    assert error.value.pos == 157290 and error.value.msg == "Expecting value"
    bridge.STATE_PATH.write_bytes(damaged)
    assert bridge.load_state() == state
    assert bridge.runtime["storage_recovered"]
    assert (tmp_path / "state.corrupt.json").read_bytes() == damaged
    assert restart().load_state() == state


@pytest.mark.parametrize("invalid", [b"[]", b"{}", b'{"bindings":[null]}', b'{"bindings":[{}]}',
    b'{"bindings": [], "token": "a\0b"}', b'{"bindings": [], "number": \0' + b'2}',
    b'{"bindings":[{"local_id":"d","local_enabled":"false"}]}'])
def test_no_guessing_at_legacy_fields(restart, tmp_path, invalid):
    bridge = restart()
    bridge.STATE_PATH.write_bytes(invalid)
    assert asyncio.run(bridge.status())["storage_error"]
    assert bridge.STATE_PATH.read_bytes() == invalid
    assert not (tmp_path / "state.backup.json").exists()


@pytest.mark.parametrize("failed_rename", ["state.json", "state.sha256"])
def test_interrupted_revocation_does_not_restore_old_consent(restart, tmp_path, monkeypatch, failed_rename):
    bridge = restart()
    bridge.save_state(snapshot(True))
    replace = os.replace

    def fail(src, dst):
        if dst.name == failed_rename:
            raise OSError("interrupted")
        replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fail)
        with pytest.raises(bridge.StateUnavailable):
            bridge.save_state(snapshot(False))
    assert not list(tmp_path.glob(".state*"))
    bridge = restart()
    if failed_rename == "state.json":
        assert asyncio.run(bridge.status())["storage_error"]
    else:
        assert bridge.load_state() == snapshot(False)
        assert (tmp_path / "state.sha256").read_text() == hashlib.sha256(bridge.STATE_PATH.read_bytes()).hexdigest()


def test_inaccessible_state_is_not_a_new_installation(restart, monkeypatch):
    bridge = restart()
    original = Path.read_bytes

    def denied(path):
        if path == bridge.STATE_PATH:
            raise PermissionError("private details")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", denied)
    status = asyncio.run(bridge.status())
    assert status["storage_error"] and "lagringsplass" in status["error"]
    assert "private details" not in str(status)


def old_binding(index):
    return {"name": f"Heater {index}", "entity_id": f"switch.heater_{index}",
            "power_entity": f"sensor.power_{index}", "estimated_w": 1200,
            "local_id": str(uuid4()), "device_id": str(uuid4()), "kind": "OVEN",
            "control_consent": True, "physical_control_enabled": True, "local_enabled": True,
            "needs_sync": True, "pending_consent": {"enabled": True, "version": 5},
            "portal_consent": {"constraints": {"planning_capacity": {"buckets": {"hour": 1234}}}}}


def damaged_file(rows, site, *, cut=False):
    legacy = {"bindings": rows, "processed": {"old": {"status": "SIMULATED"}},
              "cloud_url": "https://flex.smarti.dev", "token": "synthetic-credential",
              "installation_id": site, "portal_managed": 2}
    raw = json.dumps(legacy).encode()
    needle = b'"hour": 1234'
    if cut:
        return raw[:raw.index(needle)] + b'"hour": '
    return raw.replace(needle, b'"hour": ' + b'\x00' * 4, 1)


def completed_command(binding, site):
    return {"state": "RESTORED", "installation_id": site,
            **{k: binding[k] for k in ("local_id", "device_id", "entity_id")}}


def test_legacy_recovery_is_reviewed_local_and_restart_safe(restart, tmp_path):
    bridge = restart()
    site = str(uuid4())
    rows = [old_binding(i) for i in range(6)]
    rows[0] = {"sensor_state": "", **rows[0]}
    probe = damaged_file(rows, site)
    rows[0]["sensor_state"] = "x" * (157290 - probe.index(b"\x00"))
    raw = damaged_file(rows, site)
    with pytest.raises(json.JSONDecodeError) as exc:
        json.loads(raw)
    assert exc.value.pos == 157290
    bridge.STATE_PATH.write_bytes(raw)
    with TestClient(bridge.app, raise_server_exceptions=False) as client:
        response = client.get("/status")
        assert response.status_code == 200 and "157291" in response.json()["storage_diagnostic"]
        preview = response.json()["recovery"]
        assert not preview["partial"] and len(preview["devices"]) == 6
        assert set(preview["devices"][0]) == {"name", "entity_id", "power_entity"}
        for secret in (site, "synthetic-credential", "planning_capacity", rows[0]["device_id"]):
            assert secret not in response.text
        payload = {"key": preview["key"]}
        assert client.post("/recover", json=payload).status_code == 403
        client.headers["X-CSRF-Token"] = bridge.CSRF
        assert client.post("/recover", json={"key": "0" * 64}).status_code == 409
        assert bridge.STATE_PATH.read_bytes() == raw
        assert client.post("/recover", json=payload).status_code == 200
        assert client.post("/recover", json=payload).status_code == 409
        status = client.get("/status").json()
        assert not status["paired"] and not status.get("storage_error")
        assert not status["physical_control_enabled"]
    archive = tmp_path / "state.pre-recovery.json"
    assert archive.read_bytes() == raw and archive.stat().st_mode & 0o077 == 0
    state = restart().load_state()
    assert state["installation_id"] == site and "token" not in state and "cloud_url" not in state
    assert len(state["bindings"]) == len(rows)
    for binding, old in zip(state["bindings"], rows):
        assert all(binding[k] == old[k] for k in ("device_id", "local_id", "entity_id", "power_entity"))
        assert binding["recovery_hold"] and not binding["local_enabled"]
        assert not binding["control_consent"] and not binding["physical_control_enabled"]
        assert not {"pending_consent", "needs_sync", "portal_consent", "revision"} & binding.keys()
        assert not bridge.locally_permitted(binding, bridge.load_control())


def test_cut_file_requires_exact_journal_match_and_preserves_outbox(restart, tmp_path):
    bridge = restart()
    site, row = str(uuid4()), old_binding(1)
    bridge.STATE_PATH.write_bytes(damaged_file([row], site, cut=True))
    assert not asyncio.run(bridge.status())["recovery"]
    item = completed_command(row, site)
    journal = {"commands": {"old-id": {**item, "device_id": str(uuid4())}},
               "outbox": [{"installation_id": site, "command_id": "old-id", "id": "saved"}]}
    bridge.save_control(journal)
    assert not asyncio.run(bridge.status())["recovery"]
    journal["commands"]["old-id"] = item
    bridge.save_control(journal)
    before = (tmp_path / "control.json").read_bytes()
    status = asyncio.run(bridge.status())
    assert "slutter" in status["storage_diagnostic"] and status["recovery"]["partial"]
    asyncio.run(bridge.recover(bridge.RecoveryRequest(key=status["recovery"]["key"])))
    assert (tmp_path / "control.json").read_bytes() == before
    assert bridge.load_state()["installation_id"] == site
    assert bridge.load_state()["bindings"][0]["recovery_hold"]


@pytest.mark.parametrize("problem", ["changed", "duplicate", "different-site", "unresolved", "backup", "archived"])
def test_conflicts_preserve_original_and_refuse_recovery(restart, tmp_path, problem):
    bridge = restart()
    row, site = old_binding(1), str(uuid4())
    original = damaged_file([row], site)
    bridge.STATE_PATH.write_bytes(original)
    preview = asyncio.run(bridge.status())["recovery"]
    if problem == "changed":
        bridge.STATE_PATH.write_bytes(damaged_file([old_binding(2)], site))
    elif problem == "duplicate":
        bridge.STATE_PATH.write_bytes(damaged_file([row, row], site))
    elif problem == "backup":
        (tmp_path / "state.backup.json").write_bytes(b"invalid")
    elif problem == "archived":
        (tmp_path / "state.pre-recovery.json").write_bytes(b"other")
    else:
        item = completed_command(row, str(uuid4()) if problem == "different-site" else site)
        if problem == "unresolved":
            item["state"] = "RESTORE_FAILED"
        bridge.save_control({"commands": {"id": item}, "outbox": []})
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(bridge.HTTPException) as caught:
        asyncio.run(bridge.recover(bridge.RecoveryRequest(key=preview["key"])))
    assert caught.value.status_code == 409
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_error_in_first_key_or_unknown_format_has_no_recovery(restart):
    bridge = restart()
    for damaged in (b'{"bindings": [{', b'{"bindings": [', b'{"bindings": [{"device_id": ', b'not json'):
        bridge.STATE_PATH.write_bytes(damaged)
        status = asyncio.run(bridge.status())
        assert status["storage_error"] and not status["recovery"]


def test_truncated_simulation_history_and_retry_after_write_failure(restart, tmp_path, monkeypatch):
    bridge = restart()
    row = old_binding(1)
    row.pop("portal_consent")
    site = str(uuid4())
    bridge.save_control({"commands": {"old": completed_command(row, site)}, "outbox": []})
    prefix = json.dumps({"bindings": [row]}).encode()[:-1]
    raw = (prefix + b', "processed": {"simulation": ').ljust(157290)
    bridge.STATE_PATH.write_bytes(raw)
    preview = asyncio.run(bridge.status())["recovery"]
    assert not preview["partial"] and len(preview["devices"]) == 1
    request = bridge.RecoveryRequest(key=preview["key"])
    replace = os.replace

    def interrupted(src, dst):
        if dst == bridge.STATE_PATH:
            raise OSError("storage full")
        replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", interrupted)
        with pytest.raises(bridge.StateUnavailable):
            asyncio.run(bridge.recover(request))
    assert bridge.STATE_PATH.read_bytes() == raw
    assert not (tmp_path / "state.backup.json").exists()
    asyncio.run(bridge.recover(request))
    assert (tmp_path / "state.pre-recovery.json").read_bytes() == raw
    assert restart().load_state()["bindings"][0]["recovery_hold"]


def test_discard_unconfirmed_row_is_local_only(restart):
    bridge = restart()
    row = old_binding(1)
    bridge.STATE_PATH.write_bytes(damaged_file([row], str(uuid4())))
    offer = asyncio.run(bridge.status())["recovery"]
    asyncio.run(bridge.recover(bridge.RecoveryRequest(key=offer["key"])))
    with pytest.raises(bridge.HTTPException) as blocked:
        asyncio.run(bridge.remove_binding(row["local_id"]))
    assert blocked.value.status_code == 409
    result = asyncio.run(bridge.remove_binding(row["local_id"], discard_recovery=True))
    assert result["local_only"] and not bridge.load_state()["bindings"]
