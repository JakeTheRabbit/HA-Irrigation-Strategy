"""A hold (the `hold_entities` option) can name its room: `room=entity` holds that room only.

Every hold used to hold every room. On a production install, the F1 tank-fill helper
(input_boolean.f1_batch_tank_nutrients_injecting_active) stayed on for three hours after a fill
timed out, and the F2 room, on its own pump and tank, got no shots in that time. Now an entry
`f1=input_boolean.f1_tank_fill` holds the f1 room, and any room on the same pump or main line,
and no other. A bare entity still holds every room, as before, so an existing option is unchanged.
A room name the controller does not have holds every room: a typo stops shots, never lets them through.
"""

from datetime import datetime

import pytest

import controller
from test_controller import _build, _desc

pytestmark = pytest.mark.usefixtures("settings_built_in")

F2_KILL = "input_boolean.f2_kill"
F1_KILL = "switch.crop_steering_f1_engine_enabled"
F1_HOLD = "input_boolean.f1_tank_fill"
F2_HOLD = "input_boolean.f2_fill_mode"


class _Clock(datetime):
    current = datetime(2026, 12, 22, 14, 0)

    @classmethod
    def now(cls, tz=None):
        return cls.current if tz is None else cls.current.astimezone(tz)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    _Clock.current = _Clock(2026, 12, 22, 14, 0)
    monkeypatch.setattr(controller, "datetime", _Clock)
    seconds = {"now": 0.0}
    monkeypatch.setattr(controller.time, "monotonic", lambda: seconds["now"])
    monkeypatch.setattr(
        controller.time, "sleep", lambda dt: seconds.__setitem__("now", seconds["now"] + dt)
    )


def _rooms(holds, f1_pump="switch.f1_pump", f1_main="switch.f1_main"):
    """The default room (F2) and an f1 room, each on its own pump and main line unless a test says not."""
    states = {
        "sensor.crop_steering_engine_config": ("ok", _desc(
            pump="switch.f2_pump", mainline="switch.f2_main", valves={"1": "switch.f2_v1"},
            enable_flag=F2_KILL)),
        "sensor.crop_steering_f1_engine_config": ("ok", _desc(
            prefix="f1_", slug="f1", pump=f1_pump, mainline=f1_main, valves={"1": "switch.f1_v1"},
            enable_flag=F1_KILL)),
        F2_KILL: ("on", {}),
        F1_KILL: ("on", {}),
        F1_HOLD: ("off", {}),
        F2_HOLD: ("off", {}),
    }
    for prefix in ("", "f1_"):
        for switch, state in (("room_active", "on"), ("system_enabled", "on"),
                              ("auto_irrigation_enabled", "on"), ("zone_1_enabled", "on"),
                              ("zone_1_manual_override", "off")):
            states[f"switch.crop_steering_{prefix}{switch}"] = (state, {})
    c, fake = _build({"num_zones": 1, "enable_flag": F2_KILL, "hold_entities": list(holds)}, states=states)
    c._rediscover(_Clock.current)
    f2 = next(r for r in c.rooms if r.slug == "default")
    f1 = next(r for r in c.rooms if r.slug == "f1")
    assert c._blocked(f2, 1) is None and c._blocked(f1, 1) is None
    return c, fake, f2, f1


def test_a_hold_named_for_f1_holds_f1_and_leaves_f2_watering():
    c, fake, f2, f1 = _rooms([f"default={F2_HOLD}", f"f1={F1_HOLD}"])
    fake.set_state(F1_HOLD, "on")
    assert c._blocked(f1, 1) == "external hold (f1_tank_fill)"
    assert c._blocked(f2, 1) is None
    assert c.holds_for(f2) == [F2_HOLD] and c.holds_for(f1) == [F1_HOLD]


def test_f2s_own_hold_holds_f2_and_not_f1():
    c, fake, f2, f1 = _rooms([f"default={F2_HOLD}", f"f1={F1_HOLD}"])
    fake.set_state(F2_HOLD, "on")
    assert c._blocked(f2, 1) == "external hold (f2_fill_mode)"
    assert c._blocked(f1, 1) is None


def test_a_bare_hold_still_holds_every_room():
    c, fake, f2, f1 = _rooms([F1_HOLD])
    fake.set_state(F1_HOLD, "on")
    assert c._blocked(f1, 1) == "external hold (f1_tank_fill)"
    assert c._blocked(f2, 1) == "external hold (f1_tank_fill)"


def test_a_room_name_the_controller_does_not_have_holds_every_room():
    c, fake, f2, f1 = _rooms([f"flower1={F1_HOLD}"])  # a typo for f1
    fake.set_state(F1_HOLD, "on")
    assert c._blocked(f1, 1) == "external hold (f1_tank_fill)"
    assert c._blocked(f2, 1) == "external hold (f1_tank_fill)"


def test_a_room_on_the_same_pump_is_held_by_the_other_rooms_hold():
    c, fake, f2, f1 = _rooms([f"f1={F1_HOLD}"], f1_pump="switch.f2_pump")  # one pump feeds both rooms
    fake.set_state(F1_HOLD, "on")
    assert c._blocked(f1, 1) == "external hold (f1_tank_fill)"
    assert c._blocked(f2, 1) == "external hold (f1_tank_fill)"


def test_a_room_on_the_same_main_line_is_held_by_the_other_rooms_hold():
    c, fake, f2, f1 = _rooms([f"f1={F1_HOLD}"], f1_main="switch.f2_main")
    fake.set_state(F1_HOLD, "on")
    assert c._blocked(f2, 1) == "external hold (f1_tank_fill)"


def test_an_unreadable_hold_named_for_f1_holds_f1_only():
    c, fake, f2, f1 = _rooms([f"f1={F1_HOLD}"])
    fake.set_state(F1_HOLD, "unavailable")
    assert c._blocked(f1, 1) == f"external hold {F1_HOLD} unreadable (reads neither on nor off)"
    assert c._blocked(f2, 1) is None


def test_home_assistant_is_asked_for_the_entity_without_its_room():
    c, _fake, _f2, _f1 = _rooms([f"default={F2_HOLD}", f"f1={F1_HOLD}", F2_HOLD])
    assert c.hold_ids() == [F2_HOLD, F1_HOLD]


def test_the_gate_report_names_only_the_rooms_own_hold():
    import gate_report

    c, fake, f2, f1 = _rooms([f"f1={F1_HOLD}"])
    fake.set_state(F1_HOLD, "on")
    gates = {g["key"]: g for g in gate_report.report(c, f2, 1)}
    assert gates["external_holds"]["state"] == "pass"
    gates = {g["key"]: g for g in gate_report.report(c, f1, 1)}
    assert gates["external_holds"] == {"key": "external_holds", "label": "No external hold", "state": "hold",
                                       "detail": "external hold (f1_tank_fill)"}
