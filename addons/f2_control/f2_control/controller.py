# -*- coding: utf-8 -*-
"""Crop Steering Controller: the standalone crop-steering controller (a Home Assistant add-on).

The synchronous I/O shell: ONE sync process, plain REST polling of HA, no asyncio, no
coroutine trap. Imports the pure crop-steering-engine for decisions; this file is
the thin IO shell (read sensors -> decide -> drive valves with readback) plus
durable state, status republish, a 30-min vitals notification, and a hard kill-switch.

Multi-room (Stage 2): the engine drives EVERY configured room. The default room is
un-prefixed (entity ids exactly as a single-room install) and is built from the add-on
options. Additional rooms are discovered from the integration's published
`sensor.crop_steering_<prefix>engine_config` descriptors; each is a fully self-contained
control loop — own zones, hardware (pump/mainline/valves), kill switch, feed gate,
photoperiod and durable state, namespaced `crop_steering_<slug>_*`. New rooms are
fail-safe OFF until their per-room kill switch is turned on. The rooms share only this
one process (one shot fires at a time) and the notify service.

Talks to HA through the Supervisor proxy (http://supervisor/core/api) with the
auto-injected SUPERVISOR_TOKEN as the app, or as a standalone container to HA_URL with HA_TOKEN(_FILE)
(runtime_env). Safe-offs the hardware on exit.
"""
import dataclasses
import logging
import math
import os
import re
import signal
import sys
import threading
import time
import uuid as uuid
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from types import SimpleNamespace

import requests
import auto_setpoints
import controller_actuators
import controller_autoset
import controller_monitors
import controller_scheduling
import controller_state

import dosing_runner
import brain_bridge
import gate_report
import guards
import ha_pass_cache
from ha_pass_cache import HAState as HAState
import journal_out
import log_words
import phase_options
import plan_adherence as plan_adherence
import plan_follow
import room_model
from room_model import (  # noqa: F401 - re-exported for backward compatibility
    IDLE_HOURS,
    IDLE_HOURS_RANGE,
    LEGACY_ENABLE_FLAG,
    MAX_RUN_IN_A_ROW,
    PER_PLANT,
    PLAN_HOLD_EXEMPT,
    PLUMBING_LAYOUTS,
    SUBSTRATES,
    Room,
    _SIGN,
    _epoch,
    _feed_fixes,
    _finite_number,
    _pct_or_none,
    _phase_at,
    _pore_ec_neutral,
    _profile,
    _skipped_by,
    _timer_reason,
    _wall_clock,
    next_text,
    plumbing_hold,
    room_gate,
    room_hours,
    room_option,
    shot_actor,
    shot_priority,
    with_plumbing,
)
import runoff_balance
import alive
import runtime_env
import safety_ops
import sensing
import shot_audit
from brain import client as jev_client
import setpoint_supervisor as setpoint_supervisor
import tank_level
import zone_history
from strategy_runtime import merge_bridge, parse_snapshot, parameter_override, strategy_block  # noqa: F401

from crop_steering_engine import (
    EC_SETTLE_MIN,
    Reason,
    decide,
    waiting_for,
    ZoneParams,
    ZoneSnapshot,
    validate_params,
    pick_sibling,
    feed_grace_ok,
    cross_zone_outliers,
    detect_vmax,
    zone_safety_status,
    system_safety_status,
    zone_status_label,
    settled_reading,
)
from crop_steering_engine.ids import derived_id, new_id  # noqa: F401
from crop_steering_engine.core import (
    SETTLED_VWC_MIN,
    ec_flush_goal as ec_flush_goal,
    floor_share,
    p1_stall,
    p1_stall_rewater,
)
# What _zone_num falls back to when neither the zone's nor the room's setting can be read: the
# controller column of the one defaults table, pinned to the values installed controllers use.
from crop_steering_engine.defaults import CONTROLLER_FALLBACKS as FALLBACK
# Every number read from a device goes through the one device-unit table (_device).
from crop_steering_engine.defaults import UNITS, to_canonical
# How long a shot runs, the one rule the integration's shot-duration sensors show too.
from crop_steering_engine.shot_length import DEFAULT_MAX_SHOT_S, MIN_SHOT_S, valid_cap
# What depends on what a room grows in (its substrate select): "generic" is what every room ran on before.
from crop_steering_engine.defaults import SUBSTRATE_PROFILES as SUBSTRATE_PROFILES
_num = room_model._num

# The product's name, in every text a user reads: the log, the `engine` attribute's value and the
# kill-switch hold. Machine ids (the app slug, sensor.f2_control_vitals, /data files) keep theirs.
PRODUCT = "Crop Steering Controller"

# ---------------------------------------------------------------- HA REST (Supervisor proxy, or HA_URL)
BASE = runtime_env.resolve_base(os.environ)
SHOWN_BASE = runtime_env._shown(BASE)  # for the log: no user name or password in it
TOKEN = runtime_env.resolve_token(os.environ)[0]
HDR = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
_S = requests.Session()


def _session():
    """The controller's requests.Session. Every request is made on the main loop (dosing runs there
    too, in steps), so one is enough; a test stands a fake one in here."""
    return _S


def log(*a):
    print(f"[{PRODUCT}]", *a, flush=True)


class _AuthGate:
    """What a 401 or 403 from Home Assistant does to the requests below (runtime_env.preflight checks the
    token before the controller is built; this is for one refused later).

    The app: nothing, apart from one log line every 10 min at most; its requests go through the
    Supervisor's proxy, which never bans it. A standalone container: Home Assistant counts every refused
    request as a failed login and may ban the machine, so the gate closes and requests are not sent:
      * "all" (a 401 or 403 on a read or a service call, or a 403 on a state write): nothing is sent but
        this process's own close of what it has on (own(): the shot in flight's valve, main line and
        pump, and the running dose's or batch's hardware): each its one turn_off, and reads of those
        back until the first is refused. The shot ends at _wait_shot's next check, a dose or batch the
        way it ends when the app stops, and the main loop parks (Controller._park_refused). The refusal
        may come from a proxy in front of Home Assistant that recovers, so any accepted answer opens
        the gate again.
      * "writes" (a 401 on a state write only: the token's user is no longer an administrator): state
        writes are not sent; reads and service calls are, so the shot in flight closes as usual.
    A request the gate holds back returns its function's usual failure, with no request sent."""

    LOG_EVERY_S = 600.0

    def __init__(self):
        self.container = runtime_env.runtime(os.environ) == "container"
        self.state = None  # None (open), "all" or "writes"
        self.own = lambda: ()  # set by the Controller: what this process has switched on now
        self._lock = threading.RLock()
        self._sent = set()  # what has had its one turn_off while closed
        self._read_refused = False
        self._probe = None  # the one read the park sends (Controller._park_refused)
        self._logged = None  # the app: when the last refusal was logged

    def allows(self, kind, entity=None):
        """Whether a request may be sent: kind "read" (of one entity), "off" (a turn_off), "write" (a
        state), or "other"."""
        with self._lock:
            if self.state is None:
                return True
            if self.state == "writes":
                return kind != "write"
            if kind == "read" and entity is not None and entity == self._probe:
                return True
            if kind == "off" and entity in set(self.own()) - self._sent:
                self._sent.add(entity)
                return True
            return kind == "read" and entity in self._sent and not self._read_refused

    def saw(self, kind, status, request):
        """Note Home Assistant's answer to a request that was sent."""
        refused = status in (401, 403)
        with self._lock:
            if not self.container:
                now = time.monotonic()
                if refused and (self._logged is None or now - self._logged >= self.LOG_EVERY_S):
                    self._logged = now
                    log(f"Home Assistant rejected a request: {request} -> HTTP {status}")
                return
            if not refused:
                if self.state == "all" and status is not None and status < 500:
                    self.state = None
                    log("Home Assistant refused a request, then accepted one: probably a proxy in front of it")
                return
            if kind == "write" and status == 401 and self.state is None:
                self.state = "writes"
                log(f"Home Assistant refused a state write: {request} -> HTTP 401. The token's user must be "
                    "an administrator: the shot in flight is closed, then the controller waits.")
            elif self.state != "all":
                self.state, self._sent, self._read_refused = "all", set(), False
                log(f"Home Assistant refused a request: {request} -> HTTP {status}. Only the close of what "
                    "this controller has on is sent; then it waits, asking again while anything is recorded.")
            elif kind == "read":
                self._read_refused = True

    def probe(self, entity):
        """One read of `entity` while closed: the park's question whether Home Assistant accepts again."""
        self._probe = entity
        try:
            return ha_get(entity)
        finally:
            self._probe = None


_GATE = _AuthGate()


def ha_get(entity, timeout=8):
    """Return (state_str, attributes, last_updated_iso) or (None, {}, None); see HAState."""
    if not _GATE.allows("read", entity):
        return HAState()
    cache = ha_pass_cache.get_active()
    if cache is not None and _GATE._probe != entity:
        hit, status, state = cache.get(entity)
        if hit:
            return state if status == 200 else HAState()
    try:
        r = _session().get(f"{BASE}/states/{entity}", headers=HDR, timeout=timeout)
        _GATE.saw("read", r.status_code, f"GET {SHOWN_BASE}/states/{entity}")
        if r.status_code != 200:
            return HAState()
        d = r.json()
        found = HAState(d.get("state"), d.get("attributes", {}), d.get("last_updated"), d.get("last_changed"),
                        d.get("last_reported"))
        if cache is not None and _GATE._probe != entity:
            cache.put(entity, found)
        return found
    except Exception:
        return HAState()


def ha_get_status(entity, timeout=8):
    """(HTTP status, HAState) of one entity: the status ha_get drops, 404 for a state Home Assistant
    does not have, None when nothing answered. Its HAState carries `served_at`."""
    if not _GATE.allows("read", entity):
        return None, HAState()
    cache = ha_pass_cache.get_active()
    if cache is not None and _GATE._probe != entity:
        hit, status, state = cache.get(entity)
        if hit:
            return status, state
    try:
        r = _session().get(f"{BASE}/states/{entity}", headers=HDR, timeout=timeout)
        _GATE.saw("read", r.status_code, f"GET {SHOWN_BASE}/states/{entity}")
        if r.status_code != 200:
            return r.status_code, HAState()
        d = r.json()
        found = HAState(d.get("state"), d.get("attributes", {}), d.get("last_updated"), d.get("last_changed"),
                       d.get("last_reported"))
        try:
            found.served_at = parsedate_to_datetime(r.headers.get("Date"))
        except (TypeError, ValueError):
            pass
        if cache is not None and _GATE._probe != entity:
            cache.put(entity, found)
        return 200, found
    except Exception:
        return None, HAState()


def _aware(stamp):
    """An ISO timestamp -> timezone-aware datetime, or None (missing, malformed or naive)."""
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def _ha_get_all_with_meta(timeout=12):
    """Fetch /api/states once -> (list_of_state_dicts | None, served_at | None)."""
    if not _GATE.allows("other"):
        return None, None
    try:
        r = _session().get(f"{BASE}/states", headers=HDR, timeout=timeout)
        _GATE.saw("other", r.status_code, f"GET {SHOWN_BASE}/states")
        if r.status_code != 200:
            return None, None
        served_at = None
        try:
            served_at = parsedate_to_datetime(r.headers.get("Date"))
        except (TypeError, ValueError):
            pass
        data = r.json()
        return (data if isinstance(data, list) else []), served_at
    except Exception:
        return None, None


def ha_get_all():
    """Return the full /api/states list (or [] on failure). Reuses the active pass snapshot when present."""
    cache = ha_pass_cache.get_active()
    if cache is not None and cache.complete:
        return list(cache.raw_states)
    rows, _served = _ha_get_all_with_meta()
    return rows if rows is not None else []


_REAL_HA_GET = ha_get
_REAL_HA_GET_STATUS = ha_get_status
_REAL_HA_GET_ALL = ha_get_all


def ha_history(entity, since, timeout=12):
    """Every state `entity` has had from `since` (an aware datetime) to now, oldest first, as
    [(state, last_changed_iso), ...]; the first is the state it was already in at `since`.
    None when Home Assistant can't say: unreachable, an error, or nothing recorded for it."""
    if not _GATE.allows("other"):
        return None
    try:
        r = _session().get(
            f"{BASE}/history/period/{since.isoformat()}",
            headers=HDR,
            params={
                "filter_entity_id": entity,
                "end_time": datetime.now(timezone.utc).isoformat(),
                "minimal_response": "",
                "no_attributes": "",
            },
            timeout=timeout,
        )
        _GATE.saw("other", r.status_code, f"GET {SHOWN_BASE}/history/period")
        if r.status_code != 200:
            return None
        rows = (r.json() or [[]])[0]
        return [(row.get("state"), row.get("last_changed")) for row in rows] or None
    except Exception:
        return None


def ha_logbook(entity, since, timeout=8):
    """Home Assistant's logbook entries for `entity` from `since` (an aware datetime) to now, oldest
    first, each with who made it (context_user_id, or the automation or script by name). [] when
    Home Assistant can't say."""
    if not _GATE.allows("other"):
        return []
    try:
        r = _session().get(
            f"{BASE}/logbook/{since.isoformat()}",
            headers=HDR,
            params={"entity": entity, "end_time": datetime.now(timezone.utc).isoformat()},
            timeout=timeout,
        )
        _GATE.saw("other", r.status_code, f"GET {SHOWN_BASE}/logbook")
        entries = r.json() if r.status_code == 200 else []
        return entries if isinstance(entries, list) else []
    except Exception:
        return []


def ha_call(domain, service, *, timeout=12, **data):
    kind = "off" if service in ("turn_off", "close_valve") else "other"
    if not _GATE.allows(kind, data.get("entity_id")):
        return False
    ha_pass_cache.invalidate(data.get("entity_id"))
    try:
        r = _session().post(
            f"{BASE}/services/{domain}/{service}", headers=HDR, json=data, timeout=timeout
        )
        _GATE.saw(kind, r.status_code, f"POST {SHOWN_BASE}/services/{domain}/{service}")
        if r.status_code >= 300:
            log("call_service FAILED", domain, service, "HTTP", r.status_code)
            return False
        return True
    except Exception as e:
        log("call_service failed", domain, service, e)
        return False


_REAL_HA_CALL = ha_call


def ha_service_response(domain, service, data, timeout=12):
    """Call a service asking for its answer (?return_response, for a service that answers when asked:
    crop_steering.stock_draw) -> (HTTP status, the service's answer), or (None, None) when Home
    Assistant can't be reached. The status tells a refusal (4xx: sending it again changes nothing)
    from a failure worth trying again."""
    if not _GATE.allows("other"):
        return None, None
    try:
        r = _session().post(
            f"{BASE}/services/{domain}/{service}", headers=HDR, json=data,
            params={"return_response": ""}, timeout=timeout,
        )
    except Exception as e:
        log("call_service failed", domain, service, e)
        return None, None
    _GATE.saw("other", r.status_code, f"POST {SHOWN_BASE}/services/{domain}/{service}")
    if r.status_code >= 300:
        log("call_service FAILED", domain, service, "HTTP", r.status_code)
    try:
        body = r.json()
    except ValueError:
        body = None
    return r.status_code, body.get("service_response") if isinstance(body, dict) else None


def ha_fire(event, data, timeout=4):
    """Fire a Home Assistant event, best effort -> True when Home Assistant took it."""
    if not _GATE.allows("other"):
        return False
    try:
        r = _session().post(f"{BASE}/events/{event}", headers=HDR, json=data, timeout=timeout)
        _GATE.saw("other", r.status_code, f"POST {SHOWN_BASE}/events/{event}")
        return r.status_code < 300
    except Exception:
        return False


def ha_set(entity, state, attributes=None, timeout=8):
    """Write a state -> Home Assistant's HTTP status, or None when it was not sent or not answered. A write
    sent that failed is counted (the heartbeat's `write_failures`) and logged once an hour per entity."""
    if not _GATE.allows("write"):
        return None
    ha_pass_cache.invalidate(entity)
    try:
        r = _session().post(
            f"{BASE}/states/{entity}",
            headers=HDR,
            json={"state": state, "attributes": attributes or {}},
            timeout=timeout,
        )
    except Exception as e:
        _set_failed(entity, e)
        return None
    _GATE.saw("write", r.status_code, f"POST {SHOWN_BASE}/states/{entity}")
    if r.status_code >= 300:
        _set_failed(entity, f"HTTP {r.status_code}")
    return r.status_code


_REAL_HA_SET = ha_set


# State writes that failed since the start, and when each entity's last failure was logged (time.monotonic()).
_SET_FAILED = {"count": 0, "logged": {}}
SET_FAILED_LOG_S = 3600.0


def _set_failed(entity, why):
    _SET_FAILED["count"] += 1
    now, last = time.monotonic(), _SET_FAILED["logged"].get(entity)
    if last is None or now - last >= SET_FAILED_LOG_S:
        _SET_FAILED["logged"][entity] = now
        log(f"state write failed: {entity} ({why}); {_SET_FAILED['count']} failed since the controller started")


# ---------------------------------------------------------------- config (defaults; override via options.json or F2_OPT_*)
def load_options():
    """The add-on options: /data/options.json as the Supervisor wrote it, or a container's own (checked)
    with F2_OPT_<OPTION> over it (runtime_env.load_options)."""
    return runtime_env.load_options(os.environ, log)


def read_controller_version(module_dir=None):
    """This app's own version, from the config.yaml it was BUILT from: the very file Supervisor
    reads, so there is no second number to keep in step. The Dockerfile copies it next to this
    module as addon.yaml; in a source checkout it is one directory up. "unknown" rather than a
    guess when neither is readable."""
    here = module_dir or os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "addon.yaml"), os.path.join(here, os.pardir, "config.yaml")):
        try:
            with open(path, encoding="utf-8") as fh:
                found = re.search(r"""^version:\s*["']?([^"'\s#]+)""", fh.read(), re.M)
        except OSError:
            continue
        if found:
            return found.group(1)
    return "unknown"


CONTROLLER_VERSION = read_controller_version()

# config.yaml's shipped lights option. It matches the facility this was first written for, so a
# legacy room may rely on it; on a wizard-made room it is a value nobody chose.
SHIPPED_LIGHTS = (10.0, 22.0)


def usable_lights(on, off):
    """(on, off) as floats when they are two different hours from 0 to under 24, else None: the same
    hour gives no lights-off and reads as lights never on (CTL-030)."""
    try:
        on, off = float(on), float(off)
    except (TypeError, ValueError):
        return None
    return (on, off) if 0 <= on < 24 and 0 <= off < 24 and on != off else None


# A zone with no usable moisture reading, by why: title and the advice that fits. The codes and
# their full entries live in docs/error-codes.json with every other code.
_PROBE_ALERTS = {
    "CS-101": (
        "moisture reading has not changed",
        "A cube with no plant gives a flat reading, because nothing drinks the water. If the cube "
        "has a plant, make sure that the probe is fully in the cube. A probe out of its cube also "
        "gives a flat reading. The zone goes back to usual shots when the reading changes. This "
        "alert stays until you dismiss it. In an empty room, set Room Active to off to stop these "
        "alerts.",
    ),
    "CS-102": (
        "moisture probe does not report",
        "Make sure that the probe has power and is online. Make sure that the correct moisture "
        "entity is mapped to the zone in Rooms & setup.",
    ),
    "CS-103": (
        "moisture reading out of range",
        "Check the calibration of the probe. Make sure that the entity mapped to this zone gives "
        "the moisture in %.",
    ),
    "CS-503": (
        "moisture probe set aside because of its unit",
        "Map the moisture reading of the probe in % (or m³/m³) to this zone. Alternatively, correct "
        "the unit of the entity in its own integration. The probe counts again when the controller "
        "can use its reading.",
    ),
}

# What follows a shot cancelled because a switch did not switch on (CS-302, CS-303, CS-304): _execute_shot's
# error cleanup switches off everything the shot may have opened and latches a hardware hold unless
# it all reads back OFF, which it can't while Home Assistant is unreachable.
_CANCELLED_SHOT_CLEANUP = (
    "The controller sets the pump, the main-line valve and the zone valve to off, and checks that "
    "they read off. If it cannot confirm this (Home Assistant cannot be reached, or a switch is "
    "offline), it latches a hardware hold (CS-301). Then no shot starts on this hardware until the "
    "hold clears. If the check passes, the controller tries the next shot as usual: after 3 such "
    "shots of a zone in a row, at most once every 30 min (rescue shots too, a Test Shot not)."
)

# Switch read-back after a close: see Controller._confirm_switches.
CONFIRM_FIRST_READ_S, CONFIRM_POLL_S, CONFIRM_TIMEOUT_S = 1.0, 0.5, 6.0
CONFIRM_RETRY_S = 10.0  # a second read-back, after OFF is sent again to what still reads on
# The whole read-back, ON or OFF (CLOSE_FAILURES words it). A pump, main line or zone valve that took its
# turn_on and does not read ON within it never started (CS-302 to CS-304; a zone valve within its shot, when
# shorter). After this many such shots in a row a zone is tried at most once every SWITCH_ON_BACKOFF_MIN,
# until its switches read on again.
SWITCH_ON_S = CONFIRM_TIMEOUT_S + CONFIRM_RETRY_S
SWITCH_ON_BACKOFF_AFTER, SWITCH_ON_BACKOFF_MIN = 3, 30


def _switch_on_retry_at(st):
    """When a zone backed off for switches that did not switch on may be tried again, or None: not backed off."""
    record = st.get("on_failures")
    if not record or record["count"] < SWITCH_ON_BACKOFF_AFTER:
        return None
    return datetime.fromisoformat(record["last"]) + timedelta(minutes=SWITCH_ON_BACKOFF_MIN)

# The safe-off on SIGTERM (Controller._safe_exit) runs inside runtime_env.stop_budget(). Dosing keeps
# STOP_DOSING_S of it (a fifth at most) for its own offs while a dose or batch has anything recorded.
# Each room with a shot recorded gets an equal share of the rest (see _Stop).
STOP_DOSING_S = 5.0


class _ShotStopped(Exception):
    """The operator stopped a shot while it was still opening (Controller._operator_stop's answer, `by`)."""

    def __init__(self, by):
        super().__init__(by)
        self.by = by


class _Stop:
    """A part of the stop's budget: it ends at `until` on the monotonic clock. A read inside it waits only
    as long as leaves time for the `keep` switch-offs it may prove, each as long as the slowest Home
    Assistant call of this stop so far (`slowest`, shared by every part of one stop), and the second's
    pause after a valve's off; a read that could not come back in what that leaves is not made. So a
    slow Home Assistant costs reads, never the offs they prove, and a call is never cut shorter than
    Home Assistant is answering."""

    def __init__(self, until, slowest=None, keep=0):
        self.until, self.keep = until, keep
        self.slowest = [0.0] if slowest is None else slowest

    def keeping(self, keep):
        """This part, keeping time for `keep` offs after each read."""
        return _Stop(self.until, self.slowest, keep)

    def timeout(self, default, keep=None):
        """A read's timeout, or None when it would not come back in time (it is not made)."""
        keep = self.keep if keep is None else keep
        left, took = self.until - time.monotonic(), self.slowest[0]
        # Nothing timed yet: this read and the offs after it share what is left equally.
        free = (left - keep * took - (1.0 if keep > 1 else 0.0)) if took else left / (keep + 1)
        timeout = min(default, free)
        return timeout if timeout > 0 and timeout >= took else None

    def off_timeout(self, default, keep):
        """An off's timeout: as a read's, keeping time for the `keep` offs after it, else all that is left
        (the valve's off comes before the main line's, and that before the pump's); None when none is."""
        timeout = self.timeout(default, keep)
        if timeout is None:
            left = self.until - time.monotonic()
            timeout = min(default, left) if left > 0 else None
        return timeout

    def timed(self, call, *args, **kwargs):
        began = time.monotonic()
        try:
            return call(*args, **kwargs)
        finally:
            self.slowest[0] = max(self.slowest[0], time.monotonic() - began)


def _read(entity, deadline=None):
    """hw_get, inside the stop's `deadline` (a _Stop) when there is one: a read that no longer fits is
    not made and reads as unknown."""
    if deadline is None:
        return hw_get(entity)
    timeout = deadline.timeout(8)
    return HAState() if timeout is None else deadline.timed(hw_get, entity, timeout=timeout)


def _switch_off(entity, deadline=None, keep=0):
    """A switch's (or valve's) off, inside the stop's `deadline` when there is one, keeping time for `keep`
    offs after it -> whether Home Assistant took it. One that no longer fits is not sent."""
    if deadline is None:
        return hw_call(entity, False)
    timeout = deadline.off_timeout(12, keep)
    return timeout is not None and deadline.timed(hw_call, entity, False, timeout=timeout)


def _history(entity, since, deadline=None):
    if deadline is None:
        return hw_history(entity, since)
    timeout = deadline.timeout(12)
    return None if timeout is None else deadline.timed(hw_history, entity, since, timeout=timeout)


_REAL_SLEEP = time.sleep


def _pause(seconds, deadline=None):
    time.sleep(seconds if deadline is None else max(0.0, min(seconds, deadline.until - time.monotonic())))


# How a switch failed to read OFF after a close (Controller._close_failures), in the words the
# hardware fault (CS-301) names it with: in its notification, its log line and the zone's status.
CLOSE_FAILURES = {
    "refused": "was not switched off: Home Assistant returned an error",
    "on": f"still read ON {SWITCH_ON_S:g} s after it was switched off",
    "unavailable": "read unavailable: Home Assistant could not reach it",
    "unknown": "read unknown instead of OFF",
    "unreadable": "could not be read from Home Assistant",
    "late": f"reported OFF only after the {SWITCH_ON_S:g} s check",
}

# The minimum daily water stops once moisture is this many VWC points above field capacity.
MIN_FLOOR_FC_MARGIN = 5.0

