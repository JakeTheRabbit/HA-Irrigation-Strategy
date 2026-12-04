"""Phase 3 regression tests: per-pass HA state cache, modular controller refactor, and reliability fixes."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import sys
from pathlib import Path

import controller
import dosing_runner
import ha_pass_cache


class _FakeResp:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        return self._payload


class _CountingSession:
    def __init__(self, states):
        self.states = dict(states)
        self.gets = []
        self.posts = []

    def get(self, url, headers=None, timeout=None, params=None):
        self.gets.append(url)
        if url.endswith("/states"):
            rows = [{"entity_id": k, **v} for k, v in self.states.items()]
            return _FakeResp(200, rows, {"Date": "Thu, 03 Dec 2026 06:00:00 GMT"})
        eid = url.rsplit("/states/", 1)[-1]
        if eid in self.states:
            return _FakeResp(200, {"entity_id": eid, **self.states[eid]}, {"Date": "Thu, 03 Dec 2026 06:00:00 GMT"})
        return _FakeResp(404, {})

    def post(self, url, headers=None, json=None, timeout=None, params=None):
        self.posts.append((url, json))
        if "/states/" in url:
            eid = url.rsplit("/states/", 1)[-1]
            self.states[eid] = {"state": json["state"], "attributes": json.get("attributes", {})}
        elif "/services/" in url and isinstance(json, dict) and json.get("entity_id"):
            eid = json["entity_id"]
            if isinstance(eid, str) and eid in self.states:
                if url.endswith("/turn_off"):
                    self.states[eid]["state"] = "off"
                elif url.endswith("/turn_on"):
                    self.states[eid]["state"] = "on"
        return _FakeResp(200, {})


def test_pass_cache_reduces_200_reads_to_one_snapshot_and_invalidates_on_write(monkeypatch):
    states = {
        f"sensor.crop_steering_vwc_zone_{i}": {"state": str(50 + i % 10), "attributes": {"unit": "%"}}
        for i in range(1, 201)
    }
    states["switch.pump"] = {"state": "off", "attributes": {}}
    sess = _CountingSession(states)
    monkeypatch.setattr(controller, "_session", lambda: sess)
    monkeypatch.setattr(controller, "ha_get", controller._REAL_HA_GET)
    monkeypatch.setattr(controller, "ha_get_status", controller._REAL_HA_GET_STATUS)
    monkeypatch.setattr(controller, "ha_call", controller._REAL_HA_CALL)
    monkeypatch.setattr(controller, "ha_set", controller._REAL_HA_SET)
    monkeypatch.setattr(controller._GATE, "allows", lambda *a, **k: True)
    monkeypatch.setattr(controller._GATE, "saw", lambda *a, **k: None)

    rows, served_at = controller._ha_get_all_with_meta()
    assert len(sess.gets) == 1

    with ha_pass_cache.open_pass(rows, served_at=served_at, complete=True) as cache:
        for i in range(1, 201):
            st = controller.ha_get(f"sensor.crop_steering_vwc_zone_{i}")
            assert st[0] == str(50 + i % 10)
        # Missing entity answered as 404 from complete snapshot without HTTP
        code, missing = controller.ha_get_status("sensor.does_not_exist")
        assert code == 404 and missing[0] is None
        assert len(sess.gets) == 1
        assert cache.hits == 201

        # ha_call invalidates affected entity so post-write polling stays live for the rest of the pass
        assert controller.ha_call("switch", "turn_on", entity_id="switch.pump")
        assert controller.ha_get("switch.pump")[0] == "on"
        assert len(sess.gets) == 2
        sess.states["switch.pump"]["state"] = "off"
        assert controller.ha_get("switch.pump")[0] == "off"
        assert len(sess.gets) == 3

        # ha_set invalidates affected entity too
        assert controller.ha_set("sensor.crop_steering_vwc_zone_1", "61.5") == 200
        assert controller.ha_get("sensor.crop_steering_vwc_zone_1")[0] == "61.5"
        assert len(sess.gets) == 4

        # clear_active forces live reads and suspends caching for the rest of the pass
        ha_pass_cache.clear_active()
        assert controller.ha_get("sensor.crop_steering_vwc_zone_2")[0] == "52"
        assert len(sess.gets) == 5
        # Subsequent reads must stay live (never repopulated by put())
        sess.states["sensor.crop_steering_vwc_zone_2"]["state"] = "49"
        assert controller.ha_get("sensor.crop_steering_vwc_zone_2")[0] == "49"
        assert len(sess.gets) == 6


def test_pass_cache_bypasses_for_auth_probe(monkeypatch):
    sess = _CountingSession({"sensor.probe": {"state": "ok", "attributes": {}}})
    monkeypatch.setattr(controller, "_session", lambda: sess)
    monkeypatch.setattr(controller, "ha_get", controller._REAL_HA_GET)
    monkeypatch.setattr(controller, "ha_get_status", controller._REAL_HA_GET_STATUS)
    monkeypatch.setattr(controller, "ha_call", controller._REAL_HA_CALL)
    monkeypatch.setattr(controller, "ha_set", controller._REAL_HA_SET)
    monkeypatch.setattr(controller._GATE, "allows", lambda *a, **k: True)
    monkeypatch.setattr(controller._GATE, "saw", lambda *a, **k: None)

    rows = [{"entity_id": "sensor.probe", "state": "stale", "attributes": {}}]
    with ha_pass_cache.open_pass(rows, complete=True):
        assert controller.ha_get("sensor.probe")[0] == "stale"
        assert len(sess.gets) == 0
        # Auth probe must always hit HA live
        controller._GATE._probe = "sensor.probe"
        try:
            assert controller.ha_get("sensor.probe")[0] == "ok"
        finally:
            controller._GATE._probe = None
        assert len(sess.gets) == 1


def test_dosing_overfill_guard_fails_closed_on_exception():
    class _BrokenController:
        def _tank_over(self, room):
            raise RuntimeError("sensor blew up")

    runner = dosing_runner.DosingRunner.__new__(dosing_runner.DosingRunner)
    runner.c = _BrokenController()
    logs = []
    runner._log = lambda *a: logs.append(a)
    job = SimpleNamespace(room=SimpleNamespace(slug="room1"))
    assert runner._over(job) is True
    assert logs


def test_dim_rollback_failure_sets_restarted_flag(monkeypatch):
    c = controller.Controller.__new__(controller.Controller)
    room = SimpleNamespace(slug="default", _dim=None, _dimmer=SimpleNamespace(restarted=False))
    c._save_state = lambda: None
    c._dim_alert = lambda *a, **k: None
    c._light_reads = lambda light, target: False
    monkeypatch.setattr(controller, "ha_call", lambda *a, **k: True)

    c._dim(
        room,
        datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc),
        "light.grow",
        {"brightness": 255},
        128,
        "Z1 35%",
        {"floor_vwc": 40.0, "level_pct": 50.0, "after_min": 30.0, "max_h": 4.0},
    )
    assert room._dim is not None
    assert room._dimmer.restarted is True


def test_controller_decomposition_and_sensor_polling():
    ctrl_path = Path(controller.__file__)
    loc = len(ctrl_path.read_text(encoding="utf-8").splitlines())
    assert loc < 4500, f"controller.py should be decomposed below 4500 LOC, got {loc}"
    # Re-exported symbols remain intact on controller module
    for name in ("Room", "HAState", "PLUMBING_LAYOUTS", "room_gate", "next_text", "plumbing_hold"):
        assert hasattr(controller, name), f"Missing re-export {name}"
    # Every _C.<attr> referenced by any extracted mixin must exist on controller
    import re
    for mixin_path in sorted(ctrl_path.parent.glob("controller_*.py")):
        for attr in sorted(set(re.findall(r"_C\.([A-Za-z_][A-Za-z0-9_]*)", mixin_path.read_text(encoding="utf-8")))):
            assert hasattr(controller, attr), f"{mixin_path.name} references missing controller.{attr}"
    # run_store._zoneinfo caches ZoneInfo instances
    repo_root = ctrl_path.parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from custom_components.crop_steering import run_store

    tz1 = run_store._zoneinfo("UTC")
    tz2 = run_store._zoneinfo("UTC")
    assert tz1 is tz2
