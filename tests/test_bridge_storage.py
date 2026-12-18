"""Regression tests for an unreadable HA App configuration after restart."""
import asyncio
from datetime import timedelta
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path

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
