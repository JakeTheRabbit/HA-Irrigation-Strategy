"""Room model and pure domain/formatting helpers extracted from controller.py."""

from __future__ import annotations

from datetime import timedelta
from functools import lru_cache
import math
import os
import uuid
from zoneinfo import ZoneInfo

from crop_steering_engine import Reason
from crop_steering_engine.defaults import SUBSTRATE_PROFILES
import safety_ops
import tank_level


# A pump or valve left on past its longest allowed run (CS-312): this many capped shots in a row while the
# zone's moisture stayed flat (no dryback) or the room's Max Run Latch switch is on. With the switch
# ON the zone is latched until its Repairs card is fixed; OFF, or absent (an older integration), it is only reported.
MAX_RUN_IN_A_ROW = 3

# The default room's kill switch on an installation from before the setup wizard: a helper the operator
# made by hand, and this app's shipped `enable_flag` option (config.yaml). A room made by the wizard stops
# on its own engine switch, named by its setup. Named here once; room_gate() is the rule.
LEGACY_ENABLE_FLAG = "input_boolean.f2_control_enabled"

# CS-209: hours with the lights on, a zone in P1 or P2 and no shot in the room: the integration's idle_hours,
# kept inside 1 to 12, else 3.
IDLE_HOURS, IDLE_HOURS_RANGE = 3.0, (1.0, 12.0)

# A room's choice of how Water today reads, select.crop_steering_<prefix>water_today_view. The integration
# offers ["Zone total", PER_PLANT] (WATER_TODAY_VIEWS in its const.py); the vitals follow it.
PER_PLANT = "Per plant"

# What a room grows in, published as the descriptor's `substrate` from its substrate select. The
# integration offers the same ids (SUBSTRATES in its const.py). An integration from before the select
# publishes none, and a value this controller does not know reads as "generic": nothing changes.
SUBSTRATES = tuple(SUBSTRATE_PROFILES)

# The shots a plan hold never stops, by decide()'s Reason.kind.
PLAN_HOLD_EXEMPT = frozenset(
    {"p3_emergency", "watchdog", "min_daily", "blind_fallback", "blind_copy_rescue", "test_shot", "timer"}
)

# How a room is plumbed, as DECLARED in the integration's setup and published as the descriptor's
# `plumbing`: layout -> (has a pump switch, has a main-line valve). The integration carries the same
# table (custom_components/crop_steering/plumbing.py); tests/test_plumbing.py pins the two together.
PLUMBING_LAYOUTS = {
    "valves_only": (False, False),
    "pump_valves": (True, False),
    "mainline_valves": (False, True),
    "pump_mainline_valves": (True, True),
}

_SIGN = {"<": "<", "<=": "≤", ">": ">", ">=": "≥"}


@lru_cache(maxsize=32)
def _cached_zoneinfo(name: str):
    """Cache ZoneInfo lookups to avoid repeated tzdata filesystem reads."""
    return ZoneInfo(name)


def _epoch(stamp):
    """An ISO time (with or without a UTC offset; naive is local) as epoch seconds, or None."""
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _pct_or_none(value):
    """A saved percentage (0-100) -> float, anything else -> None."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and 0.0 <= v <= 100.0 else None


def room_option(value):
    """An option naming one entity for every room ("*"), or `room=entity` pairs, comma separated."""
    out = {}
    for part in str(value or "").split(","):
        name, sep, entity = part.strip().partition("=")
        if part.strip():
            out[name.strip() if sep else "*"] = (entity if sep else name).strip()
    return out


def room_hours(value):
    """An option of `room=hours` pairs, comma separated -> {room: hours}. A pair that is not a room and a number of
    hours above zero is left out, so that room keeps the time every room has."""
    out = {}
    for room, text in room_option(value).items():
        try:
            hours = float(text)
        except ValueError:
            continue
        if room != "*" and math.isfinite(hours) and hours > 0:
            out[room] = hours
    return out


def _profile(room):
    """The room's substrate profile (defaults.SUBSTRATE_PROFILES): generic unless the room chose another."""
    return SUBSTRATE_PROFILES.get(getattr(room, "substrate", "generic"), SUBSTRATE_PROFILES["generic"])


def _pore_ec_neutral(room):
    """The pore EC to target ratios a shot's size is left alone within (ec_adjust): over the highest 'under' row
    and up to the lowest 'over' row of the room's substrate profile. The dashboard's EC band around a target."""
    prof = _profile(room)
    return [max(r for r, _ in prof["ec_adjust_down"]), min(r for r, _ in prof["ec_adjust_up"])]


