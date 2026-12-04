"""Room discovery, setup descriptor reconciliation, and durable zone/room state persistence."""

from __future__ import annotations

from crop_steering_engine import detect_vmax
from datetime import date
from room_model import Room
from room_model import _feed_fixes
from room_model import _pct_or_none
from room_model import with_plumbing
import auto_setpoints
import day_summary
import dry_dim
import json
import math
import os
import plan_adherence
import plan_follow
import runoff_balance
import safety_ops
import sensing
import tank_level
import zone_history

_C = None


def _bind(controller_module):
    """Bind the parent controller module so monkeypatched helpers/constants resolve dynamically."""
    global _C
    _C = controller_module


class StateDiscoveryMixin:
    def _log_feed_config(self, room):
        tag = "" if room.prefix == "" else f"[{room.slug}] "
        if not room.feed_ec_sensor and not room.feed_ph_sensor:
            _C.log(
                f"config: {tag}no feed_ec_sensor/feed_ph_sensor set — source-water pH/EC gate "
                "disabled (dosing/fill holds still apply); set them to enable feed gating"
            )
        elif not room.feed_ec_sensor:
            _C.log(
                f"config: {tag}no feed_ec_sensor set — source-water EC gate disabled (pH gate active)"
            )
        elif not room.feed_ph_sensor:
            _C.log(
                f"config: {tag}no feed_ph_sensor set — source-water pH gate disabled (EC gate active)"
            )
        else:
            _C.log(
                f"config: {tag}feed gate EC={room.feed_ec_sensor} pH={room.feed_ph_sensor}"
            )

    @staticmethod
    def _default_zone_map(zone_ids):
        return {
            z: {
                "vwc": f"sensor.crop_steering_vwc_zone_{z}",
                "ec": f"sensor.crop_steering_ec_zone_{z}",
            }
            for z in zone_ids
        }

    def _default_zone_ids(self, options, descriptor):
        """Which zones the default room has -> (zone ids, provisional).

        `provisional` means the answer is only a stand-in because the integration could not be
        asked yet; the room is then re-resolved every loop until it can (see _rediscover).

        The `num_zones` option (default 3) now counts zones only for a room hand-mapped in the
        `hardware` option. It used to stand in whenever the integration could not be asked, which
        is every first install where the app is started first: a one-zone tent got zones 2 and 3
        that do not exist, each reporting "no hardware mapped", until the new setup happened to be
        adopted. With Home Assistant unreachable at start it invented the same zones for a room
        that might have one. Nothing is invented now: such a room has no zones until Home
        Assistant answers with its own.
        """
        # The descriptor owns the zone list. Sensors can appear one at a time while HA starts,
        # and retired sensors can outlive their zones; neither should redefine a configured room.
        if descriptor:
            ids = descriptor.get("active_zone_ids")
            if isinstance(ids, list) and ids and all(type(z) is int and 1 <= z <= 64 for z in ids):
                return sorted(ids), False
            count = int(descriptor.get("num_zones") or len(descriptor.get("valves") or {}) or 0)
            if count:
                return list(range(1, count + 1)), False
        n = self._detect_zones("", 0)
        if n:
            # Without a descriptor this may still be a partial startup inventory. Keep checking
            # until the room definition arrives, unless the operator supplied the hardware map.
            return list(range(1, n + 1)), not bool(options.get("hardware"))
        if options.get("hardware"):  # hand-mapped in the app options: their zone count stands
            return list(range(1, int(options.get("num_zones", 3)) + 1)), False
        # No hardware map, and either Home Assistant answers with no room in it yet, or it does not
        # answer at all (nothing can be actuated then anyway): no zones, re-resolved every loop.
        return [], True

    def _default_enable_flag(self, options, descriptor):
        legacy = _C.LEGACY_ENABLE_FLAG
        requested = descriptor.get("enable_flag")
        configured = options.get("enable_flag", legacy)
        # Fresh native setups have a real integration switch and no legacy YAML
        # helper. Do not make the old schema default mask that new explicit flag.
        if (
            descriptor.get("setup_revision", 0) > 0
            and requested
            and configured == legacy
            and _C.ha_get(legacy)[0] is None
        ):
            return requested
        return configured or requested or legacy

    def _default_descriptor(self):
        """The DEFAULT room's engine_config descriptor (prefix ""), published by the
        integration from the config-entry hardware map. Returns {} when it isn't present
        yet (HA still booting or the integration not set up) — the room then holds until it
        appears (re-resolved by _rediscover). Explicit add-on options override this."""
        for ent in _C.ha_get_all():
            eid = ent.get("entity_id", "")
            if eid.startswith("sensor.crop_steering_") and eid.endswith(
                "engine_config"
            ):
                a = ent.get("attributes", {}) or {}
                if not a.get("prefix"):
                    return a
        return {}

    def _discover_rooms(self):
        """Find additional rooms from sensor.crop_steering_<prefix>engine_config descriptors
        the integration publishes. The DEFAULT room (prefix "") is skipped — it's built from
        the add-on options + default descriptor above.
        """
        rooms = []
        versions = set()
        for ent in _C.ha_get_all():
            eid = ent.get("entity_id", "")
            if not (
                eid.startswith("sensor.crop_steering_")
                and eid.endswith("engine_config")
            ):
                continue
            a = ent.get("attributes", {}) or {}
            versions.add(a.get("integration_version"))
            if a.get("active", True) is False:
                continue
            prefix = a.get("prefix", "")
            if not prefix:
                continue  # the default room is handled from options, never from the sensor
            try:
                valves = {int(k): v for k, v in (a.get("valves") or {}).items()}
                num = int(a.get("num_zones") or len(valves) or 0)
                zones = {
                    z: {
                        "vwc": f"sensor.crop_steering_{prefix}vwc_zone_{z}",
                        "ec": f"sensor.crop_steering_{prefix}ec_zone_{z}",
                    }
                    for z in a.get("active_zone_ids", range(1, num + 1))
                }
                hw = with_plumbing({
                    "pump": a.get("pump"),
                    "mainline": a.get("mainline"),
                    "valves": valves,
                }, a)
                if not (valves and zones):
                    _C.log(
                        f"room '{a.get('slug')}' engine_config incomplete — skipped (no zone valves or zones)"
                    )
                    continue
                rooms.append(
                    Room(
                        slug=a.get("slug") or prefix.rstrip("_"),
                        prefix=prefix,
                        zones=zones,
                        hardware=hw,
                        enable_flag=a.get("enable_flag")
                        or f"switch.crop_steering_{prefix}engine_enabled",
                        feed_ec_sensor=a.get("feed_ec_sensor", ""),
                        feed_ph_sensor=a.get("feed_ph_sensor", ""),
                        opt_lon=self._opt_lon,
                        opt_loff=self._opt_loff,
                    )
                )
            except Exception as e:
                _C.log("room discovery error for", eid, e)
        for theirs in sorted({str(v) for v in versions if v} - {_C.CONTROLLER_VERSION}):
            fix = (f"set CONTROLLER_VERSION to {theirs}" if _C._GATE.container
                   else "update the app, or the integration, so both run the same version")
            _C.log(f"version: controller {_C.CONTROLLER_VERSION}, integration {theirs}; {fix}")
        return rooms

    def _fresh_zone(self):
        return {
            "phase": "P2",
            "peak": 0.0,
            "win": [],
            "last_shot": None,
            # True while `last_shot` is only the moment the room was switched on (the timers count
            # from it) and no water has been delivered since: it must never be shown as an irrigation.
            "last_shot_is_anchor": False,
            "shots": 0,
            "daily_vol": 0.0,
            "ec_smooth": None,
            # pore EC from the last reading taken EC_SETTLE_MIN after a shot, and when (see _settled_ec)
            "ec_settled": None,
            "ec_settled_at": None,
            "last_phase_change": _C.datetime.now(),
            "ec_offset": 0.0,
            "last_ec_steer": None,
            "last_daily_reset": None,
            "water_history": None,
            "water_history_legacy_excluded_l": 0.0,
            "learn": auto_setpoints.fresh(),
            "peak_prev": None,  # the follower's highest VWC of the grow-day before, kept at lights-on (_vwc_maxima)
            # the follower's (_follow_fc): this grow-day's highest reading it counts (None: a CS-310 day, not counted)
            # and the points it has moved each setpoint on grow-day `day`
            "fc_follow": {"peak": 0.0, "day": None, "used": {}},
            # the plan follows the probe (plan_follow): the last clean grow-days' peaks, and this grow-day's check
            "plan_follow": plan_follow.fresh(),
            # the reading this zone's peak and window were built on is the room's average (_room_average), not its
            # own probe's: when the room's switch changes, both start again from the new reading (_snapshot)
            "room_avg": False,
            "p1_reached": False,  # the P1 rule (core.decide): this P1 has read at or over its target
            "p1_peak_before": None,  # ...the zone's peak right before its last P1 shot
            "p1_extra": 0,  # ...and the P1 shots fired since the target was reached
            "capped_in_a_row": 0,  # CS-312: the shots in a row cut to the room's maximum shot length
            "max_run_latch": None,  # ...and, once latched, {"since", "resets"} (_count_capped)
            "p1_settled_before": None,  # ...its settled reading right before its last P1 shot (core.settled_reading)
            "p1_expected_rise": None,  # ...and what that shot should lift it by, from the learned gain
            "p1_flat": 0,  # ...the ramp shots in a row under the target that did not give the rise P1 needs
            # this grow-day's stalled ramp (core.p1_stall): {"day", "at", "rewater"}, re-watering under what it reached
            "p1_stall": None,
            # an EC flush fired and the zone has not reached its EC flush target yet (core: ZoneSnapshot.ec_flushing)
            "ec_flushing": False,
            "vmax_wetup": [],  # this grow-day's P1 wet-up VWC readings, for the Vmax advisory (resets each P0)
            "rescue_misses": 0,  # CS-315: rescue shots in a row that did not raise the moisture (safety_ops)
            "rescue_check": None,  # ...and the last rescue waiting to be judged: {"before", "at"}
            # CS-302 to CS-304: shots in a row whose switches did not switch on, {"count", "last"} (_switch_on_retry_at)
            "on_failures": None,
            **zone_history.fresh(),
            **sensing.fresh(),  # the water-and-VPD record (sensing.py), kept only while its switch is on
            **day_summary.fresh(),  # the grow-day summary being measured, and those not yet sent (day_summary)
        }

    def _apply_saved_zone(self, fresh, d):
        """Overlay a saved zone dict onto a fresh one — tolerant of missing/unknown keys
        and bad timestamps (the in-place-upgrade contract)."""
        if not isinstance(d, dict):
            return fresh
        s = fresh
        s["learn"] = auto_setpoints.restore(d.get("learn"))
        s["plan_follow"] = plan_follow.restore(d.get("plan_follow"))  # absent before it: a fresh record
        for k in (
            "phase",
            "peak",
            "shots",
            "daily_vol",
            "ec_smooth",
            "ec_offset",
        ):
            if d.get(k) is not None:
                s[k] = d[k]
        for k in ("last_shot", "last_phase_change", "last_ec_steer", "ec_settled_at"):
            if d.get(k):
                try:
                    s[k] = _C.datetime.fromisoformat(d[k])
                except (ValueError, TypeError):
                    pass
        try:
            settled = float(d.get("ec_settled"))
            if math.isfinite(settled):
                s["ec_settled"] = settled
        except (TypeError, ValueError):
            pass
        if isinstance(d.get("last_shot_is_anchor"), bool):
            s["last_shot_is_anchor"] = d["last_shot_is_anchor"]
        else:
            # Old files do not distinguish an irrigation from a switch-on stamp. Daily counters
            # reset and water history expires (or predates its introduction), so no recorded water
            # cannot prove this was an anchor. Preserve the timestamp the prior version published.
            s["last_shot_is_anchor"] = False
        if d.get("last_daily_reset"):
            try:
                s["last_daily_reset"] = date.fromisoformat(d["last_daily_reset"])
            except (ValueError, TypeError):
                pass
        history = d.get("water_history")
        if isinstance(history, list):
            # Reject malformed/duplicate buckets; old files simply initialize on first use.
            valid = {}
            for item in history:
                try:
                    day = date.fromisoformat(item["grow_day"])
                    litres = float(item["litres"])
                    if not math.isfinite(litres) or litres < 0:
                        continue
                    valid[day] = {"grow_day": day.isoformat(), "litres": litres,
                                  "complete": item.get("complete") is True}
                except (KeyError, TypeError, ValueError):
                    continue
            s["water_history"] = [valid[day] for day in sorted(valid)[-7:]]
        try:
            excluded = float(d.get("water_history_legacy_excluded_l", 0.0))
            if math.isfinite(excluded) and excluded >= 0:
                s["water_history_legacy_excluded_l"] = excluded
        except (TypeError, ValueError):
            pass
        if isinstance(d.get("p1_reached"), bool):  # the P1 rule's state, absent before 3.11.0
            s["p1_reached"] = d["p1_reached"]
        if isinstance(d.get("room_avg"), bool):
            s["room_avg"] = d["room_avg"]
        try:
            before = float(d.get("p1_peak_before"))
            if math.isfinite(before) and 0.0 < before <= 100.0:
                s["p1_peak_before"] = before
        except (TypeError, ValueError):
            pass
        if isinstance(d.get("p1_extra"), int) and not isinstance(d.get("p1_extra"), bool) and 0 <= d["p1_extra"] <= 100:
            s["p1_extra"] = d["p1_extra"]
        capped = d.get("capped_in_a_row")  # both absent before the max-run latch: 0 and None
        if type(capped) is int and 0 <= capped <= 10000:
            s["capped_in_a_row"] = capped
        latch = d.get("max_run_latch")
        if isinstance(latch, dict) and type(latch.get("resets")) is int and isinstance(latch.get("since"), str):
            s["max_run_latch"] = {"since": latch["since"], "resets": latch["resets"]}
        if isinstance(d.get("ec_flushing"), bool):  # absent before the EC flush target: False
            s["ec_flushing"] = d["ec_flushing"]
        flat = d.get("p1_flat")  # absent before the P1 stall exit: 0, and None
        if type(flat) is int and 0 <= flat <= 100:
            s["p1_flat"] = flat
        stall = d.get("p1_stall")
        try:
            if isinstance(stall, dict) and isinstance(stall.get("day"), str):
                at, rewater = float(stall["at"]), float(stall["rewater"])
                if all(math.isfinite(v) and 0.0 < v <= 100.0 for v in (at, rewater)):
                    s["p1_stall"] = {"day": stall["day"], "at": at, "rewater": rewater}
        except (KeyError, TypeError, ValueError):
            pass
        for key in ("p1_settled_before", "p1_expected_rise"):  # absent before the settled P1 rise: None
            try:
                value = float(d.get(key))
                if math.isfinite(value) and 0.0 < value <= 100.0:
                    s[key] = value
            except (TypeError, ValueError):
                pass
        try:  # absent before 3.11.0: None, and the grow-day in progress stands in (_vwc_maxima)
            prev = float(d.get("peak_prev"))
            if math.isfinite(prev) and 0.0 < prev <= 100.0:
                s["peak_prev"] = prev
        except (TypeError, ValueError):
            pass
        fc = d.get("fc_follow")
        if isinstance(fc, dict):
            s["fc_follow"] = {"peak": _pct_or_none(fc.get("peak")),
                              "day": fc["day"] if isinstance(fc.get("day"), str) else None,
                              "used": {k: _pct_or_none(v) for k, v in (fc.get("used") or {}).items()
                                       if k in _C.FC_LADDER and _pct_or_none(v) is not None}
                              if isinstance(fc.get("used"), dict) else {}}
        else:  # absent before the bounded follower: the grow-day's own peak stands in until the next lights-on
            s["fc_follow"]["peak"] = _pct_or_none(s.get("peak")) or 0.0
        series = d.get("vmax_wetup")  # absent from 3.11.1 files: an empty series, as at a P0
        if isinstance(series, list):
            s["vmax_wetup"] = [float(v) for v in series
                               if isinstance(v, (int, float)) and not isinstance(v, bool)
                               and math.isfinite(v) and 0.0 <= v <= 100.0][-_C.VMAX_SERIES_MAX:]
        failures = d.get("on_failures")  # absent before the switch-on backoff: None
        try:
            if isinstance(failures, dict) and type(failures.get("count")) is int and failures["count"] > 0:
                if _C.datetime.fromisoformat(failures["last"]).tzinfo is not None:
                    raise ValueError("an aware time: _switch_on_retry_at compares with a naive now")
                s["on_failures"] = {"count": failures["count"], "last": failures["last"]}
        except (KeyError, TypeError, ValueError):
            pass
        s.update(zone_history.restore(d))
        s.update(safety_ops.restore_zone(d))
        s.update(sensing.restore(d))
        s.update(day_summary.restore(d))
        return s

    def _read_state_file(self):
        """Parse /data/state.json into a per-room dict. Nested by slug
        ({"default": {"1": {...}}, "veg": {...}}); an OLD flat single-room file
        ({"1": {...}}) is mapped to the 'default' room. {} on any read/parse failure."""
        try:
            with open(self._state_path) as fh:
                saved = json.load(fh)
        except (FileNotFoundError, ValueError, OSError):
            return {}
        if not isinstance(saved, dict):
            return {}
        flat = any(str(k).isdigit() for k in saved)
        return {"default": saved} if flat else saved

    def _load_room_state(self, room, per_room=None):
        """Seed one room's zones fresh, then overlay any saved state for its slug."""
        if per_room is None:
            per_room = getattr(self, "_saved_room_blocks", None)
            if per_room is None:
                per_room = self._read_state_file()
        room.state = {z: self._fresh_zone() for z in room.zones}
        room.hardware_fault = None
        room.shot_inflight = None
        room.strategy_required = False
        room.journal_backfill = False  # its dosing history and ledger rows sent to the journal (_journal_backfill)
        room._strategy_persisted = True
        room._off_since = None
        block = per_room.get(room.slug)
        # Plan adherence's own record (plan_adherence.load): absent on an older file, field by field otherwise.
        room._adherence = plan_adherence.load(block.get("_adherence") if isinstance(block, dict) else None)
        room.tank_drawdown = tank_level.load(block.get("_tank") if isinstance(block, dict) else None)
        room.tank_estimate = safety_ops.tank_load(block.get("_tank_estimate") if isinstance(block, dict) else None)
        remembered = block.get("_waste_rule") if isinstance(block, dict) else None
        room._waste_rule_known = remembered if remembered in ("Off", _C.WASTE_CHECK, _C.WASTE_CLOSE) else None
        room._runoff = runoff_balance.load(block.get("_runoff") if isinstance(block, dict) else None)
        # A dim the controller did not finish (dry_dim.py): absent on an older file. Restored on the first pass.
        room._dim = dry_dim.load(block.get("_dim") if isinstance(block, dict) else None)
        room._dimmer = dry_dim.Dimmer(restarted=room._dim is not None)
        # Each zone's last-known Watering by (R2), {"3": "off"}: absent on an older file, and for a zone never seen.
        modes = block.get("_irrigation_mode") if isinstance(block, dict) else None
        room._irrigation_mode = ({str(z): m for z, m in modes.items() if m in _C.IRRIGATION_MODES}
                                 if isinstance(modes, dict) else {})
        # The feed probes' last calibration in force (R4): absent on an older file, and while none is applied.
        fixes = block.get("_feed_calibration", {}) if isinstance(block, dict) else {}
        room._feed_calibration = _feed_fixes(fixes) or {}
        if isinstance(block, dict):
            room.strategy_required = bool(block.get("_strategy_required", False))
            room.journal_backfill = block.get("_journal_backfill") == 1
            try:
                room._off_since = _C.datetime.fromisoformat(block["_room_off_since"])
            except (KeyError, TypeError, ValueError):
                pass
            fault = block.get("_hardware_fault")
            if "_hardware_fault" in block:
                # Old files have no metadata. Malformed new metadata must not clear a hold.
                room.hardware_fault = self._fault_record(
                    fault, self._hardware_entities(room)
                )
            if "_shot_inflight" in block:
                room.shot_inflight = self._inflight_record(block["_shot_inflight"])
                if room.shot_inflight is None:
                    _C.log(f"[{room.slug}] unreadable interrupted-shot record ignored: {block['_shot_inflight']!r}")
            for z in room.zones:
                d = block.get(str(z)) or block.get(z)
                room.state[z] = self._apply_saved_zone(room.state[z], d)
                v, c = detect_vmax(room.state[z]["vmax_wetup"])
                if v is not None:
                    room._vmax[z] = (v, c)

    def _load_state(self):
        """Load /data/state.json into every room (non-ephemeral, survives restart/Rebuild)."""
        per_room = self._read_state_file()
        # HA descriptors may be temporarily missing at startup. Keep their durable
        # state independently of discovery, including faults on shared hardware.
        self._saved_room_blocks = per_room
        for room in self.rooms:
            self._load_room_state(room, per_room)

    def _rediscover(self, now):
        """Periodic re-scan so rooms added in the integration UI (or whose descriptor wasn't
        published yet at add-on startup) join without a restart, and so a default room that
        started unmapped picks up its hardware once HA is up. New rooms join fail-safe OFF
        (their kill switch defaults off); existing rooms and their runtime state are untouched.
        """
        self._last_discovery = now
        # (1) resolve the default room's hardware/zones if it started unmapped (HA was down)
        default = self.rooms[0]
        if default.slug == "default" and getattr(self, "_default_provisional", False):
            desc = self._default_descriptor()
            zone_ids, self._default_provisional = self._default_zone_ids(self._options, desc)
            if set(zone_ids) != set(default.zones):
                was = sorted(default.zones)
                default.zones = self._default_zone_map(zone_ids)
                self._load_room_state(default)
                _C.log(f"config: default room zones resolved: {was or 'none'} -> {sorted(zone_ids) or 'none'}")
            if desc:
                default.enable_flag = self._default_enable_flag(self._options, desc)
                default.feed_ec_sensor = (
                    self._options.get("feed_ec_sensor") or desc.get("feed_ec_sensor") or ""
                ).strip()
                default.feed_ph_sensor = (
                    self._options.get("feed_ph_sensor") or desc.get("feed_ph_sensor") or ""
                ).strip()
        if default.slug == "default" and not default.hw.get("valves"):
            desc = self._default_descriptor()
            valves = {int(k): v for k, v in (desc.get("valves") or {}).items() if v}
            if valves:
                default.hw = with_plumbing({
                    "pump": desc.get("pump") or None,
                    "mainline": desc.get("mainline") or None,
                    "valves": valves,
                }, desc)
                if not default.zones:
                    n = self._detect_zones(
                        "", int(desc.get("num_zones") or len(valves))
                    )
                    default.zones = {
                        z: {
                            "vwc": f"sensor.crop_steering_vwc_zone_{z}",
                            "ec": f"sensor.crop_steering_ec_zone_{z}",
                        }
                        for z in range(1, n + 1)
                    }
                    self._load_room_state(default)
                _C.log(
                    f"config: default room hardware now mapped ({desc.get('pump') or 'valves only'}) — resuming"
                )
        # (2) add any newly-published additional rooms
        known = {r.slug for r in self.rooms}
        for room in self._discover_rooms():
            if room.slug in known:
                continue
            self._load_room_state(room)
            self.rooms.append(room)
            self._log_feed_config(room)
            _C.log(f"room '{room.slug}' discovered live — joined fail-safe OFF")
        self._apply_setup_descriptors()

    @staticmethod
    def _setup_fingerprint(attrs, room):
        """What adopting this descriptor would put in force. Saved with the adopted revision so a
        restarted controller can tell "the setup I already adopted" from "a changed setup that
        happens to carry the same number"."""
        zone_ids = attrs.get(
            "active_zone_ids", list(range(1, int(attrs.get("num_zones", 0)) + 1))
        )
        adopted = {
            "active": attrs.get("active", True),
            "zones": sorted(zone_ids),
            "pump": attrs.get("pump"),
            "mainline": attrs.get("mainline"),
            "valves": {str(k): v for k, v in (attrs.get("valves") or {}).items()},
            "enable_flag": attrs.get("enable_flag") or room.enable_flag,
            "feed_ec_sensor": attrs.get("feed_ec_sensor") or "",
            "feed_ph_sensor": attrs.get("feed_ph_sensor") or "",
        }
        # Only when declared: a room that never declared its plumbing must keep the fingerprint
        # it saved before this field existed, or the update would strand it behind a disarm cycle.
        if attrs.get("plumbing"):
            adopted["plumbing"] = attrs["plumbing"]
        return json.dumps(adopted, sort_keys=True)

    @staticmethod
    def _entry_id(attrs):
        """Which Home Assistant config entry published this descriptor, or None when it does not
        say (every integration before 2.19.3) or says something that is not a plain string."""
        value = (attrs or {}).get("entry_id")
        return value if type(value) is str and value else None

    def _is_another_room(self, room, attrs, saved):
        """True when this descriptor comes from a DIFFERENT room than the one adopted: the
        integration was deleted in Home Assistant and set up again behind the same entity ids.

        A re-created room's setup revision starts again at 1, which is not higher than the one
        held, so it used to be skipped: the controller went on driving the map of a room that no
        longer existed, behind a kill-switch id the new room shares. Adoption is re-opened here
        and nothing more; it still goes through the gate below (kill switch OFF, hardware OFF).

        First sight of an `entry_id` (the integration was updated under a running room, or the
        state file is from before this) is remembered and changes nothing.
        """
        entry_id = self._entry_id(attrs)
        if entry_id is None:
            return False
        known = getattr(room, "_setup_entry_id", None)
        if known is None and isinstance(saved, dict):
            known = saved.get("entry_id") if type(saved.get("entry_id")) is str else None
        if not known:
            room._setup_entry_id = entry_id
            if getattr(room, "_setup_fingerprint_adopted", None):
                self._save_state()  # written down now, not at some later adoption
            return False
        if entry_id == known:
            room._setup_entry_id = known
            return False
        if getattr(room, "setup_revision", 0):
            _C.log(
                f"room '{room.slug}' was deleted in Home Assistant and set up again: its setup is "
                "adopted afresh, once the kill switch and the hardware read OFF"
            )
        room.setup_revision = 0
        room._setup_fingerprint_adopted = None  # the saved block keeps describing the OLD room
        return True

    def _apply_setup_descriptors(self):
        """Adopt explicit versioned setup changes only after both maps are safe OFF.

        Missing legacy revision leaves add-on overrides untouched. Tombstones do
        not delete counters, and missing descriptors never imply room removal.

        A restart forgets nothing: the adopted revision and its fingerprint are saved, and the
        same pair after a restart is RESUMED with the kill switch left as it is (hardware must
        still read OFF). Without this, a host reboot left every zone of a live room blocked behind
        a disarm cycle nobody knew was needed, and two hours of the P1 ramp were lost.
        """
        descriptors = {}
        for entity in _C.ha_get_all():
            eid = entity.get("entity_id", "")
            attrs = entity.get("attributes") or {}
            if (
                eid.startswith("sensor.crop_steering_")
                and eid.endswith("engine_config")
                and "prefix" in attrs
            ):
                descriptors[attrs["prefix"]] = attrs
        for room in self.rooms:
            attrs = descriptors.get(room.prefix)
            if not attrs:
                continue
            room.zone_names = self._zone_names(attrs)  # display only; a rename needs no adoption
            room.zone_cultivars = self._zone_cultivars(attrs)  # a label, read like the names: never decides anything
            room.room_name = self._room_name(attrs)
            room.substrate = self._substrate(attrs)  # read like the names: needs no adoption
            room.legacy_feed_ec = self._legacy_feed_ec(attrs)  # the upgrade's kept 3.0 feed EC: needs no adoption
            room.light_entity = str(attrs.get("light_entity") or "").strip()  # checked, never actuated
            room.tank = tank_level.mapping(attrs)  # read only, never actuated: needs no adoption
            # Only ever switched OFF, and only under the room's waste-valve rule; setup changes need it off.
            room.waste = str(attrs.get("waste") or "").strip()
            # each AC and dehumidifier the room maps, read only for the runoff estimator (runoff_balance.py)
            room.hvac_units = [str(e) for key in ("ac_entities", "dehumidifier_entities")
                               for e in (attrs.get(key) or []) if isinstance(e, str) and e]
            # the room's climate sensors, read only for the water-and-VPD record (sensing.py)
            room.climate = {k: str(attrs.get(k) or "").strip() for k in ("vpd_sensor", "temperature_sensor",
                                                                         "humidity_sensor")}
            self._adopt_feed_calibration(room, attrs)  # the feed probes' calibration (R4): needs no adoption
            saved = (getattr(self, "_saved_room_blocks", {}).get(room.slug) or {}).get("_setup")
            another_room = self._is_another_room(room, attrs, saved)
            revision = attrs.get("setup_revision", 0)
            if type(revision) is not int or revision <= getattr(
                room, "setup_revision", 0
            ):
                continue
            room._setup_pending = "Setup changed; disarm current and requested engine flags and verify hardware OFF"
            try:
                fingerprint = self._setup_fingerprint(attrs, room)
                resuming = (
                    getattr(room, "setup_revision", 0) == 0
                    and not another_room  # a different room is gated, however alike it looks
                    and isinstance(saved, dict)
                    and type(saved.get("revision")) is int
                    and saved["revision"] == revision
                    and saved.get("fingerprint") == fingerprint
                )
                active = attrs.get("active", True)
                zone_ids = attrs.get(
                    "active_zone_ids",
                    list(range(1, int(attrs.get("num_zones", 0)) + 1)),
                )
                if (
                    type(active) is not bool
                    or not isinstance(zone_ids, list)
                    or any(type(z) is not int or not 1 <= z <= 64 for z in zone_ids)
                ):
                    raise ValueError("Invalid setup active zone list")
                valves = {int(k): v for k, v in (attrs.get("valves") or {}).items()}
                desired_hw = with_plumbing({
                    "pump": attrs.get("pump"),
                    "mainline": attrs.get("mainline"),
                    "valves": valves,
                }, attrs)
                desired_flag = attrs.get("enable_flag") or room.enable_flag
                hardware = set(self._hardware_entities(room)) | {
                    v
                    for v in [
                        desired_hw["pump"],
                        desired_hw["mainline"],
                        *valves.values(),
                    ]
                    if v
                }
                flags = {room.enable_flag, desired_flag}
                if (
                    room.prefix == ""
                    and room.enable_flag == _C.LEGACY_ENABLE_FLAG
                    and desired_flag == "switch.crop_steering_engine_enabled"
                    and _C.ha_get(room.enable_flag)[0] is None
                ):
                    flags.discard(
                        room.enable_flag
                    )  # absent legacy helper on a fresh setup
                armed = sorted(flag for flag in flags if _C.ha_get(flag)[0] != "off")
                running = sorted(e for e in hardware if _C.hw_get(e)[0] != "off")
                if running or (armed and not resuming):
                    if active:  # an archived room is meant to stay dry: no noise about it
                        self._alert(
                            f"setup_{room.slug}",
                            "CS-201",
                            "setup change on hold, no shots",
                            (f"The controller loads the setup of this room (revision {revision}) again "
                             "after a restart" if resuming else
                             f"The room has a changed setup (revision {revision})")
                            + ". The room gets no shots until the controller applies the setup. "
                            "The controller applies it only while these are "
                            f"OFF: {', '.join(running if resuming else armed + running)}. Set them "
                            "to off. Then wait for this alert to "
                            f"clear (up to {int(getattr(self, 'rediscover_seconds', 300))} s)"
                            + (". Then the room continues as before." if resuming
                               else ". Then set the kill switch to on again."),
                            room=room,
                        )
                    continue
                if active and any(not valves.get(z) for z in zone_ids):
                    raise ValueError("Active setup has a zone without a valve")
                zones = {
                    z: {
                        "vwc": f"sensor.crop_steering_{room.prefix}vwc_zone_{z}",
                        "ec": f"sensor.crop_steering_{room.prefix}ec_zone_{z}",
                    }
                    for z in zone_ids
                }
                for zone in zones:
                    if zone not in room.state:
                        saved = (
                            getattr(self, "_saved_room_blocks", {}).get(room.slug) or {}
                        ).get(str(zone))
                        room.state[zone] = self._apply_saved_zone(
                            self._fresh_zone(), saved
                        )
                room.zones, room.hw, room.enable_flag = zones, desired_hw, desired_flag
                room.feed_ec_sensor = attrs.get("feed_ec_sensor") or ""
                room.feed_ph_sensor = attrs.get("feed_ph_sensor") or ""
                room.setup_active, room.setup_revision = active, revision
                room._setup_fingerprint_adopted = fingerprint
                room._setup_entry_id = self._entry_id(attrs) or getattr(room, "_setup_entry_id", None)
                room._setup_pending = None
                _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_setup_{room.slug}")
                self._alerted.pop(f"setup_{room.slug}", None)
                self._fused_id_cache = {
                    key: value
                    for key, value in self._fused_id_cache.items()
                    if key[0] != room.prefix
                }
                self._save_state()
                _C.log(
                    f"room '{room.slug}' setup revision {revision} "
                    + ("resumed after restart (unchanged since it was adopted; hardware verified OFF)"
                       if resuming and armed else "adopted with verified OFF hardware")
                )
            except (TypeError, ValueError, KeyError) as error:
                room._setup_pending = f"Invalid setup descriptor: {error}"

    def _serialize_zone(self, s):
        ls, lpc, les, ldr, esa = (
            s.get("last_shot"),
            s.get("last_phase_change"),
            s.get("last_ec_steer"),
            s.get("last_daily_reset"),
            s.get("ec_settled_at"),
        )
        return {
            "phase": s.get("phase"),
            "peak": s.get("peak"),
            "room_avg": bool(s.get("room_avg")),
            "peak_prev": s.get("peak_prev"),
            "fc_follow": s.get("fc_follow"),
            "plan_follow": s.get("plan_follow"),
            "p1_reached": bool(s.get("p1_reached")),
            "p1_peak_before": s.get("p1_peak_before"),
            "p1_extra": int(s.get("p1_extra") or 0),
            "capped_in_a_row": int(s.get("capped_in_a_row") or 0),
            "max_run_latch": s.get("max_run_latch"),
            "p1_settled_before": s.get("p1_settled_before"),
            "p1_expected_rise": s.get("p1_expected_rise"),
            "p1_flat": int(s.get("p1_flat") or 0),
            "p1_stall": s.get("p1_stall"),
            "ec_flushing": bool(s.get("ec_flushing")),
            "shots": s.get("shots"),
            "daily_vol": s.get("daily_vol"),
            "water_history": s.get("water_history"),
            "water_history_legacy_excluded_l": s.get("water_history_legacy_excluded_l", 0.0),
            "learn": s.get("learn"),
            "ec_smooth": s.get("ec_smooth"),
            "ec_settled": s.get("ec_settled"),
            "ec_settled_at": esa.isoformat() if isinstance(esa, _C.datetime) else None,
            "ec_offset": float(s.get("ec_offset") or 0.0),
            "last_shot": ls.isoformat() if isinstance(ls, _C.datetime) else None,
            "last_shot_is_anchor": bool(s.get("last_shot_is_anchor")),
            "last_phase_change": lpc.isoformat() if isinstance(lpc, _C.datetime) else None,
            "last_ec_steer": les.isoformat() if isinstance(les, _C.datetime) else None,
            "last_daily_reset": ldr.isoformat() if isinstance(ldr, date) else None,
            "plateau_hist": s.get("plateau_hist") or [],
            "night_hist": s.get("night_hist") or [],
            "night": s.get("night"),
            "vmax_wetup": list(s.get("vmax_wetup") or []),
            "rescue_misses": int(s.get("rescue_misses") or 0),
            "rescue_check": s.get("rescue_check"),
            "on_failures": s.get("on_failures"),
            "water_vpd": s.get("water_vpd"),
            "day_hist": s.get("day_hist") or [],
            "day_acc": s.get("day_acc"),
            "day_out": s.get("day_out") or [],
        }

    def _save_state(self):
        # Preserve undiscovered rooms and unknown metadata/zones. A descriptor going
        # missing must never delete counters or erase a latched shared-hardware hold.
        out = dict(getattr(self, "_saved_room_blocks", {}))
        self._unsaved_rooms = {}  # slug -> the error: what this save could not write (see _loop_room)
        for room in self.rooms:
            try:  # one room's state that cannot be saved must not stop every room's save
                prior = out.get(room.slug)
                block = dict(prior) if isinstance(prior, dict) else {}
                block.update(
                    {str(z): self._serialize_zone(s) for z, s in room.state.items()}
                )
                if getattr(room, "strategy_required", False):
                    block["_strategy_required"] = True
                else:
                    block.pop("_strategy_required", None)
                if getattr(room, "journal_backfill", False):  # inside the room's block: a top-level key reads as a room
                    block["_journal_backfill"] = 1
                else:  # sent again after the outbox dropped some of it (_journal_backfill)
                    block.pop("_journal_backfill", None)
                if room.hardware_fault:
                    block["_hardware_fault"] = room.hardware_fault
                else:
                    block.pop("_hardware_fault", None)
                if getattr(room, "shot_inflight", None):
                    block["_shot_inflight"] = room.shot_inflight
                else:
                    block.pop("_shot_inflight", None)
                if hasattr(room, "_room_active_known"):
                    block["_room_active"] = room._room_active_known
                if getattr(room, "_lights_last_read", None):
                    block["_lights"] = list(room._lights_last_read)
                waste_rule = getattr(room, "_waste_rule_known", None)
                if waste_rule in ("Off", _C.WASTE_CHECK, _C.WASTE_CLOSE):
                    block["_waste_rule"] = waste_rule
                if room.tank_drawdown["base_pct"] is not None:  # only once a level has been read
                    block["_tank"] = room.tank_drawdown
                estimate = getattr(room, "tank_estimate", None) or {}
                if estimate.get("filled_at"):  # only once the tank has been marked filled
                    block["_tank_estimate"] = estimate
                runoff = getattr(room, "_runoff", None)
                if runoff and runoff_balance.has_data(runoff):  # only once the estimator has recorded something
                    block["_runoff"] = runoff
                else:
                    block.pop("_runoff", None)
                if getattr(room, "_dim", None):
                    block["_dim"] = room._dim
                else:
                    block.pop("_dim", None)
                if getattr(room, "_irrigation_mode", None):  # only once a zone's select has been read
                    block["_irrigation_mode"] = dict(room._irrigation_mode)
                if getattr(room, "_feed_calibration", None):
                    block["_feed_calibration"] = {q: dict(f) for q, f in room._feed_calibration.items()}
                else:
                    block.pop("_feed_calibration", None)
                if getattr(room, "_off_since", None):
                    block["_room_off_since"] = room._off_since.isoformat()
                else:
                    block.pop("_room_off_since", None)
                adherence = plan_adherence.dump(getattr(room, "_adherence", None) or plan_adherence.fresh(), _C.datetime.now().date())
                if adherence:
                    block["_adherence"] = adherence
                else:
                    block.pop("_adherence", None)
                if getattr(room, "_setup_fingerprint_adopted", None):  # else keep whatever was saved
                    block["_setup"] = {
                        "revision": room.setup_revision,
                        "fingerprint": room._setup_fingerprint_adopted,
                    }
                    if getattr(room, "_setup_entry_id", None):  # which room it was (see _is_another_room)
                        block["_setup"]["entry_id"] = room._setup_entry_id
                json.dumps(block)  # what json.dump below would refuse, refused here, for this room only
            except Exception as e:
                _C.log("state save failed", room.slug, e, "- its last saved state is kept")
                self._unsaved_rooms[room.slug] = f"{type(e).__name__}: {e}"
                continue
            out[room.slug] = block
        try:
            tmp = self._state_path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(out, fh)
            os.replace(tmp, self._state_path)
            self._saved_room_blocks = out
            return True
        except OSError as e:
            _C.log("state save failed", e)
            return False

    def _restore_unsaved_room(self, room):
        """The room's state could not be saved (_save_state): this pass stops with an error (CS-212).

        Its last saved block is loaded back, as at start-up, so the next pass runs. What only memory holds
        and must not be lost stays: a hardware hold, an in-flight record, and, zone by zone, the newer of
        the shot and water counters (_keep_newer_shots: never less water or an older last shot, so neither
        the daily cap nor the shot interval is lifted). With no saved block to go back to, or when what
        memory must keep is itself what cannot be saved, nothing is pretended: the room stays stopped until
        its state saves or the controller restarts."""
        self._save_state()  # it may save now
        error = self._unsaved_rooms.get(room.slug)
        if not error:
            return
        stopped = "the room stays stopped until it saves or the controller restarts"
        if not isinstance(getattr(self, "_saved_room_blocks", {}).get(room.slug), dict):
            raise RuntimeError(f"the state of this room cannot be saved ({error}), and there is no saved state "
                               f"to go back to: {stopped}")
        fault, inflight = room.hardware_fault, getattr(room, "shot_inflight", None)
        memory = {z: s for z, s in room.state.items() if isinstance(s, dict)}
        self._load_room_state(room)
        room.hardware_fault = room.hardware_fault or fault
        room.shot_inflight = room.shot_inflight or inflight
        for z, mem in memory.items():
            if z in room.state:
                self._keep_newer_shots(mem, room.state[z])
        self._save_state()
        if self._unsaved_rooms.get(room.slug):
            raise RuntimeError(f"the state of this room cannot be saved ({self._unsaved_rooms[room.slug]}), "
                               f"even on its last saved state: {stopped}")
        raise RuntimeError(f"the state of this room could not be saved ({error}); its last saved state "
                           "was loaded back, and the room runs again next pass")

    @staticmethod
    def _keep_newer_shots(mem, s):
        """Into the zone `s` loaded back from the saved block, what memory `mem` has that is newer: the later
        last shot, and the day's counters (memory's whole, when its day is newer; the larger, on the same
        day), and each grow-day's larger water. A value of the wrong type in memory is not kept."""
        def number(v):
            return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0

        shot = mem.get("last_shot")
        if isinstance(shot, _C.datetime) and (not isinstance(s.get("last_shot"), _C.datetime) or shot > s["last_shot"]):
            s["last_shot"] = shot
            s["last_shot_is_anchor"] = bool(mem.get("last_shot_is_anchor"))
        reset, saved_reset = mem.get("last_daily_reset"), s.get("last_daily_reset")
        if type(reset) is date and (type(saved_reset) is not date or reset > saved_reset):
            s["last_daily_reset"] = reset  # a new day in memory: its counters, not the saved day's
            s["daily_vol"] = mem.get("daily_vol") if number(mem.get("daily_vol")) else s["daily_vol"]
            s["shots"] = mem.get("shots") if number(mem.get("shots")) else s["shots"]
        elif reset == saved_reset:
            for key in ("daily_vol", "shots"):
                if number(mem.get(key)) and mem[key] > (s.get(key) or 0):
                    s[key] = mem[key]
        days = {item["grow_day"]: item for item in s.get("water_history") or []}
        for item in mem.get("water_history") or []:
            if (isinstance(item, dict) and isinstance(item.get("grow_day"), str) and number(item.get("litres"))
                    and item["litres"] > days.get(item["grow_day"], {}).get("litres", -1)):
                days[item["grow_day"]] = {"grow_day": item["grow_day"], "litres": float(item["litres"]),
                                          "complete": item.get("complete") is True}
        if days:
            s["water_history"] = [days[d] for d in sorted(days)[-7:]]
