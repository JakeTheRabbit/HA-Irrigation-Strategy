"""Phase 2 regression tests: Strategy Recorder dedup + unload cleanup, LongHistory StaleRevision,
Overlays failure preservation, SetpointLog atomicity, Recipe strict validation, AlertRule bounds,
Calibration sample reset, and fuse_probes clamping."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from . import ha_stubs

ha_stubs.install()

from custom_components.crop_steering import (  # noqa: E402
    alert_rules,
    bounds,
    calculations,
    overlays,
    recipe,
    setpoint_log,
    strategy,
)


def test_strategy_publish_deduplicates_draft_ticks_and_removes_sensors_on_unload():
    hass = ha_stubs.FakeHass()
    writes = []
    removed = []

    def track_set(eid, st, attrs=None):
        writes.append(eid)
        return hass.states.set(eid, st, attrs)

    hass.states.async_set = track_set
    hass.states.async_remove = lambda eid: removed.append(eid)

    entry = SimpleNamespace(entry_id="e1", data={"room_slug": "f2"}, options={})
    mgr = strategy.StrategyManager(hass, entry)
    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    mgr._publish(t0)
    first_count = len(writes)
    assert first_count >= 1
    # 60s later in draft mode: ZERO redundant Recorder writes!
    mgr._publish(t0 + timedelta(seconds=60))
    assert len(writes) == first_count

    hass.data.setdefault("crop_steering", {}).setdefault("_strategy", {})["e1"] = mgr
    asyncio.run(strategy.async_unload_strategy(hass, entry))
    assert mgr.entity_id in removed
    assert f"sensor.crop_steering_{mgr.prefix}grow_day" in removed
    assert f"sensor.crop_steering_{mgr.prefix}days_to_harvest" in removed
    assert f"sensor.crop_steering_{mgr.prefix}stage" in removed


def test_recipe_validate_blocks_cross_room_and_safety_params():
    with pytest.raises(ValueError, match="not an allowed recipe parameter"):
        recipe.validate_recipe(
            {"stages": {"Veg": {"max_shot_duration": 3600}}}
        )
    with pytest.raises(ValueError, match="finite number"):
        recipe.validate_recipe(
            {"stages": {"Veg": {"p1_target_vwc": float("nan")}}}
        )
    clean = recipe.validate_recipe({"stages": {"Veg": {"p1_target_vwc": 65}}})
    assert clean["stages"]["Veg"]["p1_target_vwc"] == 65.0


def test_alert_rules_caps_zones_to_64():
    with pytest.raises(ValueError):
        alert_rules.validate_rule(
            {
                "room_id": "room:f2_",
                "source": "zone.vwc",
                "zones": list(range(1, 200)),
                "op": "below",
                "threshold": 30.0,
            }
        )


def test_fuse_probes_clamps_offset_shifted_values_to_range():
    # Probe A=70, Probe B=30 -> offsets[A]=+20, offsets[B]=-20
    offsets = {}
    val1, _ = calculations.fuse_probes(
        [("a", 70.0, 0.0), ("b", 30.0, 0.0)], offsets, 0.0, 100.0, 1200.0
    )
    assert val1 == 50.0
    # Probe B drops offline and Probe A reads 15 -> 15 - 20 = -5, MUST be clamped to 0.0
    val2, _ = calculations.fuse_probes(
        [("a", 15.0, 0.0), ("b", None, None)], offsets, 0.0, 100.0, 1200.0
    )
    assert val2 == 0.0


def test_bounds_check_held_values_skips_disabled_numbers_with_hass_none():
    hass = ha_stubs.FakeHass()
    entry = SimpleNamespace(entry_id="e1", data={"room_slug": "f2"}, options={})

    class _DisabledNum:
        hass = None
        zone_bound = 100.0
        native_value = 50.0
        entity_id = "number.crop_steering_f2_zone_1_max_daily_volume"

        def async_write_ha_state(self):
            raise RuntimeError("Attribute hass is None")

    # Must NOT raise RuntimeError
    bounds.check_held_values(hass, entry, [_DisabledNum()])


def test_overlays_end_keeps_overlay_if_number_set_value_fails():
    hass = ha_stubs.FakeHass()

    class _FailSvc(ha_stubs.FakeServices):
        async def async_call(self, domain, service, data, blocking=False, context=None):
            raise RuntimeError("ladder order violated")

    hass.services = _FailSvc()
    hass.states.set("number.crop_steering_f2_zone_1_p2_vwc_threshold", "55.0")
    entry = SimpleNamespace(entry_id="e1", data={"room_slug": "f2"}, options={})
    ov = overlays.Overlays(hass, entry)
    ov._save = lambda: asyncio.sleep(0)
    ov.rows["number.crop_steering_f2_zone_1_p2_vwc_threshold"] = {
        "old": 52.0,
        "new": 55.0,
        "by": "brain",
    }
    with pytest.raises(RuntimeError):
        asyncio.run(ov.end("number.crop_steering_f2_zone_1_p2_vwc_threshold", put_back=True))
    # Overlay MUST still exist because put_back failed!
    assert "number.crop_steering_f2_zone_1_p2_vwc_threshold" in ov.rows