# A probe unreadable for less than this many minutes is a blip (Home Assistant restarting, a sensor
# reconnecting): its zone gets no timer shot and no probe alert until it has been out this long.
BLIND_GRACE_MIN = 15
# The duplicate-controller guard (Controller.duplicate_hold): a room holds for this many seconds of this
# process's monotonic clock after the last pass that saw another controller write its heartbeat, and at
# start a heartbeat Home Assistant stamped less than this long ago counts as fresh.
DUPLICATE_HOLD_S = 180
# System Enabled and Auto Irrigation Enabled each stopped every shot, as the room's engine switch
# does, but less well: a shot already running carried on. The engine switch is the one switch now.
# While either still exists and reads off, the controller switches the engine switch off in its
# place, so a room someone stopped with one of them stays stopped (_carry_retired_switches).
RETIRED_SWITCHES = (
    ("system_enabled", "System Enabled"),
    ("auto_irrigation_enabled", "Auto Irrigation Enabled"),
)

# How each kind of on/off device a zone valve, main line or pump can be is opened, closed and read back:
# domain -> (open service, close service, open state, closed state). Every open, close and read-back of
# that hardware goes through it (hw_call, hw_get). A mapped entity of any other domain is never sent a
# command: its zone is held with CS-313 (_undrivable).
ACTUATORS = {
    "switch": ("turn_on", "turn_off", "on", "off"),
    "input_boolean": ("turn_on", "turn_off", "on", "off"),
    "valve": ("open_valve", "close_valve", "open", "closed"),
}


def hw_call(entity, on, **timeout):
    """Open (on=True) or close one zone valve, main line or pump -> whether Home Assistant took it.
    One whose domain is not in ACTUATORS is not sent anything, and that is a failure."""
    domain = entity.split(".", 1)[0]
    row = ACTUATORS.get(domain)
    return bool(row) and ha_call(domain, row[0] if on else row[1], entity_id=entity, **timeout)


def hw_state(entity, state):
    """A state of `entity` in on/off words: its domain's open state reads "on" and its closed state "off".
    Anything else (unavailable, opening, a domain not in ACTUATORS) is returned as it is."""
    row = ACTUATORS.get(entity.split(".", 1)[0])
    return {row[2]: "on", row[3]: "off"}.get(state, state) if row else state


def hw_get(entity, timeout=8):
    """ha_get for a zone valve, main line or pump, its state in on/off words (hw_state)."""
    read = ha_get(entity, timeout=timeout)
    return HAState(hw_state(entity, read[0]), read[1], read[2], getattr(read, "last_changed", None))


def hw_history(entity, since, **timeout):
    """ha_history for a zone valve, main line or pump, each state in on/off words (hw_state)."""
    rows = ha_history(entity, since, **timeout)
    return rows and [(hw_state(entity, state), stamp) for state, stamp in rows]


# What Controller._on reads as ON. A hold (hold_entities) in one of these states stops a shot starting
# (_blocked) and ends one in flight (_wait_shot): the same test, so the two can never disagree.
ON_STATES = ("on", "true", "open", "1", "home")


def hold_missing(entity):
    """Why a hold that Home Assistant answers it does not have (404) holds the shots: what to do about it."""
    return (f"Hold entity {entity} does not exist in Home Assistant. Remove it from the app's hold entities, "
            "or create it.")

# The most the room's Pump Prime Time and Main Line Lead Time may make a shot wait, in seconds: the
# top of each setting.
PUMP_PRIME_MAX_S, MAIN_LINE_LEAD_MAX_S = 20.0, 10.0


def _lead_time(value, default, top):
    """A Pump Prime Time or Main Line Lead Time read, as the seconds to wait: from 0 to `top`, and
    `default` for a value that is not a number."""
    return max(0.0, min(top, value)) if math.isfinite(value) else float(default)


# A room's no-touch window, as its Pause AI Changes select names it: how long it runs from the choice
# (None: until the next lights-on). Off, or any other word, is no window.
NO_TOUCH_HOURS = {"1 h": 1.0, "24 h": 24.0, "Until lights-on": None}


# A switch a shot opened changed state inside this window of the shot's recorded start, in seconds:
# the pump prime and the main-line lead (at most 20 s and 10 s) and, at worst, a slow Home Assistant
# acknowledging each command. A switch that changed outside it was already on, or has been touched by
# a person since, unless its recorded history shows only Home Assistant losing it and finding it
# again (_on_since_shot).
INFLIGHT_OPEN_WINDOW_S = (-5.0, 60.0)
# The shot that is open, told to Home Assistant (Controller._say_inflight) so that the integration can close it
# if the controller goes silent (shot_backstop.py there). All times are lengths in seconds, never clock times:
# the integration counts them itself from when it first sees the state, so a controller on another machine
# with another clock cannot make it close a shot early.
# After the shot's own time: the close with its retries and read-backs.
INFLIGHT_CLOSE_S = 150.0
INFLIGHT_SAY_TRIES = 3  # rounds of a shot's wait that try the "open" write; then that shot has no second guard
# At a start, an "open" this long past its own max_s is written over whatever its devices read: the
# integration has had its time with it.
INFLIGHT_STALE_S = 600.0


def _on_since_shot(history, started, window=INFLIGHT_OPEN_WINDOW_S):
    """Has a switch been ON since the shot opened it? -> True / False, or None when its history can't tell.

    `history` is ha_history's [(state, last_changed), ...] from the start of the opening window. The shot
    opened the switch if it turned ON inside `window` of `started`. It stays the shot's
    while nothing but "unavailable" or "unknown" comes after: a Home Assistant restart or the switch
    reconnecting moves last_changed to that moment without anyone touching the switch. ON before the
    shot, first ON after the window, or an OFF after the shot opened it is a person's."""
    if not history or started is None:
        return None
    lo, hi = window
    opened = False
    for state, stamp in history:
        when = _aware(stamp)
        if when is None:
            return None
        offset = (when - started).total_seconds()
        if state == "on":
            if offset < lo:
                return False  # already on before the shot
            if offset <= hi:
                opened = True
            elif not opened:
                return False  # first switched on after the shot
        elif state == "off":
            if opened:
                return False  # switched off since the shot opened it
        elif state not in ("unavailable", "unknown"):
            return None
    return True if opened else None

# A zone's Watering by (the integration's select zone_N_irrigation_mode): steering (the engine, as always), timer (its
# timer program's slots) or off. Anything else reads as unreadable (R2: the integration shows `unknown`).
IRRIGATION_MODES = ("steering", "timer", "off")
# The engine shots a timer zone still gets (R3, spec 6.1): the P3 emergency and the watchdog, the minimum-daily floor
# and a blind zone's copy of a sibling's rescue. Not the blind fallback: a steering estimate. A skip never drops one.
TIMER_KEEPS = safety_ops.RESCUE_KINDS | {"min_daily", "blind_copy_rescue"}
TIMERS_SENSOR = "sensor.crop_steering_{}timers_config"  # the integration's timer programs and skips (timers_api.py)
PROJECTION_SENSOR = "sensor.crop_steering_{}projection_app"  # what the room is planned to do (the timeline reads it)
PROJECTION_H = 24
TIMER_OWED_MIN = 15  # a timer slot a rescue went before is still given this long after its time, inside its window
# The integration's feed pH / EC corrected by the probe's applied calibration (calibration.py, Task 17): read only while
# engine_config's feed_calibration applies one (Controller._feed_read, ruling R4).
FEED_CORRECTED = "sensor.crop_steering_{}feed_{}_corrected"
# The source-water gate's holds while a feed probe may sit in its calibration buffer (Controller._feed_calibration_hold,
# read from dosing_config's `calibrating` by the gate itself): an open session, in the dosing runner's words
# (guards.CALIBRATING_PROBE), and a dosing_config that can't be read while a calibration is applied.
FEED_CALIBRATING = "feed probe calibration in progress"
FEED_CALIBRATION_UNREAD = "source-water {name} calibration state unreadable ({entity}) — holding (fail-closed)"
DOSING_CONFIG = "sensor.crop_steering_{}dosing_config"
CALIBRATING_CACHE_S = 30.0  # inside a pass, the gate's read of `calibrating` is reused this long for every zone
TEST_SHOT_S = 10  # how long a zone's Test Shot waters it
# The site's supply (the integration's site store, G1): the pumps, their output and the zones' demand. With one saved,
# the zones that fire in a pass take turns at their pump, rescues first (_pump_line); none saved, as before.
SUPPLY_SENSOR = "sensor.crop_steering_supply_config"
QUEUE_ALERT_S = 1200  # CS-214 once a zone has waited >20 min for its pump (normal 3-zone single-pump pass is ~13–15 min)
LINE_SET_TIMEOUT_S = 2  # the queue and pump load are written between shots: a slow Home Assistant waits this long
# G4, flow reconciliation (_flow_meter): a zone's flow meter in the supply, read before its pump opens and after its
# close reads back; one that does not answer in this long reconciles nothing, and the shot runs as before.
METER_READ_TIMEOUT_S = 2
FLOW_LATE_S = 300  # a meter that has not reported this long after a shot's close: the shot is not reconciled (M1)
METER_IDLE_L = 0.5  # CS-319: a meter that rises more than this between shots, with no shot in flight
GROW_DAY_PROBE_S = 600  # how often the probes behind each zone are read for its grow-day summary (day_summary)
# A Test Shot press older than this when the controller sees it is not acted on: the person testing is
# watching the drippers, and a shot long after they asked for it tests nothing for them.
TEST_REQUEST_S = 600.0

# A setting (a room's number) unreadable for fewer than this many passes is still loading: while Home Assistant
# starts or the integration reloads, its numbers are missing for a moment, and a shot sized on a guess is no shot.
# Every shot kind waits that long, as long as CS-402 waits before it says a setting is missing. After it, a
# setting runs on the last value read since the controller started, else on its built-in value (CS-402).
SETTINGS_WAIT_PASSES = 3
# The settings that size a zone's water. One never read since the controller started holds that zone, its
# rescues included (_settings_hold): a built-in plant count or daily limit is a guess at how much water goes in.
# Every other zone, and every other missing setting, carries on.
WATER_SIZING = ("substrate_volume", "plant_count", "drippers_per_plant", "dripper_flow_rate", "max_daily_volume")

# Who gets which phone push is the integration's, for the whole site (docs/NOTIFICATIONS.md): it publishes how
# many phones are set up, and the watering-stopped threshold, here. Read at most once a minute.
NOTIFY_CONFIG = "sensor.crop_steering_notify_config"
NOTIFY_CONFIG_S = 60.0
# How long crop_steering.notify may take to push to the phones: what a push to notify_service always could.
NOTIFY_TIMEOUT_S = 12
# The most one loop spends sending its phase changes and the AI assistant's moves: they are only news, and the loop is not.
EVENTS_BUDGET_S = 10.0
# The journal (journal_out.py, ruling R5): after a flush that failed, this many passes send nothing; a hold
# standing on one reason is journaled again (intent.held) after this many seconds.
JOURNAL_BACKOFF_PASSES = 5
HELD_REEMIT_S = 1800
JOURNAL_FLUSH_BUDGET_S = 1.5  # no flush batch starts later than this into the flush
# The backfill (_journal_backfill) queues at most this many events a pass, and only into the first half of the
# outbox's cap, so it never pushes a live event out and never holds one up for long.
JOURNAL_BACKFILL_CHUNK = 200
JOURNAL_BACKFILL_SHARE = 0.5
BACKFILL_LEDGER_TRIES = 3  # failed runs on a damaged ledger before its readable lines are taken without the rest
_HELD_NUMBERS = re.compile(r"\d{1,2}:\d{2}|[-+]?\d+(?:\.\d+)?")  # a hold's times and numbers (_journal_held)
# The codes whose severity is critical in docs/error-codes.json (tests/test_error_codes.py keeps the two equal):
# their push is urgent, a high-priority one on a phone whose row asks for that.
CRITICAL_CODES = frozenset({"CS-201", "CS-202", "CS-203", "CS-204", "CS-207", "CS-211", "CS-212", "CS-301",
                            "CS-308", "CS-310", "CS-311", "CS-315", "CS-402", "CS-601", "CS-606", "CS-617",
                            "CS-801", "CS-809", "CS-811", "CS-901", "CS-902"})
# How often a standing alert pushes again, by its severity in docs/error-codes.json (tests/test_error_codes.py
# keeps INFO_CODES equal to the info codes): a critical code, or a warning that means a zone is not being watered,
# every 30 minutes for as long as it lasts; any other warning after 15 minutes, then 1, 2 and 4 hours, then every
# 8 hours; an info code once. Each episode starts the schedule again: an alert cleared (or not raised for
# ALERT_EPISODE_GAP_S) and raised again, or raised under another code. Held in memory only: a restart pushes once.
NOT_WATERING_CODES = frozenset({"CS-206", "CS-208", "CS-209", "CS-210", "CS-316", "CS-602"})
INFO_CODES = frozenset({"CS-205", "CS-305", "CS-403", "CS-501", "CS-702", "CS-705", "CS-711", "CS-712", "CS-714",
                        "CS-906"})
WARNING_REPUSH_MIN = (15, 60, 120, 240, 480)
ALERT_EPISODE_GAP_S = 3600
# CS-310: a zone's moisture rising by BACKUP_RISE_PTS within BACKUP_WINDOW_MIN while no water went in, its valve
# closed for BACKUP_GRACE_MIN before (the wetting front of a shot keeps rising a while): water coming up from below,
# a table that isn't draining. Backtested on a production room's 22-30 Sep 2026 readings: the two real episodes (one
# zone filling from a stopped sump, 28 Sep 21:19 and 29 Sep 12:09) and nothing else. Cleared after BACKUP_CLEAR_MIN
# without a rise. Not watched in a room whose Drainage select says free_drain: nothing there can back up.
BACKUP_RISE_PTS, BACKUP_WINDOW_MIN, BACKUP_GRACE_MIN, BACKUP_CLEAR_MIN = 3.0, 60.0, 45.0, 60.0
# Field capacity follows the zone's highest readings (_follow_fc). When it moves by this many points or more, the P2
# re-water threshold moves with it; a smaller move is field capacity only. The rescue (P3 emergency) floor never moves.
# The room's substrate profile sets it (fc_shift_min); this is the generic profile's.
FC_SHIFT_MIN = SUBSTRATE_PROFILES["generic"]["fc_shift_min"]
# A probe reading older than this many minutes is not used (_read_sensor). The heartbeat publishes it for the dashboard.
SENSOR_MAX_AGE_MIN = 20
# The most the follower moves any one setpoint in a grow-day, in points: a drifting probe or a flood can only drag the
# ladder this far a day. The fallback of the room's Max setpoint move per day (_step_limit).
FC_STEP_MAX = 1.0
FC_LADDER = ("field_capacity", "p1_target_vwc", "p2_vwc_threshold")  # what the follower moves
# The Vmax advisory's P1 wet-up series is kept in state.json (per zone) with at most this many readings.
VMAX_SERIES_MAX = 40
# CS-311: the sump pump a room drains to (option sump_power_sensor) drawing no power for SUMP_SILENT_H while the
# room is on. Observed on a production room: its sump ran every 1 to 1.5 hours, day and night, 22-28 Sep 2026 (its
# longest gap 2.37 h) and then not at all for 41.6 h: its tables backed up. Checked every SUMP_CHECK_MIN from Home
# Assistant's history, as a run lasts about a minute and a loop could miss it; a run is more than the room's Sump
# Pump Run Threshold, or SUMP_RUN_W where the integration has no such setting (compared in W, whatever unit the
# plug reports: _device_history).
SUMP_SILENT_H, SUMP_CHECK_MIN, SUMP_RUN_W = 3.0, 5.0, 20.0
# CS-320: the same pump on for this long without a stop. A normal run on that room takes 2 to 4 minutes; in December
# 2026 its pump stayed on for two weeks and nothing said so, as CS-311 only asks whether it ran.
SUMP_STUCK_MIN = 30.0
# CS-317: the pump (option pump_power_sensor) draws more than the room's Pump Dead-Head Power with every zone
# valve of the room reading off for this long, outside a shot, a hold or a batch. It only tells.
DEADHEAD_S, DEADHEAD_W = 60.0, 20.0
# The room's waste-valve rule (select waste_valve_rule): Off (as before), Check closed, Close for each shot.
WASTE_CHECK, WASTE_CLOSE = "Check closed", "Close for each shot"
# The runoff estimator (runoff_balance.py, select runoff_estimator, off by default): the sump's runs and each mapped AC
# and dehumidifier's run time are read from Home Assistant's history every RUNOFF_CHECK_MIN (RUNOFF_FIRST_H back the
# first time) and the balance refitted every RUNOFF_FIT_MIN. A unit mapped by its power counts as running above the
# room's HVAC run power (HVAC_RUN_W where the integration has no such setting).
RUNOFF_MODES = ("off", "shadow", "shown_alerts", "ai")
RUNOFF_CHECK_MIN, RUNOFF_FIT_MIN, RUNOFF_FIRST_H, HVAC_RUN_W = 10.0, 30.0, 48.0, 50.0
# Room model, plumbing helpers, and pure formatting/time helpers live in room_model.py
# and are re-exported at the top of this module for full backward compatibility.


def _instance_id(path):
    return room_model._instance_id(path, log_fn=log)


for _mixin_mod in (
    controller_state,
    controller_autoset,
    controller_monitors,
    controller_actuators,
    controller_scheduling,
):
    _mixin_mod._bind(sys.modules[__name__])