def _num(value):
    """A threshold or a reading for people: at most two decimals, none that are zero."""
    try:
        v = float(value)
        if not math.isfinite(v):
            return "?"
        return f"{v:.2f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return "?"


def next_text(conditions, at):
    """What would move a zone next, in one line: the engine's own conditions (waiting_for, as published on
    sensor.crop_steering_<prefix>zone_N_waiting_for_app) in the words of the dashboard's "Next:"
    (frontend/src/lib/waiting-for.ts waitingText). `at` is when they were worked out, a local time: a wait
    ends `in_min` after it. "" when there is nothing to say."""
    items = [c for c in conditions or [] if isinstance(c, dict)]

    def find(rule):
        return next((c for c in items if c.get("rule") == rule), None)

    def when(item):
        minutes = (item or {}).get("in_min")
        return (at + timedelta(minutes=minutes)).strftime("%H:%M") if minutes else None

    def test(item, unit, label):
        return f"{label} {_SIGN.get(item.get('op'), item.get('op'))} {_num(item.get('value'))}{unit}"

    def reading(item, unit):
        return "" if item.get("now") is None else f" (now {_num(item['now'])}{unit})"

    def more(count, word):
        return f"{count} more {word}{'' if count == 1 else 's'}"

    timeout = find("p0_timeout")
    if timeout:
        levels = [c for c in (find("p0_bypass"), find("p0_dryback")) if c and c.get("value") is not None]
        first = max(levels, key=lambda c: c["value"], default=None)
        by = when(timeout)
        text = f"P1 by {by}" if by else "P1 now"
        return text + (f", or sooner at {test(first, '%', 'VWC')}{reading(first, '%')}" if first else "")
    done = find("p1_done")
    if done:
        parts = []
        ramp = find("p1_ramp")
        if ramp:
            below = ramp.get("now") is not None and ramp["now"] < (ramp.get("value") or 0)
            due = when(ramp)
            parts.append(
                f"ramp shot {'at ' + due if due else 'due'} (VWC {_num(ramp['now'])}% under {_num(ramp.get('value'))}%)"
                if below
                else f"ramp shot when {test(ramp, '%', 'VWC')}{reading(ramp, '%')}"
            )
        shots = f" after {more(done['shots_left'], 'shot')}" if done.get("shots_left") else ""
        ec = ""
        if done.get("ec_max") is not None:
            ec = f" with pwEC ≤ {_num(done['ec_max'])}" + (
                "" if done.get("ec_now") is None else f" (now {_num(done['ec_now'])})"
            )
        most = (find("p1_max_shots") or {}).get("shots_left")
        parts.append(
            f"P2 at {test(done, '%', 'VWC')}{shots}{ec}" + (f", or after {more(most, 'ramp shot')}" if most else "")
        )
        return " · ".join(parts)
    topup, off, timed = find("p2_topup"), find("lights_off"), find("p2_timed")
    if topup or off or timed:
        dilute = find("p2_dilute")
        parts = [
            f"timed shot {'at ' + when(timed) if when(timed) else 'due'}" if timed else None,
            f"shot when {test(topup, '%', 'VWC')}{reading(topup, '%')}" if topup else None,
            f"dilution if {test(dilute, '', 'pwEC')}{reading(dilute, '')}" if dilute else None,
            f"P3 by {when(off) or 'lights-off'}" if off else None,
        ]
        return " · ".join(part for part in parts if part)
    rescue = find("p3_emergency")
    if rescue:
        on = find("lights_on")
        parts = [
            f"rescue shot if {test(rescue, '%', 'VWC')}{reading(rescue, '%')}",
            f"P0 at {when(on) or 'lights-on'}" if on else None,
        ]
        return " · ".join(part for part in parts if part)
    return ""


def with_plumbing(hw, descriptor):
    """Carry a declared layout into a room's hardware map. A room that never declared one keeps
    exactly the map it always had, so an install from before declared plumbing behaves (and
    fingerprints) as it did."""
    if (descriptor or {}).get("plumbing"):
        hw["plumbing"] = descriptor["plumbing"]
    return hw


