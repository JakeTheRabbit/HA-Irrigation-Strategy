"""Phase 0 regression tests for controller & dosing physical safety hotfixes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import signal

import controller


# ------------------------------------------------------------------ C-05: valve.close_valve allowed by _AuthGate
def test_auth_gate_allows_valve_close_valve_when_all_tripped(monkeypatch):
    gate = controller._AuthGate()
    gate.container = True
    gate.state = "all"
    gate.own = lambda: ("valve.zone_1",)
    monkeypatch.setattr(controller, "_GATE", gate)

    sent = []

    class _Resp:
        status_code = 200

    class _Sess:
        def post(self, url, **kwargs):
            sent.append((url, kwargs.get("json")))
            return _Resp()

    monkeypatch.setattr(controller, "_session", lambda: _Sess())
    # Use the real ha_call implementation even if an earlier test used fake_ha.install(controller)
    orig_ha_call = getattr(controller, "_REAL_HA_CALL", controller.ha_call)
    assert orig_ha_call("valve", "close_valve", entity_id="valve.zone_1") is True
    assert len(sent) == 1
    assert sent[0][0].endswith("/services/valve/close_valve")


# ------------------------------------------------------------------ C-06: async-signal-safe SIGTERM handler
def test_on_signal_never_acquires_gate_lock_or_calls_http_and_wakes_main_loop(monkeypatch):
    c = controller.Controller.__new__(controller.Controller)
    c._stop_event = controller.threading.Event()
    c._signal_stop = None
    c._exiting_now = False
    exited = []
    monkeypatch.setattr(c, "_safe_exit", lambda *_: exited.append(True))

    # Even while _GATE._lock is held, _on_signal returns immediately without deadlocking
    with controller._GATE._lock:
        c._on_signal(signal.SIGTERM, None)
        assert c._signal_stop == signal.SIGTERM
        assert c._stop_event.is_set()
        assert exited == []  # did NOT run shutdown inside signal handler

    # Main loop check dispatches _safe_exit cleanly outside signal handler
    c._check_signal()
    assert exited == [True]


# ------------------------------------------------------------------ C-07: _inflight_plan survives >5s skew & >60s open
def test_inflight_plan_matches_recorded_opened_at_under_large_clock_skew():
    c = controller.Controller.__new__(controller.Controller)
    c.hold_entities = []
    c._line_in_use = lambda room, rec, part=None: False
    c._hold_on = lambda part=None: False

    # Controller clock is 25 seconds AHEAD of HA clock (>5s skew) AND open sequence took 75s (>60s)
    started = datetime(2026, 12, 1, 12, 0, 25, tzinfo=timezone.utc)
    ha_pump_on = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    ha_valve_on = datetime(2026, 12, 1, 12, 1, 40, tzinfo=timezone.utc)
    rec = {
        "zone": 1,
        "valve": "switch.z1",
        "pump": "switch.pump",
        "started": started.isoformat(),
        "opened_done": (started + timedelta(seconds=80)).isoformat(),
        "opened_at": {
            "switch.pump": ha_pump_on.isoformat(),
            "switch.z1": ha_valve_on.isoformat(),
        },
    }
    reads = {
        "switch.z1": controller.HAState("on", {}, ha_valve_on.isoformat(), ha_valve_on.isoformat()),
        "switch.pump": controller.HAState("on", {}, ha_pump_on.isoformat(), ha_pump_on.isoformat()),
    }
    room = controller.Room.__new__(controller.Room)
    room.slug, room.prefix, room.hw = "default", "", {}
    close, left, unsure, why = c._inflight_plan(room, rec, reads)
    assert close == ["switch.z1", "switch.pump"]
    assert left == [] and unsure == [] and why == ""


# ------------------------------------------------------------------ C-04: unknown volume unit refused fail-closed
def test_set_volume_refuses_unrecognised_non_empty_unit(tmp_path, monkeypatch):
    from test_dosing_runner import make_rig

    build = make_rig(tmp_path, monkeypatch)
    r = build({"number.balance_volume": ("10", {"unit_of_measurement": "fl oz"})})
    r.config()
    assert r.runner._set_volume("number.balance_volume", 50) is False
    assert [c for c in r.fake.calls if c[1] == "set_value"] == []