class Controller(
    controller_state.StateDiscoveryMixin,
    controller_autoset.AutoSetpointsGrowDayMixin,
    controller_monitors.MonitorsAlertsMixin,
    controller_actuators.ActuatorShotMixin,
    controller_scheduling.SchedulingJournalMixin,
):
    # Batch-tank dosing (dosing_runner.py, docs/DOSING.md): None until __init__ builds it. A shot starts,
    # and a batch holds a room, under _shot_lock, so a shot is either seen running or never starts.
    dosing = None
    _shot_lock = threading.Lock()

    def __init__(self):
        o = load_options()
        # ---- shared (cross-room) config ----
        # notify_service is OPTIONAL with an empty default: unset = no mobile push (persistent
        # notifications still fire), never a fallback to the developer's phone.
        self.notify_service = (o.get("notify_service") or "").strip()
        self.notify_min = float(o.get("notify_min", 30))
        self.instance_name = o.get("instance_name", "Crop Steering")
        # External operator holds (tank dosing / manual fill / flush). Facility-specific, so
        # they are an OPTION with an empty default — an install without them never holds on
        # them. Configure your own input_boolean/switch ids to enable.
        self.hold_entities = [e for e in (o.get("hold_entities") or []) if e]
        self._holds_card = None  # CS-210's card (_check_holds): True up, False down, None maybe (a previous run's)
        self.feed_grace_min = float(o.get("feed_grace_min", 30))
        self.blind_fallback_min = float(o.get("blind_fallback_min", 90))
        # Optional (CS-311): the power sensor of the sump pump a room's tables drain to, one for every room or
        # `room=sensor` pairs, and how long it may stand still while the room is on. Unset = not watched.
        self.sump_sensors = room_option(o.get("sump_power_sensor"))
        self.sump_silent_h = float(o.get("sump_silent_hours") or SUMP_SILENT_H)
        self.sump_silent_rooms = room_hours(o.get("sump_silent_hours_by_room"))  # `room=hours`: instead, there
        # Optional (CS-317): the power sensor of a room's feed pump, like the sump's. Unset = not watched.
        self.pump_power = room_option(o.get("pump_power_sensor"))
        # The AI assistant: a brain judges the engine's decisions inside a code envelope (docs/AI_ASSISTANT.md). None = rules;
        # brain_status says which brain runs and why, whether or not one is built (the brain panel shows it).
        logging.getLogger("anthropic").setLevel(logging.WARNING)  # no request or header ever reaches the log
        logging.getLogger("httpx").setLevel(logging.WARNING)
        log("brain SDK: " + (f"anthropic {getattr(jev_client.anthropic, '__version__', '')}".strip()
                             if jev_client.anthropic is not None else "not installed (rules only on this device)"))
        data_dir = os.path.dirname(runtime_env.state_path(os.environ)) or "."
        try:
            self.brain_status = brain_bridge.resolve_provider(o, data_dir)
            self.jev = brain_bridge.build(o, runtime_env.state_path(os.environ), log, self.brain_status)
            if self.jev is None:
                log(f"brain: rules ({self.brain_status.state}). {self.brain_status.words}")
        except Exception as e:  # the brain can never stop the controller starting
            log("brain: off, it could not start:", jev_client.redact(str(e)))
            self.jev, self.brain_status = None, brain_bridge.start_failed()
        self.loop_seconds = float(o.get("loop_seconds", 60))
        self.flow_lps = float(
            o.get("flow_lps", 0.02)
        )  # generic last-resort fallback — real flow is computed live per zone
        self.substrate_l = float(
            o.get("substrate_l", 5)
        )  # generic last-resort fallback — real volume read live from the integration
        self._opt_lon = float(o.get("lights_on_hour", SHIPPED_LIGHTS[0]))
        self._opt_loff = float(o.get("lights_off_hour", SHIPPED_LIGHTS[1]))
        # The app always uses /data/state.json (HA-managed, survives Rebuild); a container keeps it in
        # its data volume (F2_DATA_DIR). F2_STATE_PATH lets a test/dev rig redirect the file BEFORE this
        # constructor's own _load_state()/adoption pass reads and writes it.
        self._state_path = runtime_env.state_path(os.environ)
        # Who this controller is, in its heartbeat, so the duplicate-controller guard can tell another one
        # apart (duplicate_hold). Beside state.json, as dosing_state.json is: one data folder, one identity.
        self.instance_id = _instance_id(os.path.join(os.path.dirname(self._state_path) or ".", "instance_id"))
        # The journal's outbox, beside state.json: shots, phases, holds and alerts, for the integration's event
        # journal. Only ever a local append in the pass; sent after it (_flush_journal).
        self.journal = journal_out.Outbox(os.path.join(os.path.dirname(self._state_path), "journal_outbox.jsonl"))
        self.journal.client = f"f2_control/{CONTROLLER_VERSION}"
        self._journal_skip = 0  # passes the flush still skips after a failure
        brain_bridge.journal_ledger(self)  # the AI assistant's verdicts and their outcomes, into the same outbox
        self._guard = {}  # room slug -> {"answered", "seen", "until"} (_guard_read)
        self._guard_lock = threading.Lock()
        # Dosing runs in steps on the main loop, which wakes whenever one is due (run, _sleep_for). Like
        # The AI assistant, it can never stop the controller starting, and it only ever acts on an explicit request
        # for a room with dosing set up.
        try:
            self.dosing = dosing_runner.DosingRunner(
                self,
                get=lambda entity, **timeout: ha_get(entity, **timeout),
                call=lambda domain, service, **data: ha_call(domain, service, **data),
                publish=lambda entity, state, attributes: ha_set(entity, state, attributes),
                alert=self._dosing_alert,
                history=lambda entity, since: ha_history(entity, since),
                respond=lambda domain, service, data, timeout: ha_service_response(
                    domain, service, data, timeout),
                state_path=os.path.join(os.path.dirname(self._state_path) or ".", "dosing_state.json"),
                log=log,
                actuators=ACTUATORS,
                refused=lambda: _GATE.state == "all",
            )
        except Exception as e:
            log("dosing: off, it could not start:", e)
            self.dosing = None
        self._busy = False
        self._shot_room = None  # the room whose shot is in flight (see _execute_shot / _safe_off)
        self._shot_pending = None  # that shot's switch sent ON and not yet read back ON (_safe_off_room)
        _GATE.own = self._switched_on  # what a refused token still closes (_AuthGate)
        self._alerted = {}
        self._alert_codes = {}  # key -> the code last raised under it (see _alert_due)
        self._fused_id_cache = (
            {}
        )  # (prefix,metric,zone) -> resolved fused-sensor entity_id
        self._activity = []
        self._last_notify = None
        self._start = datetime.now()
        self._last_discovery = self._start
        self.rediscover_seconds = float(o.get("rediscover_seconds", 300))
        self._defaulted = (
            {}
        )  # entity_id -> consecutive loops it fell back to an engine default
        self._defaulted_this_loop = set()
        self._n_defaulted = 0

        # ---- the DEFAULT room ----
        # Hardware (pump/mainline/valves) comes from the integration's published
        # engine_config descriptor — the operator maps it once in the Crop Steering UI.
        # `hardware`/`zones` keys in options.json still win when present, but they are NOT
        # in the Supervisor schema (the UI rejects unknown keys) — they exist for the test
        # harness and hand-built dev setups only. There is NO facility-specific fallback:
        # an unmapped room holds SAFE (see _blocked) rather than actuating another
        # install's entities.
        # Sensors are owned by the INTEGRATION: it fuses every probe you map to a zone
        # into sensor.crop_steering_vwc_zone_N / _ec_zone_N; the engine reads those.
        desc = self._default_descriptor()
        self._options = o
        self._default_provisional = False
        zones_opt = o.get("zones")
        if zones_opt:
            zones = {int(k): v for k, v in zones_opt.items()}
        else:
            zone_ids, self._default_provisional = self._default_zone_ids(o, desc)
            zones = self._default_zone_map(zone_ids)
        hw = o.get("hardware")
        if not hw:
            valves = {int(k): v for k, v in (desc.get("valves") or {}).items() if v}
            if valves:
                # A zone needs its valve. Pump and mainline are used when mapped and skipped when
                # not: a tent with one smart plug is a complete room (see _execute_shot).
                hw = with_plumbing({
                    "pump": desc.get("pump") or None,
                    "mainline": desc.get("mainline") or None,
                    "valves": valves,
                }, desc)
            else:
                # unmapped — _blocked() holds every zone and alerts until it's configured
                hw = {"pump": None, "mainline": None, "valves": {}}
        hw["valves"] = {int(k): v for k, v in hw["valves"].items()}
        # Source-water feed gate sensors are OPTIONAL and have NO facility default — an empty
        # (or unset) value disables that half of the source-water gate so the add-on works on
        # any install out of the box. Option wins, else the integration descriptor's value.
        default_room = Room(
            slug="default",
            prefix="",
            zones=zones,
            hardware=hw,
            enable_flag=self._default_enable_flag(o, desc),
            feed_ec_sensor=(
                o.get("feed_ec_sensor") or desc.get("feed_ec_sensor") or ""
            ).strip(),
            feed_ph_sensor=(
                o.get("feed_ph_sensor") or desc.get("feed_ph_sensor") or ""
            ).strip(),
            opt_lon=self._opt_lon,
            opt_loff=self._opt_loff,
        )
        if self._default_provisional and not default_room.zones:
            log(
                "config: Home Assistant is not answering yet, or the Crop Steering integration has "
                "not published a room yet, so there is nothing to drive. If it is not set up, add "
                "it in Home Assistant (Settings > Devices & services > Add "
                "integration > Crop Steering). This controller checks every loop and picks the room "
                "up by itself: no restart needed."
            )
        elif not default_room.hw.get("valves"):
            log(
                "config: default room has NO hardware mapped — holding safe. Map each zone's valve "
                "(and the pump and mainline, if the room has them) in the Crop Steering integration "
                "(or the add-on `hardware` option)."
            )
        self.rooms = [default_room]
        # ---- additional rooms: discovered from the integration's published descriptors ----
        self.rooms.extend(self._discover_rooms())

        for room in self.rooms:
            self._log_feed_config(room)
        if len(self.rooms) > 1:
            log(
                "rooms:",
                ", ".join(
                    f"{r.slug}(prefix='{r.prefix}', {len(r.zones)}z, kill={room_gate(r)})"
                    for r in self.rooms
                ),
            )

        # state for all rooms (nested by slug; old flat single-room files load as 'default')
        self._load_state()
        self._apply_setup_descriptors()  # Gate tombstones/revisions before the very first shot.
        # The guard's first read, before run() starts the dosing thread: a room counts as held until its
        # heartbeat has been read.
        for room in self.rooms:
            self._guard_read(room)
        self._signal_stop = None
        self._exiting_now = False
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)

    # ---------- entity id helper ----------
    def _cs(self, room, domain, key):
        """A room-namespaced crop_steering entity id, e.g. _cs(room,'sensor','vwc_zone_1')
        -> 'sensor.crop_steering_vwc_zone_1' (default) / 'sensor.crop_steering_veg_vwc_zone_1'.
        """
        return f"{domain}.crop_steering_{room.prefix}{key}"

    # ---------- durable state ----------
    # ---------- HA read helpers ----------
    def _num(self, entity, default):
        v, attributes, _ = ha_get(entity)
        try:
            value = float(v) if v not in (None, "unknown", "unavailable", "") else None
        except Exception:
            value = None
        if value is None or not math.isfinite(value):
            return float(default)
        self._note_setting(entity, value, attributes)
        return value

    def _zone_num(self, room, zone, suffix, default, optional=False):
        override = parameter_override(
            getattr(room, "strategy_snapshot", None), zone, suffix
        )
        if override is not None:
            ov = float(override)
            if math.isfinite(ov):
                return ov
        seen = self.__dict__.setdefault("_settings_seen", {})  # entity -> the last value read since start
        per = f"number.crop_steering_{room.prefix}zone_{zone}_{suffix}"
        glob = f"number.crop_steering_{room.prefix}{suffix}"

        def number(state):
            try:
                val = float(state)
                return val if math.isfinite(val) else None
            except (TypeError, ValueError):
                return None  # missing, unknown, unavailable, NaN/Inf or not a number: not read

        # One read each, its own state parsed: a second read that failed gave the built-in value as read.
        sizing = suffix in WATER_SIZING
        if sizing:  # whether Home Assistant has the zone's number at all: only a 404 means it has none
            status, (v, attributes, _) = ha_get_status(per)
        else:
            v, attributes, _ = ha_get(per)
        value = number(v)
        if value is not None:
            self._note_setting(per, value, attributes)
            seen[per] = value
            return value
        # The zone has its own number and it reads no number: not the room's value unseen. A setting that sizes
        # the zone's water is unread unless Home Assistant answers it has no such number (the settings wait, then
        # CS-402); any other, answering unavailable or unknown or read earlier in this run, takes the room's
        # value, and CS-402 names the zone's number.
        unread = status != 404 if sizing else v is not None or per in seen
        if unread:
            self._defaulted_this_loop.add(per)
        if not (unread and sizing):
            v, attributes, _ = ha_get(glob)
            value = number(v)
            if value is not None:
                self._note_setting(glob, value, attributes)
                seen[glob] = value
                return value
        # Neither the per-zone NOR the global setpoint entity exists → the engine is silently
        # running its built-in default. On a healthy install the integration creates the global,
        # so this only trips on a real misconfig (renamed/removed entity). Record it so
        # _check_defaulted_setpoints can surface it — EXCEPT engine-only knobs the integration
        # deliberately doesn't create (optional=True): those default by design, never alert.
        if unread and sizing:
            room.__dict__.setdefault("_settings_missing", set()).add(per)
            last = seen.get(per)
            if last is not None:  # the zone's own value, read earlier in this run
                return last
        elif not optional:
            self._defaulted_this_loop.add(glob)
            room.__dict__.setdefault("_settings_missing", set()).add(glob)
            last = seen.get(per, seen.get(glob))
            if last is not None:  # read earlier in this run: a real value, not a guess
                return last
        return None if default is None else float(default)

    def _room_duration_cap(self, room):
        """Read the canonical room cap, or its same-room legacy entity if absent. The heartbeat publishes the
        last one read (`max_shot_s`): a valve open longer than that is not a shot."""
        room._max_shot_s = cap = self._read_duration_cap(room)
        return cap

    def _read_duration_cap(self, room):
        """The room cap as Home Assistant has it: the canonical entity, or its same-room legacy one if
        absent. A read that fails (no answer, an HA error) is not "absent": it keeps the cap read earlier
        this run, or holds.
        `room._cap_seen` is only ever the value the last answered read gave (None after an invalid
        value or a missing entity). Accepted by design: a cap lowered since that read loses to the
        old value if the very next read fails; the read after it applies the new one."""
        for suffix in ("max_shot_duration", "maximum_shot_duration"):
            entity = f"number.crop_steering_{room.prefix}{suffix}"
            status, (raw, _attributes, _updated) = ha_get_status(entity)
            if status == 404:
                room._cap_seen = None
                continue
            if status != 200:
                last = room.__dict__.get("_cap_seen")
                if last is not None:
                    return last
                self._alert(
                    f"duration_config_{room.slug}",
                    "CS-203",
                    "maximum shot length not valid, no shots",
                    "The controller could not read the maximum shot length of the room from Home Assistant, "
                    "and it has read no value since it started, so it starts no shot. The controller does "
                    f"not replace the value with a default.\n\nSetting: {entity}",
                    room=room,
                )
                return None
            value = valid_cap(raw)
            if value is not None:
                room._cap_seen = value
                self._dismiss(f"duration_config_{room.slug}")
                return value
            room._cap_seen = None
            self._alert(
                f"duration_config_{room.slug}",
                "CS-203",
                "maximum shot length not valid, no shots",
                "The maximum shot length of the room must be a number of 5 s or more. It is not, "
                "so the controller starts no shot. The controller does not replace the value with a default."
                f"\n\nSetting: {entity}",
                room=room,
            )
            return None
        # Keep the existing installation fallback only when neither room entity exists.
        return DEFAULT_MAX_SHOT_S

    def _num_or_none(self, entity):
        """Read a number entity as finite float, or None if it doesn't exist / isn't finite."""
        v, attributes, _ = ha_get(entity)
        try:
            value = float(v) if v not in (None, "unknown", "unavailable", "") else None
        except Exception:
            return None
        if value is None or not math.isfinite(value):
            return None
        self._note_setting(entity, value, attributes)
        return value

    def _feed_band(self, room, quantity):
        """The room's feed `quantity` ("ec" or "ph") band as (low, high, unreadable): a bound of 0 or less is no
        bound, and so is a setting Home Assistant does not have (404), as before. `unreadable` names a setting
        that can't be read (unavailable, unknown, not a number, no answer): the band can't be known, so the
        source-water gate holds and the mix check waits. The gate, the gate list and dosing all read it here."""
        band = []
        for end in ("min", "max"):
            entity = f"number.crop_steering_{room.prefix}irrigation_{quantity}_{end}"
            value = self._num_or_none(entity)
            if value is None or not math.isfinite(value):
                if value is not None or ha_get_status(entity)[0] != 404:
                    return 0.0, 0.0, entity
                value = 0.0
            band.append(value)
        return band[0], band[1], None

    def _note_setting(self, entity, value, attributes):
        """A setting read with another value than at its last read: the log says who changed it and
        how. The first read after a start only notes it; the controller's own writes are said where
        they are made (_auto_write)."""
        if not entity.startswith("number.crop_steering_") or not math.isfinite(value):
            return
        now = datetime.now()
        settings = self.__dict__.setdefault("_settings_noted", {})  # entity -> (value, when) last read
        seen = settings.get(entity)
        settings[entity] = (value, now)
        if seen is None or seen[0] == value:
            return
        room, zone, key = self._setting_place(entity)
        unit = str((attributes or {}).get("unit_of_measurement") or "")
        entries = ha_logbook(entity, (seen[1] - timedelta(minutes=1)).astimezone())
        who = log_words.who(entries, value, self._people())
        self._say(room, zone, log_words.change(log_words.setting_name(key), unit, seen[0], value, who))

    def _setting_place(self, entity):
        """The room, zone (None for a room-wide one) and key of a setting's number entity."""
        rest = entity[len("number.crop_steering_"):]
        for room in sorted(getattr(self, "rooms", []), key=lambda r: len(r.prefix), reverse=True):
            if rest.startswith(room.prefix):
                key = rest[len(room.prefix):]
                zoned = re.fullmatch(r"zone_(\d+)_(.+)", key)
                return (room, int(zoned[1]), zoned[2]) if zoned else (room, None, key)
        return None, None, rest

    def _people(self):
        """Each Home Assistant user's person name ({user id: "Sam"}), read again at most every ten
        minutes: only a setting change asks."""
        read, people = getattr(self, "_people_cache", (0.0, {}))
        if not read or time.monotonic() - read > 600:
            people = {
                s["attributes"]["user_id"]: s["attributes"].get("friendly_name") or s["entity_id"][7:]
                for s in ha_get_all()
                if str(s.get("entity_id", "")).startswith("person.")
                and (s.get("attributes") or {}).get("user_id")
            }
            self._people_cache = (time.monotonic(), people)
        return people

    @staticmethod
    def _say(room, zone, text):
        """One line of the log about a room, or one of its zones, tagged as the log tags them."""
        tag = "" if room is None else f"[{room.slug}] " + ("" if zone is None else f"Z{zone} ")
        log(f"{tag}{text}")

    def _detect_zones(self, prefix, fallback):
        """Count zones from the integration's fused VWC sensors. Returns the number of
        consecutive fused VWC sensors that exist under EITHER naming convention —
        sensor.crop_steering_<prefix>vwc_zone_N (current) or the registry-sticky legacy
        sensor.crop_steering_<prefix>zone_N_vwc — or `fallback` if none do (e.g. HA not
        reachable yet at startup). One read of every state: a read that failed part-way counted too few."""
        have = {s.get("entity_id") for s in ha_get_all() if isinstance(s, dict)}
        n = 0
        while n < 24 and {f"sensor.crop_steering_{prefix}vwc_zone_{n + 1}",
                          f"sensor.crop_steering_{prefix}zone_{n + 1}_vwc"} & have:
            n += 1
        return n or fallback

    def _fused_id(self, prefix, metric, z, override=None):
        """Resolve a zone's fused sensor entity_id, tolerating BOTH naming conventions.

        The integration's CURRENT object_id is `crop_steering_<prefix>{metric}_zone_N`, but
        HA entity_ids are sticky to the registry from first creation: a box originally set up
        under an older integration that keyed the sensor `zone_N_{metric}` KEEPS that id
        forever, even after the code switched conventions. The engine reads by entity_id, so a
        mismatch makes it blind (the bug that froze every zone in P2). This probes HA for
        whichever id actually exists and caches the hit. If neither is present yet (HA not up
        at startup) it returns the current-convention id WITHOUT caching, so it re-resolves
        once the entity appears. An explicit `override` (a user-mapped id from the `zones`
        option) wins when it exists."""
        key = (prefix, metric, z)
        hit = self._fused_id_cache.get(key)
        if hit:
            return hit
        current = f"sensor.crop_steering_{prefix}{metric}_zone_{z}"
        legacy = f"sensor.crop_steering_{prefix}zone_{z}_{metric}"
        for cand in ([override] if override else []) + [current, legacy]:
            v, _, _ = ha_get(cand)
            if v not in (None, "unknown", "unavailable", ""):
                self._fused_id_cache[key] = cand
                return cand
        return override or current

    def _on(self, entity, default=False):
        v, _, _ = ha_get(entity)
        if v in (None, "unknown", "unavailable", ""):
            return default
        return str(v).lower() in ON_STATES

    def _device(self, entity, quantity, keep_refused=False, pick=None):
        """One read of a mapped device (a moisture or EC probe, a feed probe, a power plug) through the device-unit
        table (crop_steering_engine.defaults.UNITS) -> (value in the quantity's canonical unit or None, state,
        unit, last_updated, how the unit was taken or None when there is no number, attributes). Every numeric
        device read goes through here or _device_history, so none can skip the table (tests/test_device_units.py).
        The unit of an entity that is unavailable now is the one it last reported this run. `pick(read)`: the read
        to use instead of `entity`'s own (a calibrated feed probe, _feed_value)."""
        read = ha_get(entity)
        v, attrs, lu = (read if pick is None else pick(read))[:3]
        seen = self.__dict__.setdefault("_device_units", {})
        unit = (attrs or {}).get("unit_of_measurement")
        if v in (None, "unknown", "unavailable", ""):
            return None, v, seen.get(entity, unit), lu, None, attrs
        seen[entity] = unit
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None, v, unit, lu, None, attrs
        if not math.isfinite(f):
            return None, v, unit, lu, None, attrs
        value, taken = self._canonical(entity, quantity, f, unit, keep_refused)
        return value, v, unit, lu, taken, attrs

    def _canonical(self, entity, quantity, number, unit, keep_refused=False, keep_unknown=False):
        """`number` from `entity` in its quantity's canonical unit -> (value or None, how the unit was taken). A
        unit that is not simply recognised is said once a run in the log, naming the sensor and the unit.
        `keep_refused`: a refused unit is read as the canonical unit while plausible, as before the table (the
        source-water gate holds on a dead feed probe, so setting one aside would stop a room that waters).
        `keep_unknown`: a unit the table does not know, or none, is read as the canonical unit whatever the
        number, as before the table (the dosing runner: its own checks bound every dose)."""
        value, taken = to_canonical(quantity, number, unit)
        lo, hi = UNITS[quantity]["plausible"]
        if taken == "refused" and keep_refused and lo <= number <= hi:
            value, taken = number, "kept"
        if taken in ("unrecognised", "implausible") and keep_unknown:
            value, taken = number, "as before"
        said = self.__dict__.setdefault("_unit_notices", set())
        if taken != "recognised" and (entity, unit, taken) not in said:
            said.add((entity, unit, taken))
            table = UNITS[quantity]
            log(f"unit: {entity} reports {quantity} in {unit or 'no unit'!r}: " + {
                "refused": f"no exact conversion to {table['canonical']}, so its readings are set aside",
                "kept": f"no exact conversion to {table['canonical']}, but it is read as {table['canonical']} "
                        f"while it stays within {lo:g}-{hi:g}, as it always was, so it keeps feeding its gate",
                "unrecognised": f"not a unit the table knows, so it is read as {table['canonical']} "
                                f"while it stays within {lo:g}-{hi:g}",
                "implausible": f"not a unit the table knows, and {number:g} is outside {lo:g}-{hi:g} "
                               f"{table['canonical']}, so the reading is set aside",
                "as before": f"not a unit the table knows, so it is read as {table['canonical']}, as it always was",
            }[taken])
        return value, taken

    def _device_history(self, entity, quantity, since, gaps=False):
        """Every reading `entity` has had since `since`, through the device-unit table, as [(value, last_changed)],
        or None when there is no evidence: Home Assistant can't say, or a reading had to be set aside for its
        unit. History rows carry no unit (ha_history asks for none), so each is read in the unit the entity
        reports now, or last reported this run while it is unavailable. `gaps`: a state that is no number (the
        device was unavailable) is kept as (None, last_changed) instead of left out."""
        rows = ha_history(entity, since)
        if rows is None:
            return None
        unit = self._device(entity, quantity)[2]
        out = []
        for state, changed in rows:
            try:
                number = float(state)
            except (TypeError, ValueError):
                if gaps:
                    out.append((None, changed))
                continue
            value = self._canonical(entity, quantity, number, unit)[0]
            if value is None:
                return None
            out.append((value, changed))
        return out

    def _read_sensor(self, entity, quantity, max_age_min=SENSOR_MAX_AGE_MIN, keep_refused=False, pick=None):
        """A device's live reading in its quantity's canonical unit, or None: no number, set aside for its unit,
        outside the quantity's sane range, stale, or stamped in the future. `pick`: as _device's."""
        lo, hi = UNITS[quantity]["plausible"]
        f, _v, _unit, lu, _taken, _attrs = self._device(entity, quantity, keep_refused, pick)
        if f is None or f < lo or f > hi:
            return None
        try:
            if not lu:
                return None
            ts = datetime.fromisoformat(str(lu).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                return None
            age = (datetime.now(timezone.utc) - ts).total_seconds()
            if age < -60.0 or age > max_age_min * 60.0:
                return None
        except (ValueError, TypeError, OverflowError):
            return None
        return f

    def _feed_read(self, room, quantity, raw, read, get):
        """Ruling R4: which reading of the room's feed `quantity` ("ph" or "ec") probe `raw` to use, given `raw`'s own
        `read` (made by the caller's device read), as (the entity read, (state, attributes, last_updated)). The
        corrected sensor is read with `get` (ha_get, or the dosing runner's read), and only while a calibration applies.
        - No calibration applied for `quantity` (room._feed_calibration): `raw`'s own read, as before.
        - Applied, and FEED_CORRECTED is a number for `raw` itself, applied and live (not a value restored after a
          restart): its number.
        - Applied, but the corrected sensor for `raw` reads `applied: false` (a revert the cached descriptor has not
          followed yet): `raw`'s own read, as the integration says.
        - Applied otherwise (the corrected sensor unavailable, missing, restored or for another probe): raw x gain + bias.
        A raw probe with no number is read as it is, whatever the corrected sensor shows: a dead probe stays dead. The
        number is in `raw`'s unit, so `raw`'s attributes (its unit) and its last_updated (the reading's age) go with
        it. A calibration in force is never read past: the raw number is never used uncorrected."""
        fix = (getattr(room, "_feed_calibration", None) or {}).get(quantity)
        if not fix:
            return raw, read
        corrected = FEED_CORRECTED.format(room.prefix, quantity)
        state, attrs = get(corrected)[:2]
        attrs = attrs if isinstance(attrs, dict) else {}
        number = _finite_number(read[0])
        if number is None:
            return raw, read
        if attrs.get("applied") is False and attrs.get("source") == raw and state != "unavailable":
            return raw, read  # the integration says none applies (a revert): before the descriptor follows
        live = _finite_number(state)
        if (live is not None and attrs.get("applied") is True and attrs.get("source") == raw
                and not attrs.get("restored")):
            return corrected, (state, *read[1:3])
        return raw, (repr(number * fix["gain"] + fix["bias"]), *read[1:3])

    def _read_calibrating(self, room):
        """dosing_config as (state, attributes): the integration's sensor the dosing runner reads too."""
        return ha_get(DOSING_CONFIG.format(room.prefix))[:2]

    def _calibrating_entry(self, room):
        """(readable, dosing_config's `calibrating`): read by the gate itself, never through the dosing runner.
        Inside a pass (loop_once opens _calibrating_pass) one read serves every zone for CALIBRATING_CACHE_S."""
        cache = getattr(self, "_calibrating_pass", None)
        if cache is not None and room.prefix in cache:
            at, answer = cache[room.prefix]
            if 0 <= time.monotonic() - at < CALIBRATING_CACHE_S:
                return answer
        state, attrs = self._read_calibrating(room)
        readable = state not in (None, "", "unknown", "unavailable") and isinstance(attrs, dict)
        answer = (readable, attrs.get("calibrating") if readable else None)
        if cache is not None:
            cache[room.prefix] = (time.monotonic(), answer)
        return answer

    def _feed_calibration_hold(self, room, quantity):
        """Why the room's feed `quantity` ("ph" or "ec") probe can't be read as the feed, or None: a calibration
        session is open for it (_calibrating_entry): it sits in a buffer. The integration publishes every open session
        together (calibration.merge_holds): an entry naming a feed probe holds that probe's quantity, whatever pump
        is with it; a pump's alone holds nothing here; any other entry counts for both probes. A dosing_config that
        can't be read holds only a quantity with a calibration applied (fail-closed); without one it is as before."""
        readable, entry = self._calibrating_entry(room)
        if not readable:
            if quantity in (getattr(room, "_feed_calibration", None) or {}):
                entity = DOSING_CONFIG.format(room.prefix)
                return FEED_CALIBRATION_UNREAD.format(name={"ph": "pH", "ec": "EC"}[quantity], entity=entity)
            return None
        if not entry:
            return None
        if isinstance(entry, dict):
            sessions = entry.get("sessions")
            if isinstance(sessions, list) and sessions:
                probes = {s.get("probe") for s in sessions if isinstance(s, dict) and s.get("probe")}
                if f"feed_{quantity}" in probes:
                    return FEED_CALIBRATING
                if probes and probes <= {"feed_ph", "feed_ec"}:
                    return None
                if not probes and all(isinstance(s, dict) and s.get("pump") for s in sessions):
                    return None
            probe = entry.get("probe")
            if probe in ("feed_ph", "feed_ec"):
                return FEED_CALIBRATING if probe == f"feed_{quantity}" else None
            if probe is None and entry.get("pump"):
                return None
        return FEED_CALIBRATING

    def _feed_value(self, room, quantity):
        """The room's feed `quantity` ("ph" or "ec") now, in its canonical unit, and the entity it was read from
        (_feed_read: the corrected sensor, or the raw probe, corrected or not): (value or None, entity). None: no
        number, set aside for its unit, implausible, stale, or stamped in the future (_read_sensor). A feed EC probe in
        ppm or ppt is read as before (keep_refused): never a new dead-feed hold."""
        raw = getattr(room, f"feed_{quantity}_sensor")
        chosen = [raw]

        def pick(read):
            chosen[0], read = self._feed_read(room, quantity, raw, read, ha_get)
            return read

        return self._read_sensor(raw, quantity, keep_refused=quantity == "ec", pick=pick), chosen[0]

    def _adopt_feed_calibration(self, room, attrs):
        """engine_config's `feed_calibration` ({q: {gain, bias, ...}}) into room._feed_calibration, saved in the room's
        state block (_feed_calibration) so a restart with Home Assistant down still corrects. `attrs` is a readable
        descriptor: without the key it clears the calibration; a key that can't be read keeps the last one."""
        fixes = _feed_fixes(attrs.get("feed_calibration", {}))
        unread = self.__dict__.setdefault("_feed_calibration_unread", set())
        if fixes is None:
            if room.slug not in unread:
                unread.add(room.slug)
                log(f"[{room.slug}] engine_config feed_calibration can't be read "
                    f"({attrs.get('feed_calibration')!r}): the last one stays in force")
            return
        unread.discard(room.slug)
        if fixes == getattr(room, "_feed_calibration", {}):
            return
        room._feed_calibration = fixes
        log(f"[{room.slug}] feed probe calibration in force: "
            + (", ".join(f"{q} x{f['gain']:g} {f['bias']:+g}" for q, f in sorted(fixes.items())) or "none"))
        self._save_state()

    def _read_feed_ec(self, room, held=False):
        """`held`: _feed_calibration_hold's answer when the caller has it (False: read it here)."""
        if not room.feed_ec_sensor:
            return None
        if (self._feed_calibration_hold(room, "ec") if held is False else held):  # a buffer is no feed reading
            return None
        feed = self._feed_value(room, "ec")[0]
        if feed is not None:
            lo, hi, unread = self._feed_band(room, "ec")  # a band that can't be read proves no reading good
            if not unread and (lo <= 0 or feed >= lo) and (hi <= 0 or feed <= hi):
                room._feed_last_good_value, room._feed_last_good_time = (
                    feed,
                    datetime.now(),
                )
        return feed

    def _recipe_feed_ec(self, room):
        """The feed EC (mS/cm) the feed recipe in use today declares, as the integration publishes it on
        sensor.crop_steering_<prefix>dosing_config (`feed.ec`), or None: no dosing setup, no feed recipe
        in use, none declared, or not a number in 0.1-10. Declared, never measured: it stands in only
        where no feed EC probe reads, and the source-water gate never runs on it."""
        feed = ha_get(f"sensor.crop_steering_{room.prefix}dosing_config")[1].get("feed")
        try:
            ec = float(feed.get("ec"))
        except (AttributeError, TypeError, ValueError):
            return None
        return ec if 0.1 <= ec <= 10 else None

    def _watch_feed_known(self, room):
        """CS-907, raised once: a room with no feed EC probe and no recipe feed EC has an unknown feed, and decide()
        takes no EC flush on a feed it never measured. The card comes down when either appears."""
        key = f"feed_unknown_{room.slug}"
        if not room.zones or room.feed_ec_sensor or self._recipe_feed_ec(room) is not None:
            self._dismiss(key)
        elif key not in self._alerted and getattr(room, "legacy_feed_ec", None) is not None:
            self._alert(
                key,
                "CS-907",
                "The feed EC is unknown: the old 3.0 mS/cm is assumed",
                "The room has no feed EC probe and its feed recipe declares no EC. As before the update to "
                f"3.18, the controller assumes a feed EC of {room.legacy_feed_ec:g} mS/cm for EC flushes and "
                "holds for a high EC. Set a recipe feed EC or map a feed EC probe: the assumption then stops.",
                room=room,
                quiet=False,
            )
        elif key not in self._alerted:
            self._alert(
                key,
                "CS-907",
                "EC flushing is off: the feed EC is unknown",
                "EC flushing is off in this room: set a recipe feed EC or map a feed EC probe. The room has no "
                "feed EC probe and its feed recipe declares no EC, so the controller cannot tell whether the feed "
                "can lower the pore EC. Zones are watered on their moisture only, with no EC flush and no hold "
                "for a high EC.",
                room=room,
                quiet=False,
            )

    def _read_feed_ph(self, room, held=False):
        """`held`: as _read_feed_ec's."""
        if not room.feed_ph_sensor:
            return None
        if (self._feed_calibration_hold(room, "ph") if held is False else held):  # a buffer is no feed reading
            return None
        ph = self._feed_value(room, "ph")[0]
        if ph is not None:
            lo, hi, unread = self._feed_band(room, "ph")  # a band that can't be read proves no reading good
            if not unread and (lo <= 0 or ph >= lo) and (hi <= 0 or ph <= hi):
                room._feed_ph_last_good, room._feed_ph_last_good_time = (
                    ph,
                    datetime.now(),
                )
        return ph

    def _veg(self, room, zone):
        v, _, _ = ha_get(f"select.crop_steering_{room.prefix}zone_{zone}_steering_mode")
        if v in (None, "unknown", "unavailable", ""):
            v, _, _ = ha_get(f"select.crop_steering_{room.prefix}growth_stage")
        return str(v or "Generative").lower().startswith("veg")

    def _lights_on(self, room, now):
        h = now.hour + now.minute / 60.0
        on, off = room.lights_on_hour, room.lights_off_hour
        return (on <= h < off) if on <= off else (h >= on or h < off)

    def _hours_to(self, now, target):
        h = now.hour + now.minute / 60.0
        d = target - h
        return d if d >= 0 else d + 24.0

    def _grow_day_start(self, room, now):
        return (
            now.date()
            if (now.hour + now.minute / 60.0) >= room.lights_on_hour
            else (now - timedelta(days=1)).date()
        )

    def _refresh_lights(self, room):
        """Lights are configured once in the integration, per room. Read them live from
        number.crop_steering_<prefix>lights_on_hour / _off_hour each loop, keeping the hours last
        read (saved in state.json, so a restart keeps them too) through a loop that can't read them
        or reads them at the same hour (CS-401), and falling back to the add-on option only when
        none have ever been read (an older integration without the entities), and to the shipped
        hours when the option's are the same hour or out of range (CS-401). Log the source once per
        room, and alert once if the integration value disagrees with the (now-legacy) add-on option."""
        lon = self._num_or_none(f"number.crop_steering_{room.prefix}lights_on_hour")
        loff = self._num_or_none(f"number.crop_steering_{room.prefix}lights_off_hour")
        same = lon if lon is not None and lon == loff else None
        if same is not None or (lon is not None and loff is not None and usable_lights(lon, loff) is None):
            # Equal or out-of-range/non-finite hours count as unreadable (CTL-030).
            lon = loff = None
        if not hasattr(room, "_lights_last_read"):
            saved = (getattr(self, "_saved_room_blocks", {}).get(room.slug) or {}).get("_lights")
            room._lights_last_read = usable_lights(*saved) if isinstance(saved, list) and len(saved) == 2 else None
        option = None
        if lon is not None and loff is not None:
            src = "integration"
            if room._lights_last_read != (lon, loff):
                room._lights_last_read = (lon, loff)
                self._save_state()
        elif room._lights_last_read:
            # One unreadable loop (Home Assistant restarting, an integration reload, a timed-out
            # read) must not swap in the option: with the integration on 7-20 and the option on
            # 10-22, 08:30 read as lights-off, the zone was forced to P3, and the next loop's
            # lights-on edge restarted its day, daily volume and shot count included.
            (lon, loff), src = room._lights_last_read, "integration (last reading)"
        elif usable_lights(room.opt_lon, room.opt_loff):
            lon, loff, src = (
                room.opt_lon,
                room.opt_loff,
                "add-on option (integration entity missing)" if same is None
                else "add-on option (integration hours the same)",
            )
        else:
            option = "the same hour" if room.opt_lon == room.opt_loff else "out of range"
            (lon, loff), src = SHIPPED_LIGHTS, (
                "shipped default (option hours the same)" if room.opt_lon == room.opt_loff
                else "shipped default (option hours out of range)"
            )
        if same is not None:
            self._alert(
                f"lights_same_hour_{room.slug}",
                "CS-401",
                "lights-on and lights-off at the same hour",
                f"Lights on hour and Lights off hour are both {int(same)}:00, the same hour. The controller cannot "
                "use the same hour for the two: it gives no time for lights-off. The controller continues on "
                f"{int(lon)}:00-{int(loff)}:00 ({src}). A room lit around the clock is not supported yet. Set the "
                "hours the lights switch on and off."
                f"\n\nSettings: number.crop_steering_{room.prefix}lights_on_hour, "
                f"number.crop_steering_{room.prefix}lights_off_hour",
                room=room,
            )
        elif src == "integration":
            self._dismiss(f"lights_same_hour_{room.slug}")
        if option:
            self._alert(
                f"lights_option_{room.slug}",
                "CS-401",
                "lights hours of the option not usable",
                f"The controller has no lights hours from the integration, and the lights_on_hour and "
                f"lights_off_hour options of the controller ({room.opt_lon:g} and {room.opt_loff:g}) are {option}: "
                "the controller cannot use them. It uses the shipped hours "
                f"{int(lon)}:00-{int(loff)}:00. Set Lights on hour and Lights off hour in the integration, and set "
                "the options to the same hours, from 0 to 23 and not the same hour.",
                room=room,
            )
        else:
            self._dismiss(f"lights_option_{room.slug}")
        if not room._lights_logged:
            tag = "" if room.prefix == "" else f"[{room.slug}] "
            log(f"config: {tag}lights {int(lon)}:00-{int(loff)}:00 (source: {src})")
            if (
                src == "integration"
                and room.prefix == ""
                and (lon != room.opt_lon or loff != room.opt_loff)
                and not self._lights_option_was_never_the_source(room)
            ):
                self._alert(
                    "lights_source",
                    "CS-403",
                    "lights hours come from the integration",
                    f"The controller uses lights-on at {int(lon)}:00 and lights-off at {int(loff)}:00 from "
                    "the integration. The option of the controller still says "
                    f"{int(room.opt_lon)}:00-{int(room.opt_loff)}:00. The controller uses the option only "
                    "when it cannot read the hours of the integration and has not read them since it "
                    "started. Set the option to the same hours, so that it cannot move lights-on. If the "
                    "hours of the integration are wrong, change its Lights on hour and Lights off hour."
                    "\n\nSettings: number.crop_steering_lights_on_hour, number.crop_steering_lights_off_hour",
                    room=room,
                )
            room._lights_logged = True
        room.lights_on_hour, room.lights_off_hour = float(lon), float(loff)
        room._lights_source = src

    def _lights_option_was_never_the_source(self, room):
        """A room made by the setup wizard, on an app whose lights option nobody touched.

        The wizard asks for the lights hours and the integration holds the answer; the option is
        still the shipped 10-22, so "the add-on option still says 10:00-22:00" told every new
        install about a setting they never made. A room on the legacy kill-switch helper may rely
        on exactly that shipped value, and an option somebody changed is somebody's intent: both
        still get the alert."""
        if (room.opt_lon, room.opt_loff) != SHIPPED_LIGHTS:
            return False
        flag = str(self._default_descriptor().get("enable_flag") or "")
        return flag.startswith("switch.crop_steering_")

    # ---------- params + snapshot ----------
    def _params(self, room, zone, ec_known=True):
        veg = self._veg(room, zone)
        sfx = "veg" if veg else "gen"
        base = self._zone_num(room, zone, "p2_vwc_threshold", FALLBACK["p2_vwc_threshold"])
        p1t = self._zone_num(room, zone, "p1_target_vwc", FALLBACK["p1_target_vwc"])
        fc = self._zone_num(room, zone, "field_capacity", FALLBACK["field_capacity"])
        efloor = self._zone_num(room, zone, "p3_emergency_vwc_threshold", FALLBACK["p3_emergency_vwc_threshold"])
        # EC-steer offset is shell-owned (decide() no longer nudges). Bake it into the
        # P2 rewater threshold, clamped to the same safe band the engine used: never
        # below the emergency-floor band, never above the ramp ceiling.
        # Keep learned state for recovery, but never apply stale EC steering while blind to EC.
        p2_thr = base + (float(room.state[zone].get("ec_offset", 0.0)) if ec_known else 0.0)
        p2_thr = max(efloor + 3.0, min(min(p1t, fc) - 1.0, p2_thr))
        prof = _profile(room)
        learn = room.state[zone].get("learn")
        raw = ZoneParams(
            p1_target=p1t,
            p2_threshold=p2_thr,
            p2_shot_size=self._zone_num(room, zone, "p2_shot_size", FALLBACK["p2_shot_size"]),
            p1_initial=self._zone_num(room, zone, "p1_initial_shot_size", FALLBACK["p1_initial_shot_size"]),
            p1_incr=self._zone_num(room, zone, "p1_shot_size_increment", FALLBACK["p1_shot_size_increment"]),
            p1_max_shots=int(self._zone_num(room, zone, "p1_maximum_shots", FALLBACK["p1_maximum_shots"])),
            p1_min_shots=int(self._zone_num(room, zone, "p1_minimum_shots", FALLBACK["p1_minimum_shots"])),
            # new settings: an integration older than them has no such number, and the fallback is the rule as it was
            p1_rise_pts=self._zone_num(room, zone, "p1_rise_pts", FALLBACK["p1_rise_pts"], optional=True),
            p1_max_extra_shots=int(self._zone_num(
                room, zone, "p1_maximum_extra_shots", FALLBACK["p1_maximum_extra_shots"], optional=True)),
            p1_time_between_min=self._zone_num(room, zone, "p1_time_between_shots", FALLBACK["p1_time_between_shots"]),
            # after a stalled ramp the day re-waters the zone's usual P2 drop under what it reached
            p1_stall_band=auto_setpoints.p2_band(learn if isinstance(learn, dict) else {},
                                                 self._zone_num(room, zone, "p2_shot_size", FALLBACK["p2_shot_size"])),
            dryback_target=self._zone_num(
                room,
                zone,
                f"{'vegetative' if veg else 'generative'}_dryback_target",
                FALLBACK[f"{'vegetative' if veg else 'generative'}_dryback_target"],
            ),
            p0_max_wait_min=self._zone_num(room, zone, "p0_maximum_wait_time", FALLBACK["p0_maximum_wait_time"]),
            # Opt-in phase settings (phase_options). Optional: an integration older than them has none, and each
            # fallback is the rule as it was.
            p0_min_wait_min=self._zone_num(
                room, zone, "p0_minimum_wait", FALLBACK["p0_minimum_wait"], optional=True
            ),
            p0_stall_exit=self._on(f"switch.crop_steering_{room.prefix}p0_stall_exit", False),
            ec_flush_target=self._zone_num(room, zone, "ec_flush_target", FALLBACK["ec_flush_target"], optional=True),
            # The zone's own P2 dilute ratio only behind the room's switch (never the room's p2_ec_high_threshold,
            # editable and unread for months: reading it unasked would change watering on update).
            p2_dilute_ratio=(
                self._zone_num(room, zone, "p2_dilute_ratio", FALLBACK["p2_dilute_ratio"], optional=True)
                if self._on(f"switch.crop_steering_{room.prefix}use_p2_ec_thresholds", False)
                else FALLBACK["p2_dilute_ratio"]
            ),
            p2_mode=phase_options.p2_mode(ha_get(f"select.crop_steering_{room.prefix}zone_{zone}_p2_mode")[0]),
            p2_timed_interval_min=self._zone_num(
                room, zone, "p2_timed_interval_min", FALLBACK["p2_timed_interval_min"], optional=True
            ),
            p2_timed_shot_size=self._zone_num(
                room, zone, "p2_timed_shot_size", FALLBACK["p2_timed_shot_size"], optional=True
            ),
            p2_timed_first_h=self._zone_num(
                room, zone, "p2_timed_first_hours", FALLBACK["p2_timed_first_hours"], optional=True
            ),
            p2_end_h_before_off=self._zone_num(
                room, zone, "p2_end_hours_before_off", FALLBACK["p2_end_hours_before_off"], optional=True
            ),
            # Per zone only. Optional: an integration older than the setting leaves it at 0 (off), so
            # P0 waits for the dryback target as it always has, and nothing alerts.
            p0_additional_dryback=self._zone_num(
                room, zone, "p0_additional_dryback", FALLBACK["p0_additional_dryback"], optional=True
            ),
            ec_target_p0=self._zone_num(room, zone, f"ec_target_{sfx}_p0", FALLBACK[f"ec_target_{sfx}_p0"]),
            ec_target_p1=self._zone_num(room, zone, f"ec_target_{sfx}_p1", FALLBACK[f"ec_target_{sfx}_p1"]),
            ec_target_p2=self._zone_num(room, zone, f"ec_target_{sfx}_p2", FALLBACK[f"ec_target_{sfx}_p2"]),
            p3_emergency_floor=efloor,
            p3_emergency_shot=self._zone_num(room, zone, "p3_emergency_shot_size", FALLBACK["p3_emergency_shot_size"]),
            p2_time_between_min=self._zone_num(
                room, zone, "p2_time_between_shots", FALLBACK["p2_time_between_shots"], optional=True
            ),
            p2_min_interval_min=self._zone_num(
                room, zone, "ec_min_interval", FALLBACK["ec_min_interval"], optional=True
            ),
            p3_time_between_min=self._zone_num(
                room, zone, "p3_time_between_shots", FALLBACK["p3_time_between_shots"], optional=True
            ),
            # Opt-in: an older integration has no such switch, and a missing one is off (P3 as before).
            p3_hold=self._on(
                f"switch.crop_steering_{room.prefix}zone_{zone}_p3_dryback_hold", False
            ),
            # Fallback used ONLY when a zone has no readable max_daily_volume entity — e.g. a zone the
            # engine detected from its VWC sensor but the integration never built a cap entity for
            # (num_zones < detected zones). Must fail LOW: under the 200 L the integration's entity allowed
            # when this was set (its limit now follows the zone's size, ZONE_BOUNDS). Was 300, which let
            # orphaned zones free-run to 300 L/day while wired zones honoured their cap.
            max_daily_volume=self._zone_num(room, zone, "max_daily_volume", FALLBACK["max_daily_volume"]),
            field_capacity=fc,
            max_ec=self._zone_num(room, zone, "maximum_ec", FALLBACK["maximum_ec"]),
            stacking_on=self._on(
                f"switch.crop_steering_{room.prefix}ec_stacking_enabled", False
            ),
            watchdog_hours=self._zone_num(room, zone, "watchdog_hours", FALLBACK["watchdog_hours"]),
            # mL/plant x plants -> zone-L floor (0 if either unset). An integration older than the
            # zone's number has only the old input_number helper (TODO: drop that site-shaped id).
            min_daily_volume=self._zone_num(
                room,
                zone,
                "min_daily_ml_per_plant",
                self._num(f"input_number.crop_steering_{room.prefix}zone_{zone}_min_daily_ml_per_plant", 0.0),
                optional=True,
            )
            * self._zone_num(room, zone, "plant_count", FALLBACK["plant_count"])
            / 1000.0,
            # Anti-drown VWC cap on the floor: field capacity plus a margin, inside the engine's
            # 50-100 band. An engine-only knob (no integration entity) still overrides it.
            drown_ceiling=self._zone_num(
                room, zone, "min_floor_drown_ceiling", max(50.0, min(100.0, fc + MIN_FLOOR_FC_MARGIN)), optional=True
            ),
            ec_settle_min=prof["ec_settle_min"],
            p0_ec_flush_ratio=prof["p0_ec_flush_ratio"],
            p0_ec_flush_shot=prof["p0_ec_flush_shot"],
            ec_adjust_up=prof["ec_adjust_up"],
            ec_adjust_down=prof["ec_adjust_down"],
        )
        p, warns = validate_params(raw)
        for w in warns:
            self._alert(
                f"cfg_{room.slug}_z{zone}_{w.split('=')[0]}",
                "CS-401",
                "setting outside the controller range",
                "A setting is outside the range of the controller, so the controller uses the nearest "
                "permitted value. The entity accepts a wider range than the controller. Set the value "
                "inside the range that the detail shows. If the detail compares two settings (a minimum "
                "above its maximum), change one of them. The controller calculates the minimum daily "
                f"volume from the mL for each plant and the plant count.\n\nDetail: {w}",
                room=room,
                zone=zone,
            )
        return p

    def _watch_probe_methods(self, room):
        """CS-502: a zone set to steer on its Lowest or Highest probe that has too few probes that
        agree, so the integration steers it on their median (calculations.fuse_probes publishes the
        choice as `method`, what it used as `steered_by`). Watering carries on, on the median.
        CS-504: a zone with pore and bulk EC probes steering on bulk (`ec_type`), as no pore probe
        reports. Watering carries on."""
        for zone in room.zones:
            for metric, what in (("vwc", "moisture"), ("ec", "EC")):
                looking = self._fused_id(room.prefix, metric, zone, room.zones[zone].get(metric))
                attrs = self._device(looking, metric)[5] or {}
                if metric == "ec" and attrs.get("ec_type") == "bulk":
                    left_out = ", ".join(sorted((attrs.get("excluded") or {}).keys())) or "none"
                    self._alert(
                        f"ec_type_{room.slug}_z{zone}",
                        "CS-504",
                        "zone EC from bulk EC: no pore EC probe reports",
                        "This zone has pore EC probes and bulk EC probes. The integration never mixes "
                        "the two. No pore EC probe reports, so the zone EC comes from its bulk EC "
                        "probes. Bulk EC reads lower than pore EC in the same slab. The EC targets, "
                        "EC stacking and flushes use this lower value until a pore EC probe "
                        "reports again. Check the pore EC probes in the list below."
                        f"\n\nSensor: {looking}\nLeft out: {left_out}",
                        room=room,
                        entity_id=looking,
                        zone=zone,
                    )
                if attrs:
                    self._watch_primary_probe(room, zone, metric, what, looking, attrs)
                chosen, steered = attrs.get("method"), attrs.get("steered_by")
                if not chosen or not steered or chosen == steered:
                    continue
                left_out = ", ".join(sorted((attrs.get("excluded") or {}).keys())) or "none"
                self._alert(
                    f"probe_method_{room.slug}_z{zone}_{metric}",
                    "CS-502",
                    f"too few {what} probes agree for {chosen}",
                    f"The {what} of this zone steers on its {chosen.lower()} probe. This method needs "
                    f"3 probes that agree. Fewer probes agree, so the zone steers on their {steered.lower()}, "
                    "and the shots continue. Check the probes that the reading does not use, for example "
                    "a probe out of its cube or in a puddle. Alternatively, set the zone to Median."
                    f"\n\nSensor: {looking}\nLeft out: {left_out}",
                    room=room,
                    entity_id=looking,
                    zone=zone,
                )

    def _watch_primary_probe(self, room, zone, metric, what, looking, attrs):
        """CS-505: the probe the zone's setup names primary (published as `primary`) gives no reading
        or has stopped reporting, so the zone's reading is made from its other probes. Said once
        while it stays offline; the card goes when it reports again. No primary, no alert."""
        key = f"probe_primary_{room.slug}_z{zone}_{metric}"
        primary = attrs.get("primary")
        why = (attrs.get("excluded") or {}).get(primary) if primary else None
        if why not in ("no reading", "not reporting"):
            if key in self._alerted:
                ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}")
                self._alerted.pop(key, None)
                self._alert_codes.pop(key, None)
            return
        if key in self._alerted:
            return
        self._alert(
            key,
            "CS-505",
            f"the primary {what} probe is offline",
            f"The primary {what} probe of this zone "
            f"{'gives no reading' if why == 'no reading' else 'stopped its reports'}. The zone reading "
            "comes from its other probes, and the shots continue. Check the cable, the power and the "
            "Home Assistant device of the probe. Alternatively, choose a different primary probe under "
            f"Probes for the zone. This alert comes once. It clears when the probe reports again.\n\nSensor: {looking}\n"
            f"Primary: {primary}",
            room=room,
            entity_id=looking,
            zone=zone,
            quiet=False,
        )

    def _snapshot(self, room, zone, now, lights_on, lights_just_on):
        st = room.state[zone]
        vwc = self._read_sensor(
            self._fused_id(room.prefix, "vwc", zone, room.zones[zone].get("vwc")), "vwc"
        )
        ec = self._read_sensor(
            self._fused_id(room.prefix, "ec", zone, room.zones[zone].get("ec")), "ec"
        )
        # the zone's own probe, for what watches the zone itself (a table not draining, the shot table)
        room.__dict__.setdefault("_own_reading", {})[zone] = (vwc, ec)
        shared = getattr(room, "_room_reading", None)  # steering on the room average (_room_average)
        if shared is not None:
            vwc, ec = shared
        if vwc is None:
            return None, self._params(room, zone)
        if bool(st.get("room_avg")) != (shared is not None):
            # The reading the zone is steered on changed source: its peak, its window and the P1 rule's
            # before-shot readings were another reading's, and start again from this one.
            st["room_avg"] = shared is not None
            st["peak"], st["win"] = vwc, []
            st["p1_peak_before"] = st["p1_settled_before"] = None
        if vwc > st["peak"]:
            st["peak"] = vwc
        st["win"] = (st["win"] + [(now, vwc)])[-30:]
        # On the room average the zones are one: the gap between shots counts from active zones' last shot,
        # never disabled/tombstoned zones, so active zones fall due in the same pass.
        last_shot = st["last_shot"]
        if shared is not None:
            active_zones = [
                z for z in room.zones
                if self._on(f"switch.crop_steering_{room.prefix}zone_{z}_enabled", False)
            ]
            last_shot = max(
                (room.state[z]["last_shot"] for z in active_zones
                 if z in room.state and isinstance(room.state[z].get("last_shot"), datetime)),
                default=last_shot,
            )
        rate = 0.0
        if len(st["win"]) >= 3:
            t0, v0 = st["win"][0]
            dt_h = (now.astimezone(timezone.utc) - t0.astimezone(timezone.utc)).total_seconds() / 3600.0
            if dt_h > 0:
                rate = max(0.0, (v0 - vwc) / dt_h)
        ec_settled = self._settled_ec(st, ec, now, _profile(room)["ec_settle_min"])
        feed_live = self._read_feed_ec(room)
        if feed_live is not None:
            feed_ec = feed_live
        elif feed_grace_ok(
            now.timestamp(),
            (
                room._feed_last_good_time.timestamp()
                if room._feed_last_good_time
                else None
            ),
            self.feed_grace_min,
        ):
            feed_ec = room._feed_last_good_value
        else:
            feed_ec = None
        if feed_ec is None:  # measured first, then the feed recipe's declared EC, else unknown (None)
            feed_ec = self._recipe_feed_ec(room)
        if feed_ec is None and not room.feed_ec_sensor:  # ...unless the upgrade kept 3.17.0's 3.0 for a probe-less room
            feed_ec = getattr(room, "legacy_feed_ec", None)
        new_grow_day = self._new_grow_day(room, st, now, lights_on)
        snap = ZoneSnapshot(
            vwc=vwc,
            ec=ec,
            phase=st["phase"],
            peak_vwc=st["peak"],
            dryback_pct=(
                (st["peak"] - vwc) / st["peak"] * 100 if st["peak"] > 0 else 0
            ),
            dryback_rate=rate,
            shot_count=st["shots"],
            phase_minutes=max(
                0.0,
                (now.astimezone(timezone.utc) - st["last_phase_change"].astimezone(timezone.utc)).total_seconds() / 60.0,
            ),
            minutes_since_shot=(
                max(
                    0.0,
                    (now.astimezone(timezone.utc) - last_shot.astimezone(timezone.utc)).total_seconds() / 60.0,
                )
                if last_shot
                else 1e9
            ),
            daily_vol=st["daily_vol"],
            ec_smooth=st["ec_smooth"] if ec is not None else None,
            lights_on=lights_on,
            lights_just_on=lights_just_on,
            hours_to_lights_on=self._hours_to(now, room.lights_on_hour),
            hours_to_lights_off=self._hours_to(now, room.lights_off_hour),
            # the min-daily floor's clock: it is paced from lights-on (core.floor_share)
            hours_since_lights_on=(24.0 - self._hours_to(now, room.lights_on_hour)) % 24.0,
            uptime_min=(now - self._start).total_seconds() / 60.0,
            feed_ec=feed_ec,
            new_grow_day=new_grow_day,
            # the P1 rule (core.decide): reached the target, the peak before the last shot, shots since reaching it
            p1_reached=bool(st.get("p1_reached")),
            p1_peak_before_shot=st.get("p1_peak_before"),
            p1_extra_shots=int(st.get("p1_extra") or 0),
            # ...measured on settled readings, against what the learned gain says the shot should have given
            vwc_settled=self._settled_vwc(st),
            p1_settled_before_shot=st.get("p1_settled_before"),
            p1_expected_rise=st.get("p1_expected_rise"),
            # ...and the ramp shots before the last one that did not rise, unless the probe is in doubt (core.p1_stall)
            p1_flat_shots=int(st.get("p1_flat") or 0),
            p1_probe_suspect=self._p1_probe_suspect(room, zone, st, now) is not None,
            ec_flushing=bool(st.get("ec_flushing")),
            ec_settled=ec_settled,
            # a held plan holds the steering; decide() then fires only the rescues (PLAN_HOLD_EXEMPT)
            steering_held=bool(strategy_block(getattr(room, "strategy_snapshot", None), zone)),
        )
        return snap, self._params(room, zone, ec_known=ec is not None)

    def _room_average(self, room):
        """The room's one steering reading as (moisture, pore EC), or None with the room's "Steer on room average"
        switch off or absent (an older integration): every zone then steers on its own probe, as before. Each is
        the mean over the zones that are switched on and give a reading, None when none does. Every zone of the
        room then decides on this reading with its own settings, so the zones keep one phase and fall due
        together, and each still gets its own shot through its own valve, sized and capped as its own."""
        if not self._on(f"switch.crop_steering_{room.prefix}steer_on_room_average", False):
            return None

        def mean(metric):
            got = [v for v in (
                self._read_sensor(self._fused_id(room.prefix, metric, z, room.zones[z].get(metric)), metric)
                for z in room.zones
                if self._on(f"switch.crop_steering_{room.prefix}zone_{z}_enabled", False)
            ) if v is not None]
            return sum(got) / len(got) if got else None

        return mean("vwc"), mean("ec")

    @staticmethod
    def _own_probe(room, zone, snap):
        """`snap` with the zone's own probe readings, for what watches the zone itself while the room steers on its
        average. `snap` as it is when the room steers each zone on its own probe; None when the zone's own probe
        gives no moisture reading."""
        if getattr(room, "_room_reading", None) is None:
            return snap
        vwc, ec = room.__dict__.get("_own_reading", {}).get(zone, (None, None))
        return None if vwc is None else dataclasses.replace(snap, vwc=vwc, ec=ec)

    @staticmethod
    def _settled_vwc(st):
        """The zone's settled moisture reading (core.settled_reading): the median of its readings over the last
        SETTLED_VWC_MIN minutes, since its last shot. None before the first reading."""
        win = st.get("win") or []
        if not win:
            return None
        start = win[-1][0] - timedelta(minutes=SETTLED_VWC_MIN)
        last = st.get("last_shot")
        return settled_reading([v for t, v in win if t > start and not (isinstance(last, datetime) and t <= last)])

    def _p1_probe_suspect(self, room, zone, st, now):
        """Why this zone's probe is in doubt for the P1 stall exit (core.p1_stall), or None: water bypassing it
        (CS-710 raised for the zone in the last 6 h), or a reading that has not moved at all since the last shot.
        A table not draining (CS-310) the engine sees itself (ZoneSnapshot.backed_up)."""
        raised = getattr(self, "_alerted", {}).get(f"jev_channel_{room.slug}_z{zone}")
        if isinstance(raised, datetime) and (now - raised).total_seconds() < 6 * 3600:
            return "water may bypass the substrate or the probe (CS-710)"
        last = st.get("last_shot")
        since = [v for t, v in st.get("win") or [] if isinstance(last, datetime) and t > last]
        if len(since) >= 5 and max(since) == min(since):
            return f"the reading has not moved since the last shot ({since[0]:g})"
        return None

    def _p1_stall_today(self, room, st, now):
        """This grow-day's stalled ramp ({"day", "at", "rewater"}), or None: one from another grow-day is over."""
        stall = st.get("p1_stall")
        if isinstance(stall, dict) and stall.get("day") == self._grow_day_start(room, now).isoformat():
            return stall
        return None

    def _settled_ec(self, st, ec, now, settle_min=EC_SETTLE_MIN):
        """The pore EC the engine's EC rules act on (ZoneSnapshot.ec_settled).

        A reading counts as settled only settle_min (the room's substrate profile; EC_SETTLE_MIN for generic)
        after the last shot ended: before that the probe
        reads the feed front passing it (6-8 mS/cm during the 22 Sep ramp, on zones whose quiet readings
        were ~4.5). Between settled readings the last one stands. None while the probe itself reads
        nothing valid, and before the first settled reading (decide() then uses the raw reading, as it
        always did). Only settled readings feed ec_smooth, and through it the EC offset step."""
        if ec is None:
            return None
        last = st.get("last_shot")
        if last is None or st.get("last_shot_is_anchor") or (now - last).total_seconds() >= settle_min * 60.0:
            previous = st.get("ec_smooth")
            st["ec_smooth"] = (
                ec if previous is None or not math.isfinite(previous)
                else 0.3 * ec + 0.7 * previous
            )
            st["ec_settled"], st["ec_settled_at"] = ec, now
            return ec
        held = st.get("ec_settled")
        return held if isinstance(held, (int, float)) and math.isfinite(held) else None

    def _new_grow_day(self, room, st, now, lights_on):
        """Lights on, and this zone's daily counters have not been reset for the current grow-day. A zone
        with no dated reset at all (fresh state) only counts from P3, as it always has: a missing date
        never restarts a zone that is already running its day."""
        if not lights_on:
            return False
        ldr = st.get("last_daily_reset")
        if ldr is None:
            return st.get("phase") == "P3"
        return ldr < self._grow_day_start(room, now)

    def _starts_day(self, room, st, now, lights_on, lights_just_on):
        """Will this tick move the zone into P0 on the lights-on / new-grow-day rule (as decide() and
        _blind_time_transition do)?"""
        phase = st.get("phase")
        if not lights_on or phase == "P0":
            return False
        new_day = self._new_grow_day(room, st, now, lights_on)
        return (phase == "P3" and (lights_just_on or new_day)) or (phase in ("P1", "P2") and new_day)

    # ---------- auto setpoints (the engine still fires every shot) ----------
    # ---------- grow-day summaries (day_summary): read-only, never a reason to water or not ----------
    # ---------- room status (On / Off) ----------
    def _room_active(self, room):
        """OFF = nothing growing: no irrigation and no alerts for this room. A switch that has never
        been seen (an integration older than this add-on) means ON, so behaviour never changes
        silently. One that has been seen and cannot be read right now (Home Assistant restarting)
        keeps its last value: an idle room is not woken, reset and re-alerted by every restart."""
        v, _, _ = ha_get(f"switch.crop_steering_{room.prefix}room_active")
        if str(v).lower() in ("on", "off"):
            room._room_active_known = str(v).lower() == "on"
        elif not hasattr(room, "_room_active_known"):
            saved = (getattr(self, "_saved_room_blocks", {}).get(room.slug) or {}).get("_room_active")
            room._room_active_known = True if saved is None else bool(saved)
        return room._room_active_known

    def _room_switched_off(self, room):
        """Stand the room down: its standing alerts are about a room that is now deliberately idle."""
        log(f"[{room.slug}] room switched OFF - irrigation and alerts stand down")
        # A snapshot: dismissing changes the dict (dosing_runner.py raises into it too). A dosing alert
        # is about one event in the batch tank, which a room going idle does not undo: it stays.
        for key in [k for k in list(self._alerted) if not k.startswith("dosing_")
                    and (f"_{room.slug}_" in k or k.endswith(f"_{room.slug}"))]:
            ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}")
            del self._alerted[key]

    # A room switched back on within this many hours of being seen going off carries on where it was.
    ROOM_RESUME_H = 24

    def _room_switched_on(self, room):
        """Switched back on within ROOM_RESUME_H of being seen going off, a room carries on where it
        was: its phases, today's counters and what it has learned. Turning a room off and on to clear a
        fault must not restart its day: on 25 Sep 2026 three zones in P2 went back to a P1 ramp at
        20:53, an hour before lights-off. A room off for longer, or since before the controller last
        started, is a new crop: yesterday's phase, counters and learned ceiling belong to the last one,
        so it starts a fresh run, and its grow-day begins at once when the lights are on, else at
        lights-on. Water history is a record, so it always stays."""
        off_since, room._off_since = getattr(room, "_off_since", None), None
        now = datetime.now()
        elapsed_off = (
            (now.astimezone(timezone.utc) - off_since.astimezone(timezone.utc))
            if off_since is not None
            else None
        )
        if elapsed_off is not None and timedelta(0) <= elapsed_off < timedelta(hours=self.ROOM_RESUME_H):
            minutes = elapsed_off.total_seconds() / 60.0
            log(f"[{room.slug}] room switched ON after {minutes:.0f} min off - carrying on where it was")
            self._save_state()
            return
        log(f"[{room.slug}] room switched ON - starting a fresh run")
        for zone in room.zones:
            old = room.state[zone]
            room.state[zone] = {
                **self._fresh_zone(),
                "phase": "P3",
                "last_shot": datetime.now(),  # the blind-probe schedule counts from switch-on, not from "never"
                "last_shot_is_anchor": True,  # ...but it is not an irrigation, and is never shown as one
                "water_history": old.get("water_history"),
                "water_history_legacy_excluded_l": old.get("water_history_legacy_excluded_l", 0.0),
            }
        room._vmax = {}
        self._save_state()

    # A shot holds the loop, which is synchronous, and a batch of them can hold it past every "not
    # reporting" limit: at the 25 Sep 2026 lights-on, three floor shots in a row kept every room
    # quiet for 8.2 minutes while the controller was busy watering. _wait_shot repeats what each
    # room last reported meanwhile.
    KEEP_ALIVE_S = 60
    # ...at most this many repeats in one round of _wait_shot's checks. A 24-zone room has 25
    # reports, each allowed a second to connect and a second to read: a stalled Home Assistant could
    # hold one round for 50 s, the kill switch unread and the valve open.
    KEEP_ALIVE_WRITES = 2

    def _heartbeat(self, room, now, hardware_fault, room_active=True, loop_error=None, timeout=None):
        room._beat, room._beat_at = (hardware_fault, room_active, loop_error), time.monotonic()
        ha_set(
            f"sensor.crop_steering_{room.prefix}ai_heartbeat",
            "error" if loop_error else "healthy",
            {
                **({"loop_error": loop_error} if loop_error else {}),  # the room's pass raised (_room_error)
                "engine": PRODUCT,
                # which controller is actually RUNNING, for the dashboard's sidebar
                "controller_version": CONTROLLER_VERSION,
                "controller_instance": self.instance_id,  # the duplicate-controller guard's (duplicate_hold)
                "controller_runtime": "container" if _GATE.container else "addon",  # for support
                "last_beat": now.isoformat(),
                # the kill switch this room ACTUALLY uses — the integration's health
                # check reads this so a custom enable_flag isn't flagged as "missing"
                "enable_flag": room_gate(room),
                "hardware_fault": hardware_fault,
                "strategy_snapshot_version": 1,
                "setup_lifecycle_version": 1,
                "strategy_required": getattr(room, "strategy_required", False),
                "strategy_error": (getattr(room, "strategy_snapshot", None) or {}).get("error"),
                # the plan day whose targets are in force, a plan-day catch-up's included (plan_task)
                "plan_day_in_force": ((getattr(room, "strategy_snapshot", None) or {}).get("bridged")
                                      or (getattr(room, "strategy_snapshot", None) or {}).get("grow_day")),
                "plan_bridged": bool((getattr(room, "strategy_snapshot", None) or {}).get("bridged")),
                "setup_revision": getattr(room, "setup_revision", 0),
                "setup_active": getattr(room, "setup_active", True),
                "setup_pending": getattr(room, "_setup_pending", None),
                "room_active": room_active,
                "max_run": self._max_run_report(room),
                "write_failures": _SET_FAILED["count"],  # state writes that failed since the start (ha_set)
                # what the dashboard judges with, the controller's own: a reading older than this is not used,
                # a valve open longer than the last shot's cap is not a shot, and the pore-EC band of a target
                "max_sensor_age_s": SENSOR_MAX_AGE_MIN * 60,
                "max_shot_s": getattr(room, "_max_shot_s", None),
                "pore_ec_neutral": _pore_ec_neutral(room),
            },
            **({"timeout": timeout} if timeout else {}),
        )

    def _keep_alive(self, remaining):
        """While a shot holds the loop, repeat each part of a room's last report once it is a minute
        old: its heartbeat with a fresh time, and its zones' status labels as they were. A round
        repeats at most KEEP_ALIVE_WRITES of them, heartbeats first, then the oldest labels, so the
        shot reads its kill switch again within about one of its 2 s rounds however many zones there
        are; the rest follow in the next rounds. The writes are optional, so they are kept short and
        fit in the time the shot has left with a second to spare. requests applies a timeout to the
        connect and to the read separately, so each write gets half its share; as with the shot's
        reads, a slow network can still overshoot."""
        self._alive()  # a shot is running: the loop is not stopped, it is watering
        timeout = min(0.5, (remaining - 1) / (2 * self.KEEP_ALIVE_WRITES))
        if timeout < 0.25:
            return
        now = time.monotonic()
        beats = [
            (room._beat_at, room, None)
            for room in self.rooms
            if room._beat is not None and now - room._beat_at >= self.KEEP_ALIVE_S
        ]
        labels = [
            (room._status_at[zone], room, zone)
            for room in self.rooms
            # a zone the room no longer has (its zone count changed in place) is not brought back
            for zone in room.zones
            if zone in room._statuses and now - room._status_at[zone] >= self.KEEP_ALIVE_S
        ]
        due = sorted(beats, key=lambda d: d[0]) + sorted(labels, key=lambda d: d[0])
        for _at, room, zone in due[: self.KEEP_ALIVE_WRITES]:
            if zone is None:
                self._heartbeat(room, datetime.now(), *room._beat, timeout=timeout)
            else:
                self._publish_zone_status(room, zone, *room._statuses[zone], timeout=timeout)

    ALIVE_EVERY_S = 10.0  # the alive file is written at most this often

    def _alive(self):
        """Say that the loop is running, for the container's health check (alive.py, healthcheck.py): after each
        completed pass, and through a shot. It stays true for three passes and two minutes, so one slow pass
        is not a stopped controller. Never a reason to fail: a file that cannot be written is said once and
        left."""
        try:
            now = time.monotonic()
            if 0 <= now - self.__dict__.get("_alive_at", -1e9) < self.ALIVE_EVERY_S:
                return
            self._alive_at = now
            if not alive.mark(os.environ, 3 * float(self.loop_seconds) + 120.0) and not self.__dict__.get("_alive_said"):
                self._alive_said = True
                log(f"health check: {alive.path(os.environ)} cannot be written, so a container's health check "
                    "shows unhealthy; the controller itself runs as usual")
        except Exception as e:
            log("health check: alive file error", e)

    def _report_before_acting(self, room, decisions, snaps, now):
        """What _keep_alive repeats is a room's last report, and a room has none that holds when
        this process has not reported it yet, or when its last report said "Room off" and it has
        just been switched on. Before this pass's shots, report it afresh: the heartbeat, and the
        label of each zone that is not watered this pass, as the pass will give it. A zone that is
        to be watered gets no label here (whether its shot is blocked is known only as its turn
        comes), so a stale "Room off" is never repeated for it while it waters."""
        room._statuses, room._status_at = {}, {}
        snapshot = getattr(room, "strategy_snapshot", None)
        # A hardware fault holds every zone of the room, wanting water or not: none reads "Optimal".
        held = self._hardware_fault_short(room)
        for zone, (fire, _size, reason) in decisions.items():
            if not fire:
                self._publish_zone_status(
                    room, zone,
                    zone_status_label(room.state[zone]["phase"], False,
                                      held or strategy_block(snapshot, zone),
                                      not held and zone not in snaps, reason),
                    reason,
                )
        self._heartbeat(room, now, self._hardware_fault_block(room))

    @staticmethod
    def _publish_zone_status(room, zone, label, reason, timeout=None):
        """The zone's status label, for the integration's zone_N_status to show. The controller writes
        only this _app entity: zone_N_status belongs to the integration, and two writers made it flip
        between two vocabularies about twice a minute."""
        room._statuses[zone], room._status_at[zone] = (label, reason), time.monotonic()
        ha_set(
            f"sensor.crop_steering_{room.prefix}zone_{zone}_status_app",
            label,
            {"reason": reason, "friendly_name": f"Zone {zone} status (controller)", "engine": PRODUCT},
            **({"timeout": timeout} if timeout else {}),
        )

    @staticmethod
    def _publish_waiting_for(room, zone, snap, p, now, gates=None):
        """What would move the zone next (crop_steering_engine.waiting_for), for the dashboard's zone
        card and grow-day line. No snapshot (no probe, or the room is off): an empty list, so an old
        one never lingers. A wait's clock time is `at` plus its in_min."""
        conditions = waiting_for(snap, p) if snap is not None else []
        # Kept for the vitals notification's "Next:" lines (_maybe_notify).
        if getattr(room, "_waiting", None) is None:
            room._waiting = {}
        room._waiting[zone] = (conditions, now)
        # And the clock the projection's expected phases follow (_phase_at).
        clocks = room.__dict__.setdefault("_phase_clock", {})
        clocks[zone] = None if snap is None or p is None else ({
            "phase": snap.phase, "lights_on": snap.lights_on, "to_on_h": snap.hours_to_lights_on,
            "to_off_h": snap.hours_to_lights_off, "p2_end_h": p.p2_end_h_before_off,
            "p0_wait_min": max(p.p0_max_wait_min, p.p0_min_wait_min),
            "p0_left_min": max(p.p0_max_wait_min, p.p0_min_wait_min) - snap.phase_minutes}, now)
        ha_set(
            f"sensor.crop_steering_{room.prefix}zone_{zone}_waiting_for_app",
            snap.phase if snap is not None else "none",
            {
                "conditions": conditions,
                "at": now.astimezone().isoformat(timespec="seconds"),
                # every pre-shot gate with pass or hold (gate_report.py), for the zone page's list
                **({"gates": gates} if gates is not None else {}),
                "friendly_name": f"Zone {zone} waiting for (controller)",
                "engine": PRODUCT,
            },
        )

    def _publish_room_off(self, room, now):
        """An OFF room still reports in, so the dashboard shows why it is idle and the integration
        never mistakes a deliberately idle room for a dead engine."""
        px = room.prefix
        try:
            for zone in room.zones:
                self._publish_zone_status(room, zone, "Room off", "Room off (nothing growing)")
                self._publish_waiting_for(room, zone, None, None, now)
                if room.state.get(zone, {}).get("last_shot_is_anchor"):
                    # a room switched on and off again without watering: take back the false
                    # "last irrigation" an earlier controller published for it
                    ha_set(f"sensor.crop_steering_{px}zone_{zone}_last_irrigation_app", "unknown",
                           {"device_class": "timestamp"})
            ha_set(f"sensor.crop_steering_{px}app_status", "room_off",
                   {"engine": PRODUCT, "updated": now.isoformat()})
            ha_set(f"sensor.crop_steering_{px}current_decision", "Room off - nothing growing",
                   {"fired": [], "blocked": []})
            self._heartbeat(room, now, self._hardware_fault_block(room), room_active=False)
        except Exception as e:
            log("publish failed", room.slug, e)

    # ---------- gates ----------
    def _blocked(self, room, zone, reason=None):
        """Why the zone may not be watered this pass, else None: the first check of guards.PASS that holds, with its
        alerts and releases. `reason` is the zone's decision (a held plan lets its rescues through)."""
        held = self._blocked_by(room, zone, reason)
        return held[1] if held else None

    def _blocked_by(self, room, zone, reason=None):
        """_blocked's (guard, why, code), or None: what the act loop journals of the hold."""
        return guards.first(self, guards.PASS, room, zone, {"reason": reason})

    def _plumbing_gate(self, room):
        """guards.PASS "plumbing": why the room's plumbing and its switches disagree (CS-202), else None."""
        plumbing = plumbing_hold(room.hw)
        if plumbing:
            self._alert(
                f"plumbing_{room.slug}",
                "CS-202",
                "plumbing and switches do not agree, no shots",
                "The plumbing of the room setup and the switches mapped to it do not agree. "
                "The room gets no shots until they agree. The detail below tells what to change "
                "in Rooms & setup."
                f"\n\nDetail: {plumbing}.",
                room=room,
            )
            return plumbing
        return None

    def _switchable_gate(self, room, zone):
        """guards.PASS "switchable": the zone's valve, pump or main line the controller cannot switch (CS-313)."""
        undrivable = self._undrivable(room, zone)
        if undrivable:
            names = ", ".join(undrivable)
            self._alert(
                f"actuator_{room.slug}_z{zone}",
                "CS-313",
                "a valve or pump the controller cannot switch, no shots",
                "The zone valve, the pump or the main-line valve has a device type that the controller "
                "cannot open or close. The controller sends it no command, and the zone gets no shots. "
                "In Rooms & setup, map a switch, an input_boolean or a valve in its place."
                f"\n\nCan't be switched: {names}",
                room=room,
                zone=zone,
            )
            return f"{names} can't be switched (a zone valve, main line or pump must be a switch, input_boolean or valve)"
        return None

    def _feed_ec_gate(self, room, zone, reason):
        """guards.PASS "feed_ec": the source-water EC gate. Only when a feed-EC sensor is configured. With no feed
        sensor the gate is disabled (the dosing/fill holds still apply) so the add-on is safe out of the box on
        installs without a reservoir probe."""
        if room.feed_ec_sensor:
            held = self._feed_calibration_hold(room, "ec")
            feed = self._read_feed_ec(room, held)
            lo, hi, unread = self._feed_band(room, "ec")
            if unread:
                return f"source-water EC band unreadable ({unread}) — holding (fail-closed)"
            if lo > 0 or hi > 0:
                if held:  # unreadable: held at once, no grace, no rescue
                    return held
                if feed is None:
                    if not feed_grace_ok(
                        datetime.now().timestamp(),
                        (
                            room._feed_last_good_time.timestamp()
                            if room._feed_last_good_time
                            else None
                        ),
                        self.feed_grace_min,
                    ) and not self._rescue_past_dead_probe(room, zone, reason, "EC"):
                        return f"source-water EC dead >{self.feed_grace_min:.0f}min — holding (fail-closed)"
                    # Inside the grace window only the EC band check is skipped: the pH gate after it
                    # (guards.PASS "feed_ph") still runs.
                elif (lo > 0 and feed < lo) or (hi > 0 and feed > hi):
                    return f"source-water EC {feed:.1f} out of [{lo:g},{hi:g}]"
        return None

    def _feed_ph_gate(self, room, zone, reason):
        """guards.PASS "feed_ph": the pH half of the source-water gate. Bad-pH feed locks out nutrients / burns roots,
        so it is gated too, but only when a feed-pH sensor is configured."""
        if room.feed_ph_sensor:
            ph_lo, ph_hi, unread = self._feed_band(room, "ph")
            if unread:
                return f"source-water pH band unreadable ({unread}) — holding (fail-closed)"
            if ph_lo > 0 or ph_hi > 0:
                held = self._feed_calibration_hold(room, "ph")
                if held:  # unreadable: held at once, no grace, no rescue
                    return held
                ph = self._read_feed_ph(room, held)
                if ph is None:
                    if not feed_grace_ok(
                        datetime.now().timestamp(),
                        (
                            room._feed_ph_last_good_time.timestamp()
                            if room._feed_ph_last_good_time
                            else None
                        ),
                        self.feed_grace_min,
                    ) and not self._rescue_past_dead_probe(room, zone, reason, "pH"):
                        return f"source-water pH probe dead >{self.feed_grace_min:.0f}min — holding (fail-closed)"
                elif (ph_lo > 0 and ph < ph_lo) or (ph_hi > 0 and ph > ph_hi):
                    return f"source-water pH {ph:.2f} out of [{ph_lo:g},{ph_hi:g}]"
        return None

    def _rescue_past_dead_probe(self, room, zone, reason, half):
        """True when a rescue may pass the source-water gate although its feed probe is dead: only while the room's
        switch rescue_past_dead_feed_probe reads ON, and only for a P3 emergency or a watchdog shot. Off (or
        unreadable), and for every other shot, the dead probe holds as it always did. An out-of-band reading is
        never passed, and nothing before the gate (kill switch, holds, dosing, tank minimum, faults) is skipped."""
        if getattr(reason, "kind", None) not in safety_ops.RESCUE_KINDS:
            return False
        if not self._on(f"switch.crop_steering_{room.prefix}rescue_past_dead_feed_probe", False):
            return False
        log(f"[{room.slug}] Z{zone} source-water {half} probe dead: a {reason.kind} rescue passes the gate "
            "(Rescues past a dead feed probe is on)")
        return True

    def _waste_rule(self, room):
        """The room's waste-valve rule: Off (the controller never reads it, as before), WASTE_CHECK or WASTE_CLOSE.
        No mapped waste valve or a confirmed absent legacy select keeps the old Off behavior. A transient
        unreadable/invalid policy is a hold, never permission to ignore an enabled interlock."""
        if not getattr(room, "waste", ""):
            return "Off"
        entity = f"select.crop_steering_{room.prefix}waste_valve_rule"
        state = ha_get(entity)[0]
        if state in ("Off", WASTE_CHECK, WASTE_CLOSE):
            room._waste_rule_known = state
            return state
        if state is None and ha_get_status(entity)[0] == 404 and not getattr(room, "_waste_rule_known", None):
            return "Off"
        return "Unreadable"

    def _waste_hold(self, room):
        """Why the waste valve holds the room's shots, else None (CS-316). Check closed: it must read OFF. Close for
        each shot: it must be a switch the controller can close and read (it is closed at the shot's start)."""
        rule = self._waste_rule(room)
        if rule == "Off":
            return None
        waste = room.waste
        state = str(hw_get(waste)[0]).lower()
        if rule == WASTE_CLOSE and waste.split(".", 1)[0] in ACTUATORS and state in ("on", "off"):
            self._dismiss(f"waste_{room.slug}")
            return None
        if rule == WASTE_CHECK and state == "off":
            self._dismiss(f"waste_{room.slug}")
            return None
        why = (f"waste valve {waste} reads {state}" if state in ("on", "off")
               else f"waste valve {waste} offline (reads neither on nor off)")
        if rule == "Unreadable":
            why = "waste valve rule unreadable (no shot until its policy can be confirmed)"
        if rule == WASTE_CLOSE and waste.split(".", 1)[0] not in ACTUATORS:
            why = f"waste valve {waste} can't be switched by the controller"
        self._alert(
            f"waste_{room.slug}",
            "CS-316",
            "the waste valve is not closed, no shots",
            "The waste valve rule of this room says that the waste valve must be closed for a shot. "
            + ("It does not read off, so the feed would go to waste while the controller counts it as given. "
               if rule == WASTE_CHECK else
               "The controller closes it before each shot, but it cannot switch it or read it now. ")
            + "No shot starts until it reads off. Check the waste valve and its switch, or change the waste "
            f"valve rule in the room settings.\n\nDetail: {why}.",
            room=room,
        )
        return why

    def _close_waste(self, room, zone):
        """Close for each shot: switch the waste valve OFF before anything opens, read back. False (and CS-316) when
        it will not read OFF: the shot does not start. Never opened again by the controller."""
        rule = self._waste_rule(room)
        if rule == "Off":
            return True
        if rule != WASTE_CLOSE:
            return self._waste_hold(room) is None if rule == WASTE_CHECK else False
        waste = room.waste
        if hw_get(waste)[0] == "off":
            return True
        hw_call(waste, False)
        if self._confirm_switches((waste,), "off"):
            log(f"[{room.slug}] Z{zone} waste valve {waste} closed for the shot")
            return True
        self._alert(
            f"waste_{room.slug}",
            "CS-316",
            "the waste valve is not closed, no shots",
            "The controller set the waste valve to off before a shot, but it did not read off. The shot did not "
            "start, so no feed went to waste. Check the waste valve and its switch."
            f"\n\nDetail: waste valve {waste} still reads {hw_get(waste)[0]}.",
            room=room,
            zone=zone,
        )
        return False

    # ---------- alerts / notify ----------
    # ---------- CS-310: moisture rising with no water ----------
    # ---------- SF-08: the reservoir minimum, the plan-ahead refill and the overfill guard ----------
    # ---------- CS-209: no watering for a while ----------
    # ---------- CS-211: shots held for too long ----------
    # ---------- light dimming on dry substrate (dry_dim.py) ----------
    def _unreadable(self, entity, max_age_min=SENSOR_MAX_AGE_MIN):
        """Why `_read_sensor` found no usable moisture reading at `entity`, as (code, sentence).
        The same tests in the same order, on one more read of the entity."""
        lo, hi = UNITS["vwc"]["plausible"]
        value, v, unit, lu, taken, attrs = self._device(entity, "vwc")
        if v is None:
            return "CS-102", "The moisture entity of this zone is not in Home Assistant, so the controller has no reading to steer by."
        # The integration's zone reading names the probes it set aside for their unit (unit_set_aside).
        aside = (attrs or {}).get("unit_set_aside")
        if v in ("unknown", "unavailable", "") and isinstance(aside, dict) and aside:
            probes = ", ".join(f"{probe} (in '{unit or 'no unit'}')" for probe, unit in aside.items())
            return "CS-503", (
                f"The moisture probe {probes} of this zone reports in a unit that the controller cannot use as a "
                "moisture percentage. The controller sets the probe aside, and the zone has no reading to steer by."
            )
        if v in ("unknown", "unavailable", ""):
            return "CS-102", f"The moisture entity of this zone reads '{v or 'empty'}', so the controller has no reading to steer by."
        try:
            float(v)
        except (TypeError, ValueError):
            return "CS-102", f"The moisture entity of this zone reads '{v}'. This is not a number, so the controller has no reading to steer by."
        if taken == "refused" or (taken == "implausible" and str(unit or "").strip()):
            return "CS-503", (
                f"The moisture entity of this zone reads {v} in '{unit}'. The controller cannot use this as a "
                "moisture percentage, so it sets the probe aside."
            )
        if value is None or value < lo or value > hi:
            return "CS-103", f"The moisture entity of this zone reads {v}. A moisture reading must be {lo:g}–{hi:g}%, so the controller ignores it."
        f = value
        try:
            ts = datetime.fromisoformat(str(lu).replace("Z", "+00:00"))
            age_min = (datetime.now(timezone.utc) - ts).total_seconds() / 60.0
        except (ValueError, TypeError, OverflowError):
            ts = age_min = None
        if age_min is not None and age_min > max_age_min:
            age = f"{age_min:.0f} min" if age_min < 120 else f"{age_min / 60:.1f} h"
            return "CS-101", (
                f"The moisture reading of this zone stayed at {f:g}% for {age}. The controller cannot "
                "tell a good probe from a probe that stopped or came out of the cube."
            )
        if age_min is not None and age_min < -1.0:  # _read_sensor: age < -60 s
            return "CS-102", (
                f"The time of the moisture reading of this zone is {-age_min:.0f} min in the future, so "
                "the controller cannot trust it. The clocks of Home Assistant and the controller do not agree."
            )
        if age_min is None:
            return "CS-102", "The moisture entity of this zone has no valid time for its last reading, so the controller has no reading to steer by."
        return "CS-102", "The moisture entity of this zone had no usable reading a moment ago, so the controller had no reading to steer by."

    def _water_usage(self, room, zone, now):
        """Recorded controller delivery over this grow-day and the previous six.

        Buckets follow room lights-on, independently of phase/reset timing. Old counters
        are never reset here. Import only a dated, current grow-day counter; unknown
        legacy volume stays in daily_vol and is explicitly excluded from this window.
        Missing grow-days remain missing (not invented zeroes). The first observed day
        is partial; subsequent consecutive grow-days have full controller coverage.
        """
        st = room.state[zone]
        today = self._grow_day_start(room, now)
        cutoff = today - timedelta(days=6)
        history = st.get("water_history")
        changed = False
        if history is None:
            legacy = float(st.get("daily_vol") or 0.0)
            legacy = legacy if math.isfinite(legacy) and legacy >= 0 else 0.0
            dated = st.get("last_daily_reset") == today
            history = [{"grow_day": today.isoformat(), "litres": legacy if dated else 0.0,
                        "complete": False}]
            st["water_history_legacy_excluded_l"] = 0.0 if dated else legacy
            changed = True
        history = [item for item in history if cutoff.isoformat() <= item["grow_day"] <= today.isoformat()]
        if history != st.get("water_history"):
            changed = True
        current = next((item for item in history if item["grow_day"] == today.isoformat()), None)
        if current is None:
            consecutive = any(item["grow_day"] == (today - timedelta(days=1)).isoformat()
                              for item in history)
            current = {"grow_day": today.isoformat(), "litres": 0.0, "complete": consecutive}
            history.append(current)
            changed = True
        st["water_history"] = history[-7:]
        if changed:
            self._save_state()
        complete_days = sum(item["complete"] for item in history)
        attrs = {
            "window_start_grow_day": cutoff.isoformat(),
            "window_end_grow_day": today.isoformat(),
            "observed_grow_days": len(history),
            "complete_grow_days": complete_days,
            "history_complete": complete_days == 7,
            "coverage": "complete" if complete_days == 7 else "partial_history",
            "legacy_volume_excluded_l": st.get("water_history_legacy_excluded_l", 0.0),
            "measurement": "estimated controller delivery; current grow-day to date",
        }
        return round(sum(item["litres"] for item in history), 2), attrs

    def _advance_shot_counters(self, room, zone, size_pct, *, delivered_l=None, steering=True, learn=True):
        """A delivered shot's water, counted. A test shot (steering False) is water like any other, but
        not one of the day's shots: it is not a ramp shot, and nothing learns from it. A timer shot (learn False) is
        one of the day's shots, but the Auto setpoints learner never reads it: a timer's water must not steer the
        engine's setpoints. An engine shot still settling is settled on the reading before the timer water."""
        st = room.state[zone]
        now = datetime.now()
        self._water_usage(room, zone, now)
        if delivered_l is None:
            delivered_l = size_pct / 100.0 * self._substrate_l(room, zone)
        day = self._grow_day_start(room, now).isoformat()
        for item in st["water_history"]:
            if item["grow_day"] == day:
                item["litres"] += delivered_l
                break
        if steering:
            if not isinstance(st.get("learn"), dict):
                st["learn"] = auto_setpoints.fresh()
            if learn:
                auto_setpoints.shot(st["learn"], st.get("phase"), size_pct, st.get("last_vwc"), now.timestamp())
            else:
                auto_setpoints.settle(st["learn"], st.get("last_vwc"))
            first = st.get("phase") == "P1" and st["shots"] == 0
            try:  # the day's first shot closes the night: the VWC it started from is what the zone landed on
                record = zone_history.shot(st, vwc_before=st.get("last_vwc"), now=now, day=day, first=first)
                if record is not None:
                    words = zone_history.night_words(record)
                    tag = "" if room.prefix == "" else f"{room.slug} "
                    self._activity.insert(0, f"{now.strftime('%H:%M')} {tag}Z{zone} {words}"[:120])
                    log(f"[{room.slug}] Z{zone} {words}")
            except Exception as e:  # a record is never worth a delivered shot the counters miss
                log("zone history error", room.slug, zone, e)
            if st.get("phase") == "P1":  # the P1 rule (core.decide): did this shot raise the peak?
                # the ramp shots in a row before this one that did not rise, as this pass's decision counted them
                flat = room.__dict__.get("_p1_stall_now", {}).get(zone, 0)
                st["p1_flat"] = 0 if st.get("p1_reached") else int(flat)
                st["p1_peak_before"] = st.get("peak")
                st["p1_settled_before"] = self._settled_vwc(st)
                gain = st["learn"].get("gain")
                st["p1_expected_rise"] = round(gain * size_pct, 2) if gain and size_pct > 0 else None
                if st.get("p1_reached"):
                    st["p1_extra"] = int(st.get("p1_extra") or 0) + 1
            st["shots"] += 1
        st["last_shot"] = now
        st["last_shot_is_anchor"] = False  # water was delivered: this one is an irrigation
        st["daily_vol"] += delivered_l
        try:  # the plan follows the probe only on a grow-day whose water raised the reading (plan_follow.watered)
            plan_follow.watered(st.setdefault("plan_follow", plan_follow.fresh()), (st.get("fc_follow") or {}).get("peak"))
        except Exception as e:  # a record is never worth a delivered shot the counters miss
            log("plan follow record error", room.slug, zone, e)
        if room.tank.get("distance"):  # what the tank gave, for the level's drawdown check
            tank_level.drawn(room.tank_drawdown, delivered_l)
        elif not room.tank:  # no level mapped: the estimate counts it (only once a fill has been seen)
            safety_ops.tank_used(room.tank_estimate, delivered_l)
        self._save_state()
        if room.__dict__.get("_runoff_mode", "off") != "off":
            runoff_balance.add_shot(room._runoff, now.timestamp(), delivered_l)  # the sump balance's feed
        if room.__dict__.get("_shot_check", "off") != "off":
            shot_audit.counted(room, zone, delivered_l)  # the shot table's record (shot_audit.py)
        if getattr(self, "jev", None) is not None:
            try:  # the shot, for the AI assistant's Shot and Probe judges to read its answer later
                brain_bridge.shot_counted(room, zone, delivered_l)
            except Exception as e:
                log("brain shot record error", room.slug, zone, e)

    def _record_phase(self, room, zone, st, was, new, now, how, snap=None, p=None):
        """Keep the zone's history on a phase change by anyone (the engine, a AI assistant judge, the operator's Set Phase):
        P1 handing over to P2 is the day's plateau. A history error never stops the phase change.
        With the pass's snapshot and params, a ramp handed over while it stalls under its target (core.p1_stall)
        re-waters under what it reached for the rest of the grow-day."""
        if new == "P1":  # the P1 rule (core.decide) starts again
            st["p1_reached"], st["p1_peak_before"], st["p1_extra"] = False, None, 0
            st["p1_settled_before"], st["p1_expected_rise"], st["p1_flat"] = None, None, 0
        if new == "P0":
            st["p1_stall"] = None
        if new in ("P0", "P3"):
            st["ec_flushing"] = False  # an EC flush episode ends at lights-off and never carries into a new day
        if (was == "P1" and new == "P2" and snap is not None and p is not None and not snap.backed_up
                and not snap.p1_probe_suspect and snap.vwc < min(p.p1_target, p.field_capacity)
                and p.p1_stall_shots > 0 and p1_stall(snap, p) >= p.p1_stall_shots):
            at = max(snap.vwc_settled, snap.p1_settled_before_shot)
            rewater = p1_stall_rewater(at, p.p2_threshold, p.p1_stall_band)
            st["p1_stall"] = {"day": self._grow_day_start(room, now).isoformat(), "at": round(at, 2),
                              "rewater": rewater}
            words = (f"P1 stalled at {at:.1f}% ({p1_stall(snap, p)} shots did not raise moisture): re-water "
                     f"{rewater:g}% for the rest of the grow-day, not {p.p2_threshold:g}%")
            log(f"[{room.slug}] Z{zone} {words}")
            tag = "" if room.prefix == "" else f"{room.slug} "
            self._activity.insert(0, f"{now.strftime('%H:%M')} {tag}Z{zone} {words}"[:120])
        self._journal(room.prefix, "phase.changed", zone=zone, actor="manual" if how == "set by hand" else "engine",
                      data={"from": was, "to": new, "how": how})
        try:
            entry = zone_history.phase_changed(st, was, new, day=self._grow_day_start(room, now).isoformat(), how=how)
            if entry is not None:
                log(f"[{room.slug}] Z{zone} plateau {entry['value']:.2f} after {entry['shots']} shots: {entry['how']}")
        except Exception as e:
            log("zone history error", room.slug, zone, e)

    # ---------- hardware (sync; this process does one thing) ----------
    # ---------- CS-319: water through a meter with no shot in flight (alert only) ----------
    @staticmethod
    def _step_ec_offset(cur, ec_smooth, ec_target_p2, base):
        if ec_target_p2 <= 0:
            return cur
        if ec_smooth < ec_target_p2 * 0.90:
            target = -1.0
        elif ec_smooth > ec_target_p2 * 1.10:
            target = 1.0
        else:
            target = 0.0
        step = max(-1.0, min(1.0, target - cur))
        return max(-0.20 * base, min(0.20 * base, cur + step))

    def _minutes_since_shot(self, st, now):
        ls = st.get("last_shot")
        return (now - ls).total_seconds() / 60.0 if ls else 1e9

    # ---- shot sizing from LIVE config (not a hardcoded option) — a shot is size% of substrate volume ----
    def _test_shot(self, room, zone, now):
        """A new press of the zone's Test Shot button: this pass's decision for the zone, a TEST_SHOT_S
        shot sized from its flow, or None. It then goes through every gate a shot does but a held plan
        (PLAN_HOLD_EXEMPT). The first state seen is a starting point, not a press: it may be from
        before this controller started."""
        pressed = ha_get(f"button.crop_steering_{room.prefix}zone_{zone}_test_shot")[0]
        if pressed in (None, "", "unavailable") or pressed == room._test_seen.get(zone):
            return None
        first = zone not in room._test_seen
        room._test_seen[zone] = pressed
        if first or pressed == "unknown":
            return None
        at = _aware(pressed)
        if at is None or abs((now.astimezone() - at).total_seconds()) > TEST_REQUEST_S:
            log(f"[{room.slug}] Z{zone} Test Shot pressed at {pressed[:16]} was not acted on: too long ago")
            return None
        flow, substrate = self._zone_flow_lps(room, zone), self._substrate_l(room, zone)
        sized = math.isfinite(flow) and flow > 0 and math.isfinite(substrate) and substrate > 0
        # The zone's Manual shot length, when its number can be read (an integration before it has none):
        # TEST_SHOT_S otherwise. _act_zone still cuts it to the room's longest shot and the day's budget left.
        asked = self._num_or_none(f"number.crop_steering_{room.prefix}zone_{zone}_manual_shot_seconds")
        seconds = int(asked) if asked is not None and math.isfinite(asked) and asked >= MIN_SHOT_S else TEST_SHOT_S
        # Unsized, _act_zone says why (CS-204) and runs nothing.
        size = seconds * flow / substrate * 100.0 if sized else 0.0
        reason = Reason(f"TEST shot {seconds} s (asked for)", "test_shot")
        reason.seconds = seconds
        if seconds != TEST_SHOT_S:
            log(f"[{room.slug}] Z{zone} MANUAL shot {seconds} s (asked for)")
        return True, size, reason

    def _substrate_l(self, room, zone):
        """ZONE-TOTAL substrate (L) = per-plant block x plant_count. The substrate_volume entity is the
        PER-PLANT block size (e.g. 6 L); flow_lps is zone-total (plant_count x drippers x L/hr), so the
        duration + daily-volume math need zone-total substrate or shots come out plant_count-times short
        (the machine-gun: per-plant 6 L / zone flow -> ~36x too short, VWC never rises).
        """
        per_plant = self._zone_num(room, zone, "substrate_volume", self.substrate_l)
        pc = self._zone_num(room, zone, "plant_count", FALLBACK["plant_count"])
        return per_plant * pc if pc > 0 else per_plant

    def _zone_flow_lps(self, room, zone):
        """Real zone delivery rate (L/s) = plants x drippers/plant x dripper L/hr / 3600.
        plant_count CANCELS against the zone-total substrate in the duration math, so default it
        to 1 here — that way the dripper flow rate + drippers/plant ALWAYS drive shot length even
        when plant_count hasn't been set. Only fall back to the option if drippers/flow are unset.
        """
        # Missing legacy sizing can use the option, but explicit invalid sizing
        # must hold rather than silently substituting a different delivery rate.
        for suffix in ("plant_count", "drippers_per_plant", "dripper_flow_rate"):
            for scope in (f"zone_{zone}_", ""):
                value = self._num_or_none(
                    f"number.crop_steering_{room.prefix}{scope}{suffix}"
                )
                if value is not None:
                    if not math.isfinite(value) or value <= 0:
                        return 0.0
                    break
        pc = self._zone_num(room, zone, "plant_count", FALLBACK["plant_count"])
        pc = pc if (math.isfinite(pc) and pc > 0) else 1
        dpp = self._zone_num(room, zone, "drippers_per_plant", FALLBACK["drippers_per_plant"])
        fr = self._zone_num(
            room,
            zone,
            "dripper_flow_rate",
            self._num(f"number.crop_steering_{room.prefix}dripper_flow_rate", 0),
        )  # L/hr per dripper; preserve the legacy global fallback.
        if dpp > 0 and fr > 0:
            return pc * dpp * fr / 3600.0
        return self.flow_lps

    def _budget_spent(self, room, zone, p, st):
        """Less of the zone's daily budget is left than the shortest shot (MIN_SHOT_S at its flow)."""
        left = p.max_daily_volume - float(st.get("daily_vol") or 0.0)
        flow = self._zone_flow_lps(room, zone)
        return math.isfinite(flow) and flow > 0 and left < MIN_SHOT_S * flow

    def _act_zone(self, room, zone, p, snap, decision, block, lights_on, now):
        st = room.state[zone]
        # _blocked_by's (guard, why, code) of `block`, as _loop_room kept it this pass (taken now, never kept longer)
        held_by = room.__dict__.get("_held_by", {}).pop(zone, None)
        # when this pass decided to fire, as _pump_line kept it (a zone that waits its turn at the pump journals its
        # real pump_wait_s); with no supply saved, now (taken now, never kept longer)
        requested_at = room.__dict__.get("_requested_at", {}).pop(zone, None)
        fire, size, reason = decision
        if (
            snap is not None
            and fire
            and block
            and lights_on
            and p.watchdog_hours > 0
            and snap.minutes_since_shot > p.watchdog_hours * 60
            and snap.vwc < p.p2_threshold
        ):
            self._alert(
                f"wd_{room.slug}_z{zone}",
                "CS-207",
                "URGENT, the zone is dry and gets no shots",
                f"This zone is dry (VWC {snap.vwc:.0f}%, below its re-water point of {p.p2_threshold:.0f}%) and "
                + (
                    "the controller has not watered it"
                    if snap.minutes_since_shot > 1e8
                    else f"has had no shot for {snap.minutes_since_shot/60.0:.1f} h"
                )
                + ". Something blocks each shot. If you set it to off on purpose, this alert tells you "
                f"that the plants become dry.\n\nBlocked by: {block}",
                room=room,
                zone=zone,
            )
        test = getattr(reason, "kind", None) == "test_shot"
        actor = shot_actor(reason)  # a test shot is the operator's, a program's slot the timer's
        if fire and block:
            log(
                f"[{room.slug}] Z{zone} {st['phase']} BLOCKED ({block}): would {reason}"
            )
            guard, _why, code = held_by or (None, None, None)
            self._journal_held(room, zone, block, guard=guard and guard.guard, code=code, now=now, would=reason,
                               actor=actor, program_id=getattr(reason, "program_id", None))
        elif fire:
            requested_at = requested_at or datetime.now().astimezone()  # this pass decided to fire
            # Sized: guards.SIZED, in order (its size, its longest shot, the day's budget left, which may clip it).
            ctx = {"reason": reason, "size": size, "test": test, "p": p, "st": st, "snap": snap}
            hit = guards.first(self, guards.SIZED, room, zone, ctx)
            if hit:
                g, held, code = hit
                self._journal_held(room, zone, held, guard=g.guard, code=code, now=now, would=reason, actor=actor,
                                   program_id=getattr(reason, "program_id", None))
                return (False, 0.0, held) if g.reports else None
            flow, raw_dur, max_dur, size, dur = ctx["flow"], ctx["raw_dur"], ctx["max_dur"], ctx["size"], ctx["dur"]
            what, why = log_words.shot(reason)
            log(f"[{room.slug}] Z{zone} {st['phase']} FIRE {size}% ~{dur}s — {what}: {why}")
            # Count configured flow x actual runtime, including caps, truncation,
            # the minimum duration and partial aborts. Preserve this flow snapshot
            # so later sizing edits cannot change an already delivered volume.
            rescue = getattr(reason, "kind", None) in safety_ops.RESCUE_KINDS and self._rescue_watch_on(room)
            if rescue and snap is not None:  # the last rescue, judged before this one changes the moisture
                self._rescue_judged(room, zone, safety_ops.rescue_judge(st, snap.vwc, now, early=True))
            was = st.get("last_shot")
            # what shot.started journals of this pass's decision (_execute_shot takes it before anything opens)
            room.__dict__.setdefault("_shot_intent", {})[zone] = {"snap": snap, "kind": getattr(reason, "kind", None)}
            self._execute_shot(room, zone, dur, size, flow_lps=flow,
                               plan_exempt=getattr(reason, "kind", None) in PLAN_HOLD_EXEMPT, steering=not test,
                               actor=actor, program_id=getattr(reason, "program_id", None),
                               reason_text=f"{what}: {why}", requested_at=requested_at)
            if rescue and snap is not None and st.get("last_shot") is not was:
                safety_ops.rescue_fired(st, snap.vwc, now)
                self._save_state()
            if st.get("last_shot") is not was:  # the kind of the zone's last delivered shot (blind copy gate)
                room.__dict__.setdefault("_last_shot_kind", {})[zone] = getattr(reason, "kind", None)
            # A test or manual shot cut to the longest shot is not one of CS-312's run (it resets it, as before).
            self._count_capped(room, zone, raw_dur > max_dur and not test)
        else:
            if "BLOCK" in reason and (
                getattr(reason, "kind", None) == "block_daily_cap" or "daily-cap" in reason
            ):
                self._alert_daily_cap(room, zone, st, snap is None, reason)
            elif "BLOCK" in reason:
                self._alert(
                    f"block_{room.slug}_z{zone}",
                    "CS-206",
                    "zone EC too high, no shots",
                    "The EC of this zone is above its maximum EC. A flush cannot decrease it now, because "
                    "the feed EC is not lower than the EC of the zone, or the cube is at field capacity. "
                    "So the controller holds the zone. No shot runs, including the rescue shot and the "
                    "watchdog shot. The hold stops when a flush can help. CAUTION: Check the feed EC and "
                    "the EC probe now. The plants can become too dry before the hold stops."
                    f"\n\nDetail ({st['phase']}): {reason}",
                    room=room,
                    zone=zone,
                )
            # A gate that is closed is said out loud in every phase: overnight nothing is due, and a
            # room blocked since a restart used to look exactly like a healthy one until lights-on.
            log(f"[{room.slug}] Z{zone} {st['phase']} hold — {log_words.hold(reason) or 'nothing due'}"
                + (f" [blocked: {block}]" if block else ""))

    # ---------- CS-315: rescue shots that do not raise the moisture (alert only) ----------
    def _rescue_watch_on(self, room):
        """The room's select rescue_miss_action reads Alert. Off (or unreadable): nothing is counted, as before."""
        return ha_get(f"select.crop_steering_{room.prefix}rescue_miss_action")[0] == "Alert"

    def _watch_rescues(self, room, zone, snap, now):
        """Judge the zone's last rescue once it has settled (safety_ops.rescue_judge). Never holds water."""
        st = room.state[zone]
        if not self._rescue_watch_on(room):
            st["rescue_check"] = None
            return
        if st.get("rescue_check"):
            self._rescue_judged(room, zone, safety_ops.rescue_judge(st, snap.vwc, now))

    def _rescue_judged(self, room, zone, missed):
        """After a rescue was judged: CS-315 at the room's Rescue misses before alert in a row, down at the next rise."""
        if missed is None:
            return
        self._save_state()
        st, key = room.state[zone], f"rescue_miss_{room.slug}_z{zone}"
        if not missed:
            self._dismiss(key)
            return
        limit = self._num(f"number.crop_steering_{room.prefix}rescue_miss_count", safety_ops.RESCUE_MISS_DEFAULT)
        misses = int(st.get("rescue_misses") or 0)
        log(f"[{room.slug}] Z{zone} rescue shot not absorbed: moisture rose less than "
            f"{safety_ops.RESCUE_MIN_RISE:g} points ({misses} in a row)")
        if misses >= max(1, int(limit)):
            self._alert(
                key,
                "CS-315",
                "rescue shots do not raise the moisture",
                f"The last {misses} rescue shots of this zone did not raise its moisture. Possible causes are a "
                "blocked dripper or line, a valve that does not open, or a probe that is out of the substrate. The "
                "controller continues the rescue shots; this alert does not stop any water. CAUTION: Go to the zone "
                "now. Check the drippers, the valve and the probe. A blocked line keeps the plants dry, and a line "
                "that leaks puts the water on the floor.",
                room=room,
                zone=zone,
            )

    # ---------- CS-317: the feed pump runs with every valve shut (dead-head, alert only) ----------
    # ---------- CS-905: the tank level estimated from the water the shots used (alert only) ----------
    # ---------- CS-312: the max-run latch ----------
    def _shot_sizing(self, room, zone):
        """guards.SIZED "sizing": -> (flow, substrate, why the shot cannot be sized or None). CS-204 when it cannot."""
        flow = self._zone_flow_lps(room, zone)
        substrate = self._substrate_l(room, zone)
        if not (
            math.isfinite(flow)
            and flow > 0
            and math.isfinite(substrate)
            and substrate > 0
        ):
            self._alert(
                f"sizing_{room.slug}_z{zone}",
                "CS-204",
                "shot size cannot be calculated, no shots",
                "To calculate a shot, the controller needs the substrate volume (litres for each plant), "
                "the plant count, the drippers for each plant and the dripper flow of this zone. One of "
                "these is missing, zero or not readable. Set them in Rooms & setup.",
                room=room,
                zone=zone,
            )
            return flow, substrate, "shot size cannot be calculated"
        return flow, substrate, None

    def loop_once(self, now):
        if self._busy:
            return
        self._notify_config(refresh=True)  # who gets pushes, read here so an alert never waits on it
        # Hardware recovery & inflight reconciliation always read live HA state before any pass cache.
        self._recover_hardware_faults()
        self._reconcile_inflight()
        # Single /api/states snapshot per pass eliminates O(rooms * zones) sequential GETs.
        # Only activate when ha_get/ha_get_status/ha_get_all have not been monkeypatched by tests.
        if (
            ha_get is _REAL_HA_GET
            and ha_get_status is _REAL_HA_GET_STATUS
            and ha_get_all is _REAL_HA_GET_ALL
            and ha_pass_cache.get_active() is None
        ):
            rows, served_at = _ha_get_all_with_meta()
            if rows is not None:
                with ha_pass_cache.open_pass(rows, served_at=served_at, complete=True):
                    self._loop_once_body(now)
                return
        self._loop_once_body(now)

    def _loop_once_body(self, now):
        self._defaulted_this_loop = set()
        if (
            getattr(self, "_default_provisional", False)
            or (now - self._last_discovery).total_seconds() >= self.rediscover_seconds
        ):
            try:
                self._rediscover(now)
            except Exception as e:
                log("rediscover error", e)
        self._supply = self._read_supply()
        try:  # CS-319 only ever tells: read before any room waters, so no shot's water is in it
            self._watch_meters()
        except Exception as e:
            log("flow meter watch error", e)
        all_pub = {}
        self._calibrating_pass = {}  # the gate's read of dosing_config `calibrating`, once a pass (_calibrating_entry)
        for room in self.rooms:
            try:  # one room's error never stops the rooms after it, nor the steps after the rooms
                self._guard_read(room)  # before this pass writes the room's heartbeat
                self._refresh_lights(room)
                pub = self._loop_room(room, now)
                self._publish_status(room, pub, now)
                all_pub[room.slug] = pub
                if f"room_error_{room.slug}" in self._alerted:  # its pass ran again: CS-212 is over
                    ha_call("persistent_notification", "dismiss", notification_id=f"f2_room_error_{room.slug}")
                    del self._alerted[f"room_error_{room.slug}"]
            except Exception as e:  # only Exception: a stop (SystemExit, KeyboardInterrupt) still stops
                self._room_error(room, now, e)
                self._clear_queue(room)
        self._calibrating_pass = None
        for room in self.rooms:  # after the pass's last pump closed (R5): "idle" where one is owed
            self._say_inflight(room)
        self._check_defaulted_setpoints()
        self._maybe_notify(all_pub, now)
        self._send_events()
        self._journal_backfill()  # after the pass, never before a shot
        self._journal_recovered()
        self._flush_journal()

    # ---------- Watering by: each zone's irrigation_mode, its timer program and the timeline's skips ----------
    # ---------------------------------------------------------------- two controllers on one room
    # ---------- plan adherence (plan_adherence.py): is the room running its grow plan? ----------
    PLAN_FETCH_H = 6.0  # the plan itself is fetched again at least this often while it exists
    PLAN_NATIVES_MIN = 15.0  # the numbers a running plan controls are read this often (an edit by hand)

    def _loop_room(self, room, now):
        """One room's full control pass: snapshot -> decide -> act -> build the publish dict.
        Reads/writes only this room's prefixed entities + its own state."""
        if getattr(self, "_unsaved_rooms", {}).get(room.slug):
            self._restore_unsaved_room(room)
        # The end of the room's last decided pass (in memory: _apply_modes puts it back). A room not decided this pass
        # (off, held) owes no timer slot from it, as after a restart.
        timer_since = self.__dict__.setdefault("_timer_last_pass", {}).pop(room.slug, None)
        try:
            import prompt_runtime
            prompt_runtime.sync(self, room, ha_get, ha_call)
        except Exception as err:
            log("AI instructions synchronization unavailable", room.slug, type(err).__name__)
        if getattr(room, "setup_active", True) is False:
            self._idle_reset(room, now)
            return {}
        if self.duplicate_hold(room):
            self._hold_duplicate(room, now)
            return {}
        if f"duplicate_{room.slug}" in self._alerted:
            log(f"[{room.slug}] no other controller seen for {DUPLICATE_HOLD_S // 60} min: carrying on")
            ha_call("persistent_notification", "dismiss", notification_id=f"f2_duplicate_{room.slug}")
            del self._alerted[f"duplicate_{room.slug}"]
        room._settings_missing = set()  # what this pass could not read (_zone_num)
        active, was = self._room_active(room), getattr(room, "_was_room_active", None)
        room._was_room_active = active
        if not active:
            if was is True:  # seen going off: how long it stays off decides what switching it on does
                room._off_since = datetime.now()
                self._save_state()
            if was is not False:
                self._room_switched_off(room)
            self._idle_reset(room, now)  # CS-209 runs only while the room is on
            try:  # a light dimmed on dry substrate is restored when the room goes off
                self._watch_dim(room, now, False, {}, off_why="the room was switched off")
            except Exception as e:
                log("dimming error", room.slug, e)
            self._publish_room_off(room, now)
            return {}  # no snapshot, no decision, no blind schedule, no alerts, no vitals line
        if was is False:
            self._room_switched_on(room)
        room._retired_off = self._carry_retired_switches(room)
        self._sensing_options(room)
        self._load_strategy_snapshot(room, now)
        # Only a newly computed batch can clear a prior preflight invalidation.
        room._strategy_batch_invalid = False
        lights_on = self._lights_on(room, now)
        was_off = not (
            room._was_lights_on if room._was_lights_on is not None else lights_on
        )
        lights_just_on = lights_on and was_off
        lights_just_off = room._was_lights_on is True and not lights_on
        if lights_just_on and getattr(self, "jev", None) is not None:
            try:  # the brain's budget window and the Setpoints judge's levers, before any zone is judged
                brain_bridge.lights_on(self, room, now)
            except Exception as e:
                log("brain lights-on error", room.slug, e)
        self._watch_feed_known(room)
        snaps, decisions, healthy, blind, params = {}, {}, [], [], {}
        room._room_reading = self._room_average(room)
        for zone in room.zones:
            st = room.state[zone]
            self._apply_phase_request(room, zone, st, now)
            self._water_usage(room, zone, now)
            if self._starts_day(room, st, now, lights_on, lights_just_on):
                # This tick starts the zone's day: yesterday's EC steer must not shape it. The P0 reset
                # below clears it as well, but only after decide() has read the P2 threshold (its P0
                # bypass test) with yesterday's offset baked in.
                st["ec_offset"], st["last_ec_steer"] = 0.0, None
            snap, p = self._snapshot(room, zone, now, lights_on, lights_just_on)
            params[zone] = p
            self._observe_grow_day(room, zone, st, snap, now)
            if lights_just_off or lights_just_on:  # the night's two readings (zone_history), kept across a restart
                try:
                    vwc = snap.vwc if snap is not None else None
                    if lights_just_off:
                        zone_history.lights_off(st, vwc, now, self._grow_day_start(room, now).isoformat())
                    else:
                        zone_history.lights_on(st, vwc, now)
                    self._save_state()
                except Exception as e:  # a record never stops the room being decided and watered
                    log("zone history error", room.slug, zone, e)
            jev_dirs = {}
            distrusted = room.__dict__.setdefault("_jev_distrusted", {})
            distrusted.pop(zone, None)
            if snap is not None and getattr(self, "jev", None) is not None:
                try:  # the AI assistant's judges (docs/AI_ASSISTANT.md): whatever goes wrong here, the base engine decides
                    jev_dirs = brain_bridge.tick(self, room, zone, snap, p, now, lights_on)
                    if "distrust" in jev_dirs:
                        distrusted[zone] = jev_dirs["distrust"].why  # the zone takes the dead-probe path
                        snap = None
                    elif "advance" in jev_dirs:
                        snap = brain_bridge.advance(self, room, zone, snap, jev_dirs["advance"], now, p)
                except Exception as e:
                    log("brain error", room.slug, zone, e)
                    jev_dirs = {}
            if snap is None:
                plan_follow.blind(st.setdefault("plan_follow", plan_follow.fresh()))
                room._blind_since.setdefault(zone, now)
                blind.append((zone, p))
                continue
            room._blind_since.pop(zone, None)
            snaps[zone] = snap
            own = self._own_probe(room, zone, snap)  # the zone's own probe; `snap` unless on the room average
            self._sensing_tick(room, zone, own or snap, lights_on, now)
            if st["phase"] == "P1" and snap.vwc >= min(p.p1_target, p.field_capacity):
                st["p1_reached"] = True  # the P1 rule (core.decide): the target has been read this P1
            try:  # CS-310: never pour the daily minimum, or an EC flush, into a table that isn't draining
                if own is not None and self._watch_backup(room, zone, own, now):
                    p = params[zone] = dataclasses.replace(p, min_daily_volume=0.0)
                    snap = snaps[zone] = dataclasses.replace(snap, backed_up=True)
            except Exception as e:
                log("backup watch error", room.slug, zone, e)
            # the P1 stall exit (core.p1_stall): this pass's count, for the shot it may fire, and the day's re-water
            room.__dict__.setdefault("_p1_stall_now", {})[zone] = p1_stall(snap, p) if st["phase"] == "P1" else 0
            stall = self._p1_stall_today(room, st, now)
            if stall is not None and st["phase"] in ("P2", "P3") and stall["rewater"] < p.p2_threshold:
                p = params[zone] = dataclasses.replace(p, p2_threshold=stall["rewater"])
            self._count_peak(st, snap)
            plan_follow.reading(st.setdefault("plan_follow", plan_follow.fresh()), snap.vwc, now.timestamp(), st["phase"])
            try:  # the plan follows the probe: once a grow-day after the ramp, never a reason to water or not
                self._plan_follow(room, zone, st, now)
            except Exception as e:
                log("plan follow error", room.slug, zone, e)
            try:  # CS-315 only ever tells — use own probe in room-average mode so a dry zone isn't masked
                self._watch_rescues(room, zone, own or snap, now)
            except Exception as e:
                log("rescue watch error", room.slug, zone, e)
            if snap.ec is None:
                self._alert(
                    f"ec_unknown_{room.slug}_z{zone}",
                    "CS-104",
                    "zone EC not available",
                    "This zone has no usable EC reading. The EC entity is missing, unavailable or out of "
                    "range, or it has not changed for 20 min. The shots continue on the moisture reading "
                    "only. The controller cannot check or flush salt that builds up."

                    f"\n\nSensor: {self._fused_id(room.prefix, 'ec', zone, room.zones[zone].get('ec'))}",
                    room=room,
                    entity_id=self._fused_id(room.prefix, "ec", zone, room.zones[zone].get("ec")),
                    zone=zone,
                )
            healthy.append((zone, p.p1_target))
            new_phase, new_thr, fire, size, reason = decide(snap, p)
            if fire and not getattr(reason, "cap_exempt", False) and self._budget_spent(room, zone, p, st):
                # Less of the daily budget is left than the shortest shot: decide again as the engine
                # does with the budget spent (the watchdog rescue, P1 completing at its ceiling) instead
                # of firing a shot _act_zone could only refuse.
                snap = snaps[zone] = dataclasses.replace(snap, daily_vol=max(snap.daily_vol, p.max_daily_volume))
                new_phase, new_thr, fire, size, reason = decide(snap, p)
            self._flush_episode(room, zone, st, snap, p, fire, reason)
            shown = snap  # what waiting_for reads: the snapshot, in the phase the zone is now in
            if new_phase != st["phase"]:
                log(f"[{room.slug}] Z{zone} {st['phase']} -> {new_phase}: {log_words.transition(reason)}")
                # decide()'s reason leads with why the phase moved ("lights-off -> P3 | ..."): the push says it.
                self._change_phase(room, zone, st, new_phase, str(reason).split(" | ")[0], now, p, snap)
                # The snapshot was taken in the old phase: what the new one starts from.
                shown = dataclasses.replace(
                    snap, phase=new_phase, phase_minutes=0.0,
                    **({"peak_vwc": snap.vwc} if new_phase == "P0" else {}),
                    **({"shot_count": 0} if new_phase == "P1" else {}),
                )
            self._publish_waiting_for(room, zone, shown, p, now, gates=self._gates(room, zone, reason))
            # The EC steer runs on ec_smooth, which only settled readings feed (see _settled_ec).
            if (snap.ec is not None and snap.ec_smooth is not None and p.stacking_on
                    and st["phase"] == "P2" and p.ec_target_p2 > 0):
                base = self._zone_num(room, zone, "p2_vwc_threshold", FALLBACK["p2_vwc_threshold"])
                les = st.get("last_ec_steer")
                # The AI assistant's Salt judge chooses how: steer (as always), hold the offset, or decay it toward 0.
                ec_mode = getattr(jev_dirs.get("ec_mode"), "value", "steer")
                if ec_mode != "steer" and (les is None or (now - les).total_seconds() >= 1800):
                    if ec_mode == "decay":
                        st["ec_offset"] = round(float(st.get("ec_offset", 0.0)) * 0.5, 2)
                    st["last_ec_steer"] = now
                    self._save_state()
                elif les is None or (now - les).total_seconds() >= 1800:
                    st["ec_offset"] = self._step_ec_offset(
                        float(st.get("ec_offset", 0.0)),
                        snap.ec_smooth,
                        p.ec_target_p2,
                        base,
                    )
                    st["last_ec_steer"] = now
                    self._save_state()
            # Vmax advisory: watch the P1 wet-up for the field-capacity ceiling.
            # Published as a sensor only — it does NOT change any irrigation decision.
            if st["phase"] == "P1":
                st["vmax_wetup"] = ((st.get("vmax_wetup") or []) + [snap.vwc])[-VMAX_SERIES_MAX:]
                v, c = detect_vmax(st["vmax_wetup"])
                if v is not None:
                    room._vmax[zone] = (v, c)
            decisions[zone] = (fire, size, reason)
            try:  # learning and setpoint upkeep must never be able to stop a zone being watered
                self._auto_tick(room, zone, snap, p, lights_on, now)
            except Exception as e:
                log("auto setpoints error", room.slug, zone, e)
        for zone, p in blind:
            st = room.state[zone]
            self._publish_waiting_for(room, zone, None, p, now, gates=self._gates(room, zone))  # no probe: nothing to compare
            # A dead probe must NOT freeze the daily cycle: still honour the time-based
            # phase forces (lights-off -> P3, P3 -> P0 at the new photoperiod). Only the
            # VWC-driven transitions are paused while blind.
            self._blind_time_transition(room, zone, now, lights_on, lights_just_on, p)
            out_min = (now - room._blind_since[zone]).total_seconds() / 60.0
            if out_min < BLIND_GRACE_MIN:
                # 25 Sep 2026: the probes read unknown for a minute, and a timer shot fired at once.
                decisions[zone] = (False, 0.0, Reason(
                    f"probe unreadable {out_min:.0f} min: waiting {BLIND_GRACE_MIN} min before watering "
                    "without it", "blind_wait"))
                continue
            # The minimum daily water due by now (decide()'s floor, paced by floor_share): no probe needed.
            floor_due = p.min_daily_volume * floor_share(SimpleNamespace(
                hours_since_lights_on=(24.0 - self._hours_to(now, room.lights_on_hour)) % 24.0,
                hours_to_lights_off=self._hours_to(now, room.lights_off_hour)), p)
            if healthy:
                sib = pick_sibling(p.p1_target, healthy)
                s_fire, s_size, s_reason = decisions[sib]
                rescue = getattr(s_reason, "kind", None) in PLAN_HOLD_EXEMPT
                mss = self._minutes_since_shot(st, now)
                floor_last = room.__dict__.get("_last_shot_kind", {}).get(zone) == "min_daily"
                if (s_fire and getattr(s_reason, "kind", None) == "min_daily" and p.min_daily_volume > 0
                        and st["daily_vol"] >= floor_due):
                    # 10 Nov 2026: a dry sibling catching up on its floor gave each copying zone the same water,
                    # so the zones never evened out. The sibling's floor shot is its own; this zone has its share.
                    decisions[zone] = (False, 0.0, Reason(
                        f"COPY Z{sib} skips its floor shot: this zone has {st['daily_vol']:.1f} of the "
                        f"{floor_due:.1f}L due", "blind_copy"))
                elif s_fire and not rescue and floor_last and mss < p.p2_min_interval_min:
                    # only after this zone's own floor shot (below): no routine copy lands minutes after it.
                    # Every other copy follows the sibling exactly, its ramp and EC shots included.
                    decisions[zone] = (False, 0.0, Reason(
                        f"COPY Z{sib} waits: last shot {mss:.0f}/{p.p2_min_interval_min:.0f} min ago", "blind_copy"))
                else:
                    decisions[zone] = (s_fire, s_size, Reason(f"COPY Z{sib} (VWC probe dead)",
                                                              "blind_copy_rescue" if rescue else "blind_copy"))
                plan = (
                    "Until the reading is normal again, this zone gets the same shots as "
                    f"{self._zone_title(room, sib)}, which has a good probe."
                )
            else:
                sib = None
                mss = self._minutes_since_shot(st, now)
                # Only in the day's watering phases: a timer cannot tell a P3 rescue from overwatering.
                decisions[zone] = (
                    lights_on and st["phase"] in ("P1", "P2") and mss >= self.blind_fallback_min,
                    p.p2_shot_size,
                    Reason("FALLBACK schedule (no live probe)", "blind_fallback"),
                )
                plan = (
                    "Until the reading is normal again, the zone gets a shot every "
                    f"{int(self.blind_fallback_min)} min in P1 and P2 while the lights and the kill switch are "
                    "on, inside its daily water limit. Phase changes that use the moisture reading wait for the probe."
                )
            # The minimum daily water needs no probe (decide()'s floor, paced by floor_share): a blind zone behind it
            # gets it too, with the lights on and past P0, when no other shot fires. Every shot counts toward it.
            # Never into a table that is not draining (CS-310), the zone's or, in copy mode, its sibling's.
            backed_up = getattr(room, "_backed_up", None) or {}
            if (not decisions[zone][0] and p.min_daily_volume > 0 and lights_on and st["phase"] != "P0"
                    and zone not in backed_up and sib not in backed_up
                    and st["daily_vol"] < floor_due and mss >= p.p2_min_interval_min):
                decisions[zone] = (True, p.p2_shot_size, Reason(
                    f"MIN-DAILY floor {st['daily_vol']:.1f}<{floor_due:.1f} of {p.min_daily_volume:.1f}L "
                    "(no live probe)", "min_daily"))
            if p.min_daily_volume > 0:
                plan += (f" With the lights on, after P0, it also gets its daily minimum of {p.min_daily_volume:g} L "
                         "in shots spread over the day.")
            # Re-alert each tick — _alert's 30-min debounce throttles it to a repeating
            # reminder so a dead probe can't sit unnoticed (the silent-freeze lesson). Why it
            # is unusable is read every tick, so a changed cause replaces the card's diagnosis.
            looking = self._fused_id(room.prefix, "vwc", zone, room.zones[zone].get("vwc"))
            set_aside = room.__dict__.get("_jev_distrusted", {}).get(zone)
            if set_aside:
                self._alert(
                    f"blind_{room.slug}_z{zone}",
                    "CS-704",
                    "the AI assistant set aside the probe of this zone",
                    "The AI assistant judged twice in sequence that the moisture probe of this zone does not "
                    f"follow the substrate ({set_aside}). The check of the controller agreed. {plan} The probe "
                    "counts again when the AI assistant judges that it follows the substrate. Check the "
                    "position and the wiring of the probe."
                    f"\n\nSensor: {looking}",
                    room=room,
                    entity_id=looking,
                    zone=zone,
                )
                room._blind_zones.add(zone)
                continue
            code, what = self._unreadable(looking)
            self._alert(
                f"blind_{room.slug}_z{zone}",
                code,
                _PROBE_ALERTS[code][0],
                f"{what} {plan} {_PROBE_ALERTS[code][1]}\n\nSensor: {looking}",
                room=room,
                entity_id=looking,
                zone=zone,
            )
            room._blind_zones.add(zone)
        room._blind_zones = {z for z in room._blind_zones if z not in snaps}
        self._apply_modes(room, decisions, now, timer_since)  # each zone's Watering by, its timer slots and skips
        for zone in room.zones:  # a test shot asked for takes the zone's turn this pass
            test = self._test_shot(room, zone, now)
            if test:
                slot = getattr(decisions.get(zone, (None, None, None))[2], "slot", None)
                if slot is not None:  # a timer slot it takes the turn from stays owed (_apply_modes)
                    room._timer_owed[zone] = slot
                decisions[zone] = test
        if room._beat is None or not room._beat[1]:
            self._report_before_acting(room, decisions, snaps, now)
        pub = {}
        line = self._pump_line(room, decisions)  # None with no supply saved: the zones in their order, as always
        for zone in line["visit"] if line else room.zones:
            if zone not in decisions:
                continue
            fire, size, reason = decisions[zone]
            # A dead probe cannot establish an emergency on THIS row. Copy/fallback
            # shots therefore keep its own budget, even when the sibling is flushing.
            if (
                zone not in snaps
                and fire
                and room.state[zone]["daily_vol"] >= params[zone].max_daily_volume
            ):
                fire, size = False, 0.0
                reason = (
                    f"BLOCK daily-cap {room.state[zone]['daily_vol']:.0f}/"
                    f"{params[zone].max_daily_volume:.0f}L (blind irrigation budget)"
                )
                decisions[zone] = (fire, size, reason)
            # A held plan is shown on every zone it holds: decide() no longer returns the steering shot it
            # would have stopped (ZoneSnapshot.steering_held), so the hold is said here instead.
            held_by = self._blocked_by(room, zone, reason) if fire else None
            block = ((held_by[1] if held_by else None) if fire
                     else strategy_block(getattr(room, "strategy_snapshot", None), zone))
            room.__dict__.setdefault("_held_by", {})[zone] = held_by  # for _act_zone's journal
            if line and fire and not block:  # its turn at the pump: journaled and shown, never held (R1)
                self._take_turn(room, zone, reason, line)
            own_snap = self._own_probe(room, zone, snaps.get(zone)) if zone in snaps else None
            if fire and not block and getattr(self, "jev", None) is not None and getattr(reason, "kind", None) != "test_shot":
                brain_bridge.shot_started(room, zone, own_snap or snaps.get(zone), getattr(reason, "kind", None))
            if fire and not block and room.__dict__.get("_shot_check", "off") != "off":
                shot_audit.started(room, zone, own_snap or snaps.get(zone), getattr(reason, "kind", None))
            fed_before = room.state[zone]["daily_vol"]
            shot_before = room.state[zone].get("last_shot")
            acted = self._act_zone(
                room,
                zone,
                params[zone],
                snaps.get(zone),
                decisions[zone],
                block,
                lights_on,
                now,
            )
            self._sweep_held(room, zone)
            if line:
                room.__dict__.get("_turn", {}).pop(zone, None)  # a turn its shot never took (held after it)
                ran = room.state[zone].get("last_shot") is not shot_before
                if ran:  # it watered: the next one waits on it
                    line["ran"].append((zone, line["demand"].get(zone)))
                self._turn_over(room, zone, line, ran)
            self._grow_day_shot(room, zone, getattr(reason, "kind", None), room.state[zone]["daily_vol"] - fed_before, now)
            if acted is not None:  # held back at the daily budget after all: publish what happened
                fire, size, reason = decisions[zone] = acted
            snap = snaps.get(zone)
            # Estimated hours to the next P2 top-up: time for VWC to dry from now down to the
            # (EC-adjusted) re-water threshold at the current dryback rate. Only meaningful in P2;
            # 0 = due now, None elsewhere. Drives the dashboard's "next" on the frequency card.
            pz = params[zone]
            zst = room.state[zone]
            rate = sensing.post_shot_rate(zst["win"], zst["last_shot"])
            next_h, next_reason = sensing.next_irrigation(
                zst["phase"], snap.vwc if snap else None, pz.p2_threshold,
                rate, zst["last_shot"] is not None and not zst.get("last_shot_is_anchor"),
            )
            pub[zone] = {
                "phase": room.state[zone]["phase"],
                "vwc": snap.vwc if snap else None,
                "ec": snap.ec if snap else None,
                "ec_settled": snap.ec_settled if snap else None,
                "fire": fire,
                "block": block,
                "reason": reason,
                "blind": snap is None,
                "p": params[zone],
                "vmax": room._vmax.get(zone),
                "next_h": next_h,
                "next_reason": next_reason,
                # the zone's live dryback (sensing.dryback): the numbers decide() used this pass
                "dryback": (snap.peak_vwc, snap.vwc, rate,
                            snap.minutes_since_shot) if snap else None,
            }
        if line:  # the pass's turns are over: nobody waits, the pump is idle
            self._line_done(room, line)
        self._flow_done(room)  # the shots' flow ratios and CS-318, after the last pump closed (R5)
        self._publish_projection(room, now)  # after the last pump closed (R5): it never delays a shot
        for z, why in cross_zone_outliers(snaps):
            self._alert(
                f"xzone_{room.slug}_{z}",
                "CS-501",
                "much less water than the other zones",
                "Today this zone got much less water than the other zones of the room. Possible causes "
                "are plants that drink less, a probe in a wetter spot, or a problem with a valve or a "
                f"dripper. The shots continue as usual.\n\nDetail: {why}",
                room=room,
                zone=z,
            )
        self._watch_probe_methods(room)
        try:  # CS-713 only ever tells: the plan's targets in force are the integration's, never this check's
            self._watch_plan(room, now, lights_on, params)
        except Exception as e:
            log("plan watch error", room.slug, e)
        if getattr(self, "jev", None) is not None:
            try:
                brain_bridge.siblings(self, room, snaps, params, now)
                brain_bridge.publish(self, room, now, ha_set)
            except Exception as e:
                log("brain publish error", room.slug, e)
        else:
            try:  # with no brain built, the brain panel still says why rules run
                brain_bridge.publish_rules(self, room, now, ha_set)
            except Exception as e:
                log("brain panel error", room.slug, e)
        try:  # Ask why: the grower's questions, answered on the room's brain_answers sensor
            brain_bridge.why_task(self, room, now, ha_get, ha_set, gates=lambda: self._why_gates(room, pub))
        except Exception as e:
            log("ask why error", room.slug, e)
        try:  # CS-209 only ever tells: it can never stop the room being watered
            self._watch_idle(room, now, lights_on, pub)
        except Exception as e:
            log("idle watch error", room.slug, e)
        try:  # CS-311 and CS-320 only ever tell, too
            self._watch_sump(room, now)
        except Exception as e:
            log("sump watch error", room.slug, e)
        try:  # CS-317 only ever tells, too
            self._watch_deadhead(room, now)
        except Exception as e:
            log("dead-head watch error", room.slug, e)
        try:  # the runoff estimator only ever tells (CS-314): no water is given or held from it
            self._watch_runoff(room, now)
        except Exception as e:
            log("runoff estimator error", room.slug, e)
        try:  # CS-211 only ever tells, too
            self._watch_held(room, now, pub)
        except Exception as e:
            log("held watch error", room.slug, e)
        try:  # opt-in: dims the room's light on dry substrate, and restores it (dry_dim.py)
            self._watch_dim(room, now, lights_on, snaps)
        except Exception as e:
            log("dimming error", room.slug, e)
        try:  # the tank level is read and published, and the plan-ahead refill asked for (CS-903)
            self._watch_tank(room)
        except Exception as e:
            log("tank level error", room.slug, e)
        self._send_grow_days(room, now)
        room._was_lights_on = lights_on
        return pub

    # ---------- read-only sensing: dryback, water and VPD, the shot table, the gate list ----------
    def _sensing_options(self, room):
        """This pass's choices for the read-only sensing (each off on a room that never chose): the Shot check
        select and the Water vs VPD switch, and with the switch on, the room's VPD now."""
        mode = ha_get(f"select.crop_steering_{room.prefix}shot_check")[0]
        room._shot_check = mode if mode in shot_audit.MODES else "off"
        room._water_vpd_on = self._on(f"switch.crop_steering_{room.prefix}water_vpd_insight", False)
        room._vpd_now = self._room_vpd(room) if room._water_vpd_on else None

    def _room_vpd(self, room):
        """The room's air VPD in kPa: its mapped VPD sensor, else worked out from its temperature and humidity
        sensors; None without them."""
        climate = getattr(room, "climate", None) or {}
        if climate.get("vpd_sensor"):
            v = sensing.number(ha_get(climate["vpd_sensor"])[0])
            return v if v is not None and 0 <= v <= 6 else None
        if climate.get("temperature_sensor") and climate.get("humidity_sensor"):
            t = self._read_sensor(climate["temperature_sensor"], "temperature", max_age_min=60)
            return sensing.vpd_from(t, sensing.number(ha_get(climate["humidity_sensor"])[0]))
        return None

    def _sensing_tick(self, room, zone, snap, lights_on, now):
        """A reading for the shot table, and the water-and-VPD record's sample. Never stops a zone being watered."""
        try:
            if room.__dict__.get("_shot_check", "off") != "off":
                shot_audit.reading(room, zone, now, snap.vwc, snap.ec)
            if room.__dict__.get("_water_vpd_on"):
                st = room.state[zone]
                closed = sensing.sample(st, day=self._grow_day_start(room, now).isoformat(), ts=now.timestamp(),
                                        lights_on=lights_on, rate=snap.dryback_rate,
                                        minutes_since_shot=snap.minutes_since_shot, vpd=room._vpd_now)
                if closed is not None:
                    litres = next((i["litres"] for i in st.get("water_history") or []
                                   if i.get("grow_day") == closed["date"]), None)
                    sensing.keep(st, closed, litres, self._zone_num(room, zone, "plant_count", FALLBACK["plant_count"]))
                    self._save_state()
        except Exception as e:
            log("sensing error", room.slug, zone, e)

    def _gates(self, room, zone, reason=None):
        """Every pre-shot gate of the zone with pass or hold (gate_report.py), or None when it cannot be read."""
        try:
            return gate_report.report(self, room, zone, reason)
        except Exception as e:
            log("gate report error", room.slug, zone, e)
            return None

    def _publish_sensing(self, room, zone, d, now):
        """The zone's dryback sensor, and with their toggles on, its water-vs-VPD answer and its shot table."""
        px = room.prefix
        try:
            state, attrs = sensing.dryback(*(d.get("dryback") or (None, None, None, None)))
            ha_set(f"sensor.crop_steering_{px}zone_{zone}_dryback_app", state,
                   {**attrs, "note": sensing.DRYBACK_NOTE, "friendly_name": f"Zone {zone} dryback",
                    "engine": PRODUCT})
            if room.__dict__.get("_water_vpd_on"):
                st = room.state[zone]
                fit = sensing.fit(st.get("day_hist") or [])
                ha_set(f"sensor.crop_steering_{px}zone_{zone}_water_response_app",
                       "unknown" if fit["slope"] is None else fit["slope"],
                       {"unit_of_measurement": "points/h per kPa", "n_days": fit["n"], "r": fit["r"],
                        "vpd_spread_kpa": fit["spread"], "days": st.get("day_hist") or [], "words": fit["words"],
                        "vpd_now_kpa": room._vpd_now, "friendly_name": f"Zone {zone} dryback vs VPD",
                        "engine": PRODUCT})
            mode = room.__dict__.get("_shot_check", "off")
            if mode != "off":
                jev = getattr(self, "jev", None)
                rows = shot_audit.table(room, zone, now, self._substrate_l(room, zone), d["p"].field_capacity,
                                        ai=shot_audit.ai_labels(jev, room.slug, zone) if jev is not None else ())
                ha_set(f"sensor.crop_steering_{px}zone_{zone}_shot_log_app", rows[0]["verdict"] if rows else "none",
                       {"shots": rows, "mode": mode, "ai_on": jev is not None,
                        "note": "Kept in memory: after a restart the table fills again with the next shots.",
                        "friendly_name": f"Zone {zone} last shots", "engine": PRODUCT})
                # Rules-mode CS-701: only with the AI assistant off, under the AI judge's own alert key, so one
                # fault never gives two notices.
                if mode == "table_and_alert" and jev is None and shot_audit.no_sign_in_a_row(room, zone, rows):
                    a, b = [r for r in rows if r["counted"] and r["verdict"] == "no_sign"][:2][::-1]
                    self._alert(
                        f"jev_shot_{room.slug}_z{zone}", "CS-701", "water does not reach this zone",
                        f"The last two shots on {self._zone_title(room, zone)} at {a['start'][11:16]} and "
                        f"{b['start'][11:16]} gave {a['litres']:.1f} L and {b['litres']:.1f} L, and neither the "
                        "VWC nor the pore EC moved (the controller's shot check). Check the valve, the drippers and "
                        "the line of the zone. The shots continue as usual.",
                        room=room, zone=zone)
        except Exception as e:
            log("sensing publish error", room.slug, zone, e)

    def _publish_status(self, room, pub, now):
        if not pub:
            return
        px = room.prefix
        try:
            labels = []
            for zone in sorted(pub):
                d = pub[zone]
                p = d["p"]
                shown, since = room._safety_shown.get(zone, (None, None))
                saf = zone_safety_status(
                    d["vwc"], d["ec"], p.field_capacity, p.max_ec,
                    shown, None if since is None else (now - since).total_seconds() / 60,
                )
                if saf != shown:
                    room._safety_shown[zone] = (saf, now)
                labels.append(saf)
                ha_set(
                    f"sensor.crop_steering_{px}zone_{zone}_phase",
                    d["phase"],
                    {"reason": d["reason"], "engine": PRODUCT},
                )
                ha_set(
                    f"sensor.crop_steering_{px}zone_{zone}_safety_status",
                    saf,
                    {
                        "vwc": d["vwc"],
                        "ec": d["ec"],
                        # the pore EC the EC rules act on: a reading EC_SETTLE_MIN after a shot, held between
                        "ec_settled": d.get("ec_settled"),
                        "ec_valid": d["ec"] is not None,
                        "ec_degraded": d["ec"] is None,
                        "ec_fallback": "base_vwc" if d["ec"] is None else None,
                        "field_capacity": p.field_capacity,
                        "max_ec_limit": p.max_ec,
                    },
                )
                held = self._hardware_fault_short(room)
                tested = d["fire"] and not d["block"] and getattr(d["reason"], "kind", None) == "test_shot"
                self._publish_zone_status(
                    room, zone,
                    zone_status_label(d["phase"], False, held, False, d["reason"]) if held
                    else "Test shot" if tested
                    else zone_status_label(d["phase"], d["fire"], d["block"], d["blind"], d["reason"]),
                    d["reason"],
                )
                # Advisory Vmax (detected P1 wet-up ceiling); operator eyeballs it,
                # nothing auto-tunes from it yet.
                vm = d.get("vmax")
                if vm and vm[0] is not None:
                    ha_set(
                        f"sensor.crop_steering_{px}zone_{zone}_vmax_detected",
                        vm[0],
                        {
                            "confidence": vm[1],
                            "unit_of_measurement": "%",
                            "friendly_name": f"Zone {zone} detected Vmax (advisory)",
                            "engine": PRODUCT,
                        },
                    )
                self._publish_sensing(room, zone, d, now)
                ls = room.state[zone].get("last_shot")
                if ls is not None:
                    ha_set(
                        f"sensor.crop_steering_{px}zone_{zone}_last_irrigation_app",
                        # Internal times stay local-naive; publish the event's local
                        # UTC offset, including historical daylight-saving changes.
                        # The switch-on stamp is NOT an irrigation: say "unknown", which also
                        # overwrites the false time an earlier controller left in Home Assistant.
                        "unknown" if room.state[zone].get("last_shot_is_anchor")
                        else ls.astimezone().isoformat(),
                        {"device_class": "timestamp"},
                    )
                # Daily volume fed + shot count today — the dashboard's "Volume fed vs cap"
                # + "Irrigation frequency" tiles read these. The data lives in zone state;
                # republish it (resets at the P3->P0 lights-on rollover, like the counters).
                zst = room.state[zone]
                ha_set(
                    f"sensor.crop_steering_{px}zone_{zone}_daily_water_app",
                    round(float(zst.get("daily_vol") or 0.0), 2),
                    {
                        "unit_of_measurement": "L",
                        "device_class": "water",
                        "state_class": "total",
                        "friendly_name": f"Zone {zone} water today",
                        "engine": PRODUCT,
                    },
                )
                weekly, coverage = self._water_usage(room, zone, now)
                ha_set(
                    f"sensor.crop_steering_{px}zone_{zone}_weekly_water_app",
                    weekly,
                    {"unit_of_measurement": "L", "device_class": "water",
                     "state_class": "total", "friendly_name": f"Zone {zone} water over seven grow-days",
                     "engine": PRODUCT, **coverage},
                )
                ha_set(
                    f"sensor.crop_steering_{px}zone_{zone}_irrigation_count_app",
                    int(zst.get("shots") or 0),
                    {
                        "state_class": "total",
                        "friendly_name": f"Zone {zone} shots today",
                        "engine": PRODUCT,
                    },
                )
                # Estimated hours to the next P2 shot (drives the dashboard "next"). Always published: "unknown" with
                # the reason when the controller has no current estimate, so an old one never stands.
                nh = d.get("next_h")
                ha_set(
                    f"sensor.crop_steering_{px}prediction_zone_{zone}_next_irrigation_hours",
                    "unknown" if nh is None else nh,
                    {
                        "unit_of_measurement": "h",
                        "friendly_name": f"Zone {zone} next irrigation",
                        "engine": PRODUCT,
                        **({"reason": d.get("next_reason")} if nh is None else {}),
                    },
                )
            sys_stat, unsafe, warn, safe = system_safety_status(labels)
            ha_set(
                f"sensor.crop_steering_{px}system_safety_status",
                sys_stat,
                {"unsafe_zones": unsafe, "warning_zones": warn, "safe_zones": safe},
            )
            ha_set(
                f"sensor.crop_steering_{px}app_current_phase",
                ", ".join(f"Z{z}:{pub[z]['phase']}" for z in sorted(pub)),
                {"friendly_name": "Zone Phases"},
            )
            room_held = any(
                d["block"] and "fail-closed" in str(d["block"]) for d in pub.values()
            )
            hardware_fault = self._hardware_fault_block(room)
            ha_set(
                f"sensor.crop_steering_{px}app_status",
                (
                    "error"
                    if room_held or hardware_fault
                    else ("irrigating" if self._busy else "safe_idle")
                ),
                {"engine": PRODUCT, "updated": now.isoformat()},
            )
            self._heartbeat(room, now, hardware_fault)
            fired = [
                f"Z{z} {d['phase']} {d['reason']}"
                for z, d in sorted(pub.items())
                if d["fire"] and not d["block"]
            ]
            held = [
                f"Z{z} {d['phase']} {d['block'] or d['reason']}"
                for z, d in sorted(pub.items())
                if d["block"] or "BLOCK" in d["reason"]
            ]
            ha_set(
                f"sensor.crop_steering_{px}current_decision",
                (
                    fired[0]
                    if fired
                    else (held[0] if held else "Holding — all zones in band")
                )[:255],
                {"fired": fired, "blocked": held},
            )
            tag = "" if px == "" else f"{room.slug} "
            for ln in fired + held:
                self._activity.insert(0, f"{now.strftime('%H:%M')} {tag}{ln}"[:120])
            del self._activity[60:]
            ha_set(
                f"sensor.crop_steering_{px}activity_log",
                (self._activity[0] if self._activity else "idle")[:255],
                {
                    "feed": "\n".join(self._activity[:50]),
                    "event_count": len(self._activity),
                },
            )
        except Exception as e:
            log("publish failed", room.slug, e)

    def _maybe_notify(self, all_pub, now):
        if (
            self._last_notify
            and (now - self._last_notify).total_seconds() < self.notify_min * 60
        ):
            return
        self._last_notify = now
        any_live = False
        blocks = []
        for room in self.rooms:
            pub = all_pub.get(room.slug) or {}
            if not pub:
                continue
            on = self._on(room_gate(room), False)
            any_live = any_live or on
            head = (room.slug if room.prefix else self.instance_name) + (
                " LIVE" if on else " HELD"
            )
            # Only a room with a feed EC probe says anything about feed EC. One that reads nothing
            # usable holds watering (the source-water gate), so it is named, not dropped.
            if room.feed_ec_sensor:
                feed = self._read_feed_ec(room)
                head += f" | feed EC {feed if feed is not None else 'unreadable'}"
            lines = [head]
            # "Include Predictions in Notifications": each zone's next step under its line. On until
            # switched off; an integration without the switch counts as on.
            predictions = self._on(f"switch.crop_steering_{room.prefix}notify_predictions", True)
            waiting = getattr(room, "_waiting", None) or {}
            per_plant = ha_get(f"select.crop_steering_{room.prefix}water_today_view")[0] == PER_PLANT
            for z in sorted(pub):
                d = pub[z]
                st = room.state[z]
                mss = self._minutes_since_shot(st, now)
                ago = "never" if mss > 1e8 else f"{mss/60:.1f}h"
                vwc = f"{d['vwc']:.0f}%" if d["vwc"] is not None else "—"
                ec = f"{d['ec']:.1f}" if d["ec"] is not None else "—"
                fc = f"{st['peak']:.0f}" if st.get("peak") else "—"
                water = f"{st['daily_vol']:.1f}L day"
                if per_plant:  # each plant's share; a zone without a plant count stays in litres
                    plants = self._zone_num(room, z, "plant_count", FALLBACK["plant_count"])
                    if plants >= 1 and float(plants).is_integer():
                        ml = st["daily_vol"] * 1000 / plants
                        water = f"{ml:.0f} mL/plant day" if ml < 1000 else f"{ml / 1000:.1f} L/plant day"
                lines.append(
                    f"  Z{z} {d['phase']}: VWC {vwc} EC {ec} (FC~{fc}) | {water} | last {ago}"
                )
                if predictions and z in waiting:
                    upcoming = next_text(*waiting[z])
                    if upcoming:
                        lines.append(f"  Next: {upcoming}")
            blocks.append("\n".join(lines))
        if not blocks:
            return
        head = now.strftime("%H:%M")
        if self._n_defaulted:
            head += f"  ⚠️ {self._n_defaulted} setting(s) missing → built-in values"
        msg = f"{head}\n" + "\n".join(blocks)
        title = f"{self.instance_name} vitals"
        if not self._route_vitals(title, msg):
            dom, _, svc = self.notify_service.partition("/")
            if dom and svc:
                ha_call(dom, svc, title=title, message=msg)
        ha_call(
            "persistent_notification",
            "create",
            title=title,
            message=msg,
            notification_id="f2_vitals",
        )
        ha_set(
            "sensor.f2_control_vitals",
            now.strftime("%H:%M"),
            {"vitals": msg, "live": any_live, "friendly_name": f"{self.instance_name} vitals"},
        )

    def _route_vitals(self, title, message):
        """The vitals push, to the phones that tick Vitals (docs/NOTIFICATIONS.md) -> True when the integration
        took it. False, so it goes to the notify_service option as it always did, with nobody set up, with an
        integration that has no vitals kind (older than it), or when the call fails."""
        attrs = ha_get(NOTIFY_CONFIG)[1]
        kinds = attrs.get("kinds") if isinstance(attrs, dict) else None
        if not isinstance(kinds, list) or "vitals" not in kinds or not self._notify_config()[0]:
            return False
        try:
            return self._route("vitals", None, "vitals", None, None, title, message)
        except Exception as e:  # whatever goes wrong, the vitals go the old way
            log("notify: vitals not handed to crop_steering.notify", e)
            return False

    def _log_timezone(self):
        """All phase logic runs on container-local `datetime.now()`. If the Supervisor's TZ
        injection or tzdata is missing, the container is UTC and every lights/dryback/daily-reset
        window silently shifts by the site's offset. Log the effective offset at startup and
        alert if it disagrees with Home Assistant's configured zone. -> False while Home Assistant has not
        answered with its zone, or a mismatch's card is not up: run() asks again each loop until then."""
        now_local = datetime.now().astimezone()
        off = now_local.utcoffset()
        off_h = off.total_seconds() / 3600.0 if off else 0.0
        if not getattr(self, "_tz_logged", False):
            self._tz_logged = True
            log(
                f"timezone: container local {now_local:%Y-%m-%d %H:%M} "
                f"(UTC{off_h:+.1f}h) TZ={os.environ.get('TZ', 'unset')}"
            )
        try:
            r = _session().get(f"{BASE}/config", headers=HDR, timeout=8) if _GATE.allows("other") else None
            if r is not None:
                _GATE.saw("other", r.status_code, f"GET {SHOWN_BASE}/config")
            ha_tz = (r.json() or {}).get("time_zone") if r is not None and r.status_code == 200 else None
        except Exception:
            ha_tz = None
        if not ha_tz:
            return False
        try:
            from zoneinfo import ZoneInfo

            ha_off = datetime.now(ZoneInfo(ha_tz)).utcoffset().total_seconds() / 3600.0
        except Exception as e:  # tzdata missing, unknown zone, etc.
            log("timezone: could not resolve HA zone", ha_tz, e)
            return True
        if abs(ha_off - off_h) > 0.01:
            return self._alert(  # a card not created is tried again
                "tz_mismatch",
                "CS-405",
                "time zone mismatch, the grow-day can move",
                f"The clock of the controller uses UTC{off_h:+.1f}h, but Home Assistant uses "
                f"{ha_tz} (UTC{ha_off:+.1f}h). The controller uses its own clock for lights-on, lights-off, "
                "dryback and the daily reset. So the full grow-day moves by the difference. "
                + (
                    "Set TZ in the compose file of the controller container to the time zone of Home "
                    "Assistant. Alternatively, remove TZ to use the time zone of Home Assistant. Then "
                    "restart the container."
                    if _GATE.container
                    else "Upgrade or rebuild the controller. If the alert stays, check the time zone in "
                    "Settings → System → General."
                ),
            )
        else:
            log(f"timezone: matches Home Assistant ({ha_tz})")
        return True

    def run(self):
        log(
            f"{PRODUCT} {CONTROLLER_VERSION} starting | rooms",
            ", ".join(r.slug for r in self.rooms),
            "| notify",
            self.notify_service or "(none)",
            f"| loop {self.loop_seconds:.0f}s",
        )
        log("token present:", bool(TOKEN), "| base:", SHOWN_BASE)
        tz_checked = self._log_timezone()
        if self.hold_entities:
            self._check_holds()
        self._start_dosing()
        for room in self.rooms:  # what Home Assistant has of a shot in flight, read before the first pass, so
            self._say_inflight(room)  # that its shots are written too (_say_open)
        while True:
            self._check_signal()
            if _GATE.state is not None:
                self._park_refused()
            if not tz_checked:  # Home Assistant did not answer at start: CS-405 is checked once it does
                try:  # on its own: a raise here never skips the pass
                    tz_checked = self._log_timezone()
                except Exception as e:
                    log("timezone check error", e)
            try:
                if self.hold_entities and self._holds_card is not False:
                    self._check_holds()
                self.loop_once(datetime.now())
                self._alive()  # a pass completed: the container's health check reads this (healthcheck.py)
            except Exception as e:
                log("loop error", e)
            if _GATE.state is None:
                self._sleep_for(self.loop_seconds)

    # ---------------------------------------------------------------- a refused token (container mode)
    def _switched_on(self):
        """What this process has switched on now, which a refused token still switches off (_AuthGate):
        the shot in flight's valve, main line and pump, and the running dose's or batch's hardware."""
        rec = getattr(self._shot_room, "shot_inflight", None) if self._shot_room is not None else None
        own = [rec.get(k) for k in ("valve", "mainline", "pump")] if rec else []
        if self.dosing is not None:
            own += self.dosing.running_off()
        return [e for e in own if e]

    def _recorded_entity(self):
        """The first switch a shot or a dose has recorded as maybe still on, or None."""
        for room in self.rooms:
            rec = getattr(room, "shot_inflight", None)
            for key in ("valve", "mainline", "pump"):
                if rec and rec.get(key):
                    return rec[key]
        return self.dosing.recorded_entity() if self.dosing is not None else None

    def _park_refused(self):
        """Home Assistant refuses this controller's token (_AuthGate): no more requests, but one question
        while anything is recorded, one read of a recorded switch every 60 s for 10 min and every 15 min
        after, so that if the refusal came from a proxy that recovers, the run carries on and the
        reconciler closes what is left. Returns once Home Assistant accepts again. A token whose user is
        no longer an administrator ("writes") never gets that back by itself: the shot in flight closed
        as usual, so the safe-off of a stop runs (without exiting), and while a shot stays recorded the
        reconciler, which needs no administrator, is run on the same schedule."""
        if _GATE.state == "writes":
            budget = runtime_env.stop_budget(os.environ)
            deadline = time.monotonic() + budget
            self._stop_dosing_starts()
            self._safe_off(deadline - (min(STOP_DOSING_S, budget / 5) if self._dosing_recorded() else 0.0))
            self._exit_dosing(deadline)
            self._save_state()
        since, said = time.monotonic(), False
        while True:
            writes = _GATE.state == "writes"
            entity = (next((r.shot_inflight["valve"] for r in self.rooms if getattr(r, "shot_inflight", None)),
                           None) if writes else self._recorded_entity())
            if entity is None:
                if not said:
                    log("parked: nothing this controller started is recorded, so nothing more is sent to Home "
                        "Assistant until the controller is restarted")
                    said = True
                time.sleep(runtime_env.PROBE_SLOW_S)
                continue
            due = since + runtime_env.next_probe(time.monotonic() - since)
            time.sleep(max(0.0, due - time.monotonic()))
            if writes:
                self._reconcile_inflight()
            else:
                _GATE.probe(entity)
                if _GATE.state is None:
                    return


def close_only_start():
    """For runtime_env.preflight: the token works but its user is not an administrator, and the previous
    run left a shot or a dose recorded. Close what is recorded with this token, by the usual rules (the
    reconciler, dosing's recovery), switch nothing on and write no state to Home Assistant, then return."""
    _GATE.state = "writes"
    controller = Controller()
    controller._reconcile_inflight()
    if controller.dosing is not None:
        controller.dosing.recover()


if __name__ == "__main__":
    alive.clear(os.environ)  # what the last run of this container left says nothing about this one
    runtime_env.preflight(close_only_start, version=CONTROLLER_VERSION)
    Controller().run()