def plumbing_hold(hw):
    """Why a room must not be watered given the plumbing it DECLARED, or None."""
    layout = (hw or {}).get("plumbing")
    if not layout:
        return None
    needs = PLUMBING_LAYOUTS.get(layout)
    if needs is None:
        return (
            f"setup declares a plumbing layout this controller does not know ({layout!r}) - not "
            "watering on a guess; update the controller app to match the integration"
        )
    for key, needed, label in (
        ("pump", needs[0], "pump"),
        ("mainline", needs[1], "main-line valve"),
    ):
        mapped = bool(hw.get(key))
        if needed and not mapped:
            return (
                f"setup says this room has a {label}, but no {label} switch is mapped - not watering "
                f"without it; map the {label} in the Crop Steering setup, or change the room's plumbing"
            )
        if mapped and not needed:
            return (
                f"setup says this room has no {label}, but a {label} switch is mapped ({hw[key]}) - "
                "not watering until they agree; clear it, or change the room's plumbing"
            )
    return None


def _instance_id(path, log_fn=None):
    """This install's own id (a uuid4) from `path`, the `instance_id` file beside state.json, made the
    first time. One that is missing, unreadable or not a uuid is replaced; one that cannot be written
    leaves an id for this run only, never a stop."""
    try:
        with open(path, encoding="utf-8") as fh:
            return str(uuid.UUID(fh.read().strip()))
    except (OSError, ValueError):
        pass
    made = str(uuid.uuid4())
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(made + "\n")
        os.replace(path + ".tmp", path)
    except OSError as e:
        if log_fn is not None:
            log_fn("instance_id could not be written, an id for this run only:", e)
    return made


class Room:
    """One fully-isolated grow room the engine steers. `prefix` is "" for the default
    (un-prefixed) room or "<slug>_" for an additional room, applied to every
    crop_steering_* entity id. Holds the room's config AND its mutable runtime state
    so rooms never clobber each other."""

    def __init__(
        self,
        slug,
        prefix,
        zones,
        hardware,
        enable_flag,
        feed_ec_sensor,
        feed_ph_sensor,
        opt_lon,
        opt_loff,
    ):
        self.slug = slug  # "default" or the room slug
        self.prefix = prefix  # "" or "<slug>_"
        self.zones = zones  # {z: {"vwc": entity, "ec": entity}}
        self.hw = hardware  # {"pump":.., "mainline":.., "valves":{z:..}}
        self.enable_flag = (
            enable_flag  # the per-room KILL SWITCH (must be ON to actuate)
        )
        self.feed_ec_sensor = (feed_ec_sensor or "").strip()
        self.feed_ph_sensor = (feed_ph_sensor or "").strip()
        self.substrate = "generic"  # from the descriptor; see Controller._substrate
        # lights: fall back to these option values until the integration entity is read
        self.opt_lon = opt_lon
        self.opt_loff = opt_loff
        self.lights_on_hour = opt_lon
        self.lights_off_hour = opt_loff
        self._lights_logged = False
        # per-room mutable runtime state
        self.state = {}  # {z: zone_state}
        self.hardware_fault = (
            None  # durable hold; explicit OFF + verified hardware recovery
        )
        # write-ahead record of the shot in flight: what it opened and when (see _execute_shot)
        self.shot_inflight = None
        self._vmax = {}  # z -> (vmax, confidence) advisory, from the zone's saved P1 wet-up series
        self._blind_zones = set()
        self._blind_since = {}  # z -> when its probe was first seen unreadable in this run of it
        self._test_seen = {}  # z -> its Test Shot button's state last seen (the time it was last pressed)
        self._was_lights_on = None
        self._feed_last_good_value = None
        self._feed_last_good_time = None
        self._feed_ph_last_good = None
        self._feed_ph_last_good_time = None
        # when this room was seen switched off (see _room_switched_on); durable, None when not known
        self._off_since = None
        # what the room last reported, repeated while a shot holds the loop (Controller._keep_alive)
        self._beat = None  # (hardware_fault, room_active, loop_error) of its last heartbeat
        self._beat_at = None  # and when, by time.monotonic()
        # What Home Assistant has of the shot in flight: None at a start (not known), "open", "idle", or "owed"
        # after a write that failed.
        self._inflight_said = None
        self._inflight_due = None  # the "open" a running shot has still to write (_say_open)
        self._statuses = {}  # z -> (label, reason) of its zones' last status
        self._safety_shown = {}  # z -> (label, since) of its zones' safety status (the hysteresis)
        self._status_at = {}  # z -> when, by time.monotonic()
        # the tank level the descriptor maps (tank_level.mapping), and its drawdown check (durable)
        self.tank = {}
        self.tank_drawdown = tank_level.fresh()
        self.tank_round = {}  # z -> litres of its last shot asked for, for the plan-ahead refill (_tank_plan)
        self.waste = ""  # the room's waste valve (descriptor `waste`), only when mapped: never opened
        self.tank_estimate = safety_ops.tank_fresh()  # the estimated level, with no level sensor (durable)
        self._deadhead_since = None  # when the pump was first seen drawing power with every valve shut


