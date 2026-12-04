"""Phase 0 regression tests for integration physical safety & auth hotfixes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import sys
from types import ModuleType, SimpleNamespace

import pytest

from . import ha_stubs

ha_stubs.install()


def _install_entity_stubs():
    class _Entity:
        pass

    class _Desc:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    comp = sys.modules.setdefault(
        "homeassistant.components", ModuleType("homeassistant.components")
    )
    for name, cls_name, desc_name in (
        ("button", "ButtonEntity", "ButtonEntityDescription"),
        ("switch", "SwitchEntity", "SwitchEntityDescription"),
        ("select", "SelectEntity", "SelectEntityDescription"),
        ("number", "NumberEntity", "NumberEntityDescription"),
    ):
        fq = f"homeassistant.components.{name}"
        if fq not in sys.modules:
            mod = ModuleType(fq)
            setattr(mod, cls_name, _Entity)
            setattr(mod, desc_name, _Desc)
            if name == "number":
                mod.NumberMode = SimpleNamespace(BOX="box", SLIDER="slider")
            sys.modules[fq] = mod
            setattr(comp, name, mod)
    if "homeassistant.helpers.restore_state" not in sys.modules:

        class _RestoreEntity:
            pass

        rs = ModuleType("homeassistant.helpers.restore_state")
        rs.RestoreEntity = _RestoreEntity
        rs.async_get = lambda hass: SimpleNamespace(last_states={})
        sys.modules["homeassistant.helpers.restore_state"] = rs
    if "homeassistant.helpers.entity" not in sys.modules:
        ent = ModuleType("homeassistant.helpers.entity")
        ent.DeviceInfo = dict
        ent.EntityCategory = SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")
        sys.modules["homeassistant.helpers.entity"] = ent
    if "homeassistant.helpers.entity_platform" not in sys.modules:
        ep = ModuleType("homeassistant.helpers.entity_platform")
        ep.AddEntitiesCallback = object
        sys.modules["homeassistant.helpers.entity_platform"] = ep
    if "homeassistant.helpers.device_registry" not in sys.modules:
        dr = ModuleType("homeassistant.helpers.device_registry")
        dr.DeviceInfo = dict
        sys.modules["homeassistant.helpers.device_registry"] = dr
    if "homeassistant.helpers.event" not in sys.modules:
        ev = ModuleType("homeassistant.helpers.event")
        ev.async_track_time_interval = lambda *a, **k: (lambda: None)
        ev.async_track_state_change_event = lambda *a, **k: (lambda: None)
        ev.async_call_later = lambda *a, **k: (lambda: None)
        sys.modules["homeassistant.helpers.event"] = ev
    if "homeassistant.helpers.issue_registry" not in sys.modules:
        ir = ModuleType("homeassistant.helpers.issue_registry")
        ir.IssueSeverity = SimpleNamespace(
            CRITICAL="critical", ERROR="error", WARNING="warning"
        )
        ir.async_create_issue = lambda *a, **k: None
        ir.async_delete_issue = lambda *a, **k: None
        sys.modules["homeassistant.helpers.issue_registry"] = ir
    hc = sys.modules.get("homeassistant.const")
    if hc is not None:
        if not hasattr(hc, "PERCENTAGE"):
            hc.PERCENTAGE = "%"
        if not hasattr(hc, "UnitOfTime"):
            hc.UnitOfTime = SimpleNamespace(SECONDS="s", MINUTES="min", HOURS="h")
        if not hasattr(hc, "UnitOfVolume"):
            hc.UnitOfVolume = SimpleNamespace(LITERS="L", MILLILITERS="mL")


_install_entity_stubs()

from custom_components.crop_steering import (  # noqa: E402
    admin,
    button,
    dosing_api,
    number,
    probe_offsets,
    safety_ops,
    select,
    shot_backstop,
    stock_api,
    switch,
)


class _MemStore:
    def __init__(self, value=None):
        self.value = value

    async def async_load(self):
        return self.value

    async def async_save(self, value):
        self.value = value


def _make_auth(users: dict[str, bool]):
    class _Auth:
        async def async_get_user(self, uid):
            if uid not in users:
                return None
            return SimpleNamespace(id=uid, is_admin=users[uid])

    return _Auth()


def _entry(slug="f2", entry_id="e1"):
    return SimpleNamespace(entry_id=entry_id, data={"room_slug": slug}, options={})


# ------------------------------------------------------------------ C-01: _write_flow unit conversion
def test_write_flow_converts_ml_min_and_l_h_and_refuses_unknown():
    hass = ha_stubs.FakeHass()
    written = []

    class _Svc(ha_stubs.FakeServices):
        async def async_call(self, domain, service, data, blocking=False):
            await super().async_call(domain, service, data, blocking)
            if service == "set_value":
                written.append((data["entity_id"], data["value"]))
                cur = hass.states.get(data["entity_id"])
                attrs = dict(cur.attributes) if cur else {}
                hass.states.set(data["entity_id"], str(data["value"]), attrs)

    hass.services = _Svc()
    entry = _entry("f2")
    store = dosing_api.DosingStore(hass, entry)

    # mL/min: 5.0 mL/s -> 300 mL/min (NOT 5!)
    hass.states.set("number.pump_flow_min", "100", {"unit_of_measurement": "mL/min"})
    assert asyncio.run(store._write_flow("number.pump_flow_min", 5.0)) is True
    assert written[-1] == ("number.pump_flow_min", 300)

    # L/h: 5.0 mL/s -> 18 L/h
    hass.states.set("number.pump_flow_lh", "10", {"unit_of_measurement": "L/h"})
    assert asyncio.run(store._write_flow("number.pump_flow_lh", 5.0)) is True
    assert written[-1] == ("number.pump_flow_lh", 18)

    # Unknown non-empty unit -> refused
    hass.states.set("number.pump_flow_bad", "10", {"unit_of_measurement": "mL/h"})
    assert asyncio.run(store._write_flow("number.pump_flow_bad", 5.0)) is False


# ------------------------------------------------------------------ H-07: stock_api._flow unit conversion
def test_stock_flow_converts_ml_min_and_refuses_unknown():
    hass = ha_stubs.FakeHass()
    entry = _entry("f2")
    store = stock_api.StockStore(hass, entry)

    hass.states.set("number.p_flow", "120", {"unit_of_measurement": "mL/min"})
    assert store._flow(
        {"flow_entity": "number.p_flow", "calibrated_ml_min": 60}
    ) == pytest.approx(2.0)

    hass.states.set("number.p_flow_bad", "120", {"unit_of_measurement": "gal/min"})
    assert (
        store._flow({"flow_entity": "number.p_flow_bad", "calibrated_ml_min": 60})
        is None
    )

    # Unavailable flow entity falls back to calibrated_ml_min / 60
    hass.states.set(
        "number.p_flow_off", "unavailable", {"unit_of_measurement": "mL/min"}
    )
    assert store._flow(
        {"flow_entity": "number.p_flow_off", "calibrated_ml_min": 180}
    ) == pytest.approx(3.0)


# ------------------------------------------------------------------ C-02: permittivity curve monotonicity
@pytest.mark.parametrize("curve", ["generic_soilless", "generic_rockwool"])
def test_permittivity_curves_never_invert_at_high_moisture(curve):
    prev = probe_offsets.apply(10.0, 0.0, curve)
    for raw in (20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 100.0):
        val = probe_offsets.apply(raw, 0.0, curve)
        assert val >= prev, f"{curve} inverted at raw={raw}: {val} < {prev}"
        assert val <= 100.0
        prev = val
    # Saturated media must NEVER look dry (<40%)
    assert probe_offsets.apply(60.0, 0.0, "generic_soilless") > 55.0
    assert probe_offsets.apply(80.0, 0.0, "generic_rockwool") > 65.0


# ------------------------------------------------------------------ H-01: shot_backstop fixes
def test_shot_backstop_respects_unreadable_valve_and_retries_past_attempts(monkeypatch):
    hass = ha_stubs.FakeHass()
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    shot_state = SimpleNamespace(
        state="open",
        last_updated=now,
        attributes={
            "zone": 1,
            "valve": "switch.z1",
            "mainline": "switch.main",
            "pump": "switch.pump",
            "opened_s": 5.0,
            "max_s": 30.0,
            "started": now.isoformat(),
        },
    )
    # An unreadable valve is not touched and nothing upstream of it is
    hass.states.set("switch.z1", "unavailable", last_changed=now)
    hass.states.set("switch.main", "on", last_changed=now - timedelta(seconds=3))
    hass.states.set("switch.pump", "on", last_changed=now - timedelta(seconds=4))

    found = shot_backstop.plan(hass, shot_state)
    assert found == ([], "switch.z1 cannot be read")

    # A stuck-ON valve is retried past ATTEMPTS on RETRY_EVERY_TICKS backoff
    entry = _entry("f2")
    mem = {}
    guard = shot_backstop.Backstop(hass, entry, mem)
    guard._store = _MemStore()
    hass.states.set("switch.z1", "on", last_changed=now - timedelta(seconds=1))
    hass.states.set(
        guard.entity_id,
        "open",
        {
            "zone": 1,
            "valve": "switch.z1",
            "opened_s": 5.0,
            "max_s": 30.0,
            "started": now.isoformat(),
        },
        last_updated=now,
    )
    attempts = []

    async def fake_switch_off(_hass, entities):
        attempts.append(list(entities))
        return list(entities)

    monkeypatch.setattr(shot_backstop, "switch_off", fake_switch_off)
    monkeypatch.setattr(guard, "_report", lambda *a, **k: None)
    t = [100.0]
    guard.clock = lambda: t[0]
    asyncio.run(guard.tick())
    t[0] = 200.0  # past max_s + GRACE_S
    for _ in range(shot_backstop.ATTEMPTS + shot_backstop.RETRY_EVERY_TICKS):
        asyncio.run(guard.tick())
    assert len(attempts) == shot_backstop.ATTEMPTS + 1


def test_shot_backstop_restores_persisted_open_shot_after_ha_restart():
    hass = ha_stubs.FakeHass()
    entry = _entry("f2")
    mem = {}
    guard = shot_backstop.Backstop(hass, entry, mem)
    now = datetime.now(timezone.utc)
    guard._store = _MemStore(
        {
            "state": "open",
            "last_updated": now.isoformat(),
            "attributes": {
                "zone": 1,
                "valve": "switch.z1",
                "opened_s": 5.0,
                "max_s": 60.0,
                "started": now.isoformat(),
            },
        }
    )
    hass.states.set("switch.z1", "on", last_changed=now)
    t = [100.0]
    guard.clock = lambda: t[0]

    asyncio.run(guard.tick())
    assert guard.memory.get("shot") is not None

    # Second tick before timeout: live entity is still absent, restored snapshot must NOT be cleared
    t[0] = 110.0
    asyncio.run(guard.tick())
    assert guard.memory.get("shot") is not None
    assert guard._store.value is not None


# ------------------------------------------------------------------ H-02: safety_ops stops dosing hardware
def test_safety_ops_room_devices_includes_dosing_and_batch_hardware():
    data = {
        "hardware": {
            "pump_switch": "switch.irr_pump",
            "main_line_switch": "switch.main",
        },
        "zones": {"1": {"zone_switch": "switch.z1"}},
    }
    dosing_data = {
        "pumps": [{"id": "p1", "power_entity": "switch.dose_p1"}],
        "batch": {
            "fill_valve": "valve.batch_fill",
            "mix_pump": "switch.mix_pump",
            "mix_valves": ["switch.mix_v1"],
        },
    }
    devs = safety_ops.room_devices(data, dosing_data)
    assert set(devs) == {
        "switch.irr_pump",
        "switch.main",
        "switch.z1",
        "switch.dose_p1",
        "valve.batch_fill",
        "switch.mix_pump",
        "switch.mix_v1",
    }


# ------------------------------------------------------------------ C-08: non-admin entity bypass closed
def test_non_admin_blocked_on_mutating_entities_but_allowed_emergency_stops():
    hass = ha_stubs.FakeHass()
    hass.auth = _make_auth({"staff": False, "boss": True})
    entry = _entry("default")

    staff_ctx = SimpleNamespace(user_id="staff")
    admin_ctx = SimpleNamespace(user_id="boss")

    # Test shot button requires admin
    btn = button.CropSteeringTestShotButton(entry, 1)
    btn.hass = hass
    btn._context = staff_ctx
    with pytest.raises(admin.Forbidden):
        asyncio.run(btn.async_press())
    btn._context = admin_ctx
    asyncio.run(btn.async_press())

    # Switch: arming engine_enabled requires admin, disarming (turn_off) is allowed for staff
    sw_desc = SimpleNamespace(key="engine_enabled", name="Engine Enabled")
    sw = switch.CropSteeringSwitch(entry, sw_desc)
    sw.hass = hass
    sw.entity_id = "switch.crop_steering_engine_enabled"
    sw.async_write_ha_state = lambda: None
    sw._context = staff_ctx
    with pytest.raises(admin.Forbidden):
        asyncio.run(sw.async_turn_on())
    asyncio.run(sw.async_turn_off())  # emergency stop allowed

    # Disabling max_run_latch requires admin even on turn_off
    latch_desc = SimpleNamespace(key="max_run_latch", name="Max Run Latch")
    latch = switch.CropSteeringSwitch(entry, latch_desc)
    latch.hass = hass
    latch.entity_id = "switch.crop_steering_max_run_latch"
    latch.async_write_ha_state = lambda: None
    latch._context = staff_ctx
    with pytest.raises(admin.Forbidden):
        asyncio.run(latch.async_turn_off())

    # Select requires admin
    sel_desc = SimpleNamespace(
        key="zone_1_set_phase", name="Set Phase", options=["P1", "P2"]
    )
    sel = select.CropSteeringSelect(entry, sel_desc)
    sel.hass = hass
    sel.entity_id = "select.crop_steering_zone_1_set_phase"
    sel.async_write_ha_state = lambda: None
    sel._context = staff_ctx
    with pytest.raises(admin.Forbidden):
        asyncio.run(sel.async_select_option("P1"))

    # Number requires admin
    num_desc = SimpleNamespace(
        key="max_shot_duration",
        name="Max Shot Duration",
        native_min_value=1,
        native_max_value=3600,
        native_step=1,
        native_unit_of_measurement="s",
    )
    num = number.CropSteeringNumber(entry, num_desc, 300.0, {})
    num.hass = hass
    num.entity_id = "number.crop_steering_max_shot_duration"
    num.async_write_ha_state = lambda: None
    num._context = staff_ctx
    with pytest.raises(admin.Forbidden):
        asyncio.run(num.async_set_native_value(3600.0))