def room_gate(room):
    """The kill switch this room stops on: the one entity that must read ON for anything in it to be
    watered (an absent or unreadable one holds)."""
    return room.enable_flag


def shot_priority(reason):
    """A firing zone's priority at its pump (crop_steering_engine.guards.PRIORITY)."""
    kind = getattr(reason, "kind", None)
    if kind == "timer":
        return "timer"
    if kind in PLAN_HOLD_EXEMPT and kind != "test_shot":
        return "rescue"
    return "manual" if kind == "test_shot" else "steering"


def shot_actor(reason):
    """Who a shot is journaled as: a test shot the operator's, a timer program's slot the timer's, else the engine's."""
    kind = getattr(reason, "kind", None)
    return "manual" if kind == "test_shot" else "timer" if kind == "timer" else "engine"


def _timer_reason(program, seconds):
    """The decision's reason for a timer program's slot: it runs `seconds` (guards._max_shot), for its program."""
    reason = Reason(f"TIMER {program.get('name') or program.get('id')}: {seconds:g} s", "timer")
    reason.seconds, reason.program_id = seconds, str(program.get("id") or "") or None
    return reason


def _finite_number(state):
    """A state's finite number, or None."""
    try:
        number = float(state)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _feed_fixes(value):
    """engine_config's `feed_calibration` (or a state block's) as {"ph"|"ec": {"gain", "bias"}}, or None when it can't
    be read: not a dict, or an entry without a finite bias and a finite gain above 0."""
    if not isinstance(value, dict):
        return None
    fixes = {}
    for quantity, fix in value.items():
        if quantity not in ("ph", "ec"):
            continue
        if not isinstance(fix, dict):
            return None
        gain, bias = fix.get("gain"), fix.get("bias")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (gain, bias)):
            return None
        if gain <= 0:
            return None
        fixes[quantity] = {"gain": float(gain), "bias": float(bias)}
    return fixes


def _wall_clock(now):
    """`now` on the controller's own wall clock, aware: in its zone (TZ, as the Supervisor sets the container's) when
    zoneinfo knows it, so the timer slots after a DST change get that day's offset; else in now's fixed offset."""
    try:
        tz_name = os.environ["TZ"]
        zone = _cached_zoneinfo(tz_name)
    except Exception:
        return now.astimezone()
    return now.astimezone(zone) if now.tzinfo is not None else now.replace(tzinfo=zone)


def _phase_at(clock, minutes):
    """The phase the engine expects a zone in `minutes` after its pass, by its clock rules only (decide())."""
    if clock is None:
        return None
    t = minutes / 60.0

    def last(first):  # the latest of first, first + 24 h, ... at or before t
        return None if t < first else first + 24.0 * math.floor((t - first) / 24.0)

    on, off = last(clock["to_on_h"]), last(clock["to_off_h"])
    lit = clock["lights_on"] if on is None and off is None else (off is None or (on is not None and on > off))
    if not lit:
        return "P3"
    next_off = clock["to_off_h"] + 24.0 * max(0, math.ceil((t - clock["to_off_h"]) / 24.0))
    ending = clock["p2_end_h"] > 0 and next_off - t <= clock["p2_end_h"]
    if on is None:  # the lights-on span the zone is in now
        phase = clock["phase"]
        if phase == "P0" and minutes < clock["p0_left_min"]:
            return "P0"
        if phase == "P3" or ending:
            return "P3"
        return "P2" if phase == "P2" else ("P1" if phase == "P1" and minutes <= 0 else None)
    if (t - on) * 60.0 < clock["p0_wait_min"]:
        return "P0"
    return "P3" if ending else None


def _skipped_by(skip):
    """intent.refused's words for a skip (timer_skip): who asked for it, when the integration says."""
    by = skip.get("by")
    if isinstance(by, dict):
        by = by.get("user_id") or by.get("actor")
    return f"skipped by {by or 'timer_skip'}"
