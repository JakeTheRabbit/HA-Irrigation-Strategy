"""Auto-setpoints learning, FC/plan following, step bounds, and grow-day recording."""

from __future__ import annotations

from crop_steering_engine.defaults import CONTROLLER_FALLBACKS as FALLBACK
from datetime import date
from datetime import timedelta
from room_model import _profile
import auto_setpoints
import curve_tracker
import day_summary
import math
import phase_options
import plan_follow
import uuid

_C = None


def _bind(controller_module):
    """Bind the parent controller module so monkeypatched helpers/constants resolve dynamically."""
    global _C
    _C = controller_module


class AutoSetpointsGrowDayMixin:
    def _auto_tick(self, room, zone, snap, p, lights_on, now):
        """Learn this zone from its own shots every loop. Rewrite its targets only when the room's
        opt-in switch is on, only on its own per-zone numbers, never while a grow plan owns the room,
        and never one that the AI assistant's Setpoints judge owns."""
        st = room.state[zone]
        if not isinstance(st.get("learn"), dict):
            st["learn"] = auto_setpoints.fresh()
        learn = st["learn"]
        st["last_vwc"] = snap.vwc
        auto_setpoints.new_day(learn, self._grow_day_start(room, now).isoformat(), snap.vwc)
        auto_setpoints.tick(learn, snap.vwc, st["phase"], now.timestamp(), lights_on,
                            snap.dryback_rate, self._minutes_since_shot(st, now))
        enabled = self._on(f"switch.crop_steering_{room.prefix}auto_setpoints", False)
        planned = bool(getattr(room, "strategy_required", False))
        # Each lever has one writer. With the AI assistant's Setpoints judge running, the P2 shot size and re-water threshold
        # are its own (brain_bridge) and this learner writes the rest. Writing nothing at all under the judge left
        # nobody on the P1 target: zone 2 sat at 29.5 under a probe reading 44 % and never ramped (4 Oct 2026).
        judged = _C.brain_bridge.judge_levers(self, room)
        # With the room's set_targets_from_achievable power on and the brain able to act, the AI assistant sets the
        # peak target, field capacity, re-water threshold and rescue floor itself: the learner's ladder (and the
        # follower of the highest readings) steps aside for them, and comes back when the power is off.
        owned = _C.brain_bridge.targets_owned(self, room)
        if owned != room.__dict__.setdefault("_targets_owned", {}).get(zone, False):
            room._targets_owned[zone] = owned
            _C.log(f"[{room.slug}] Z{zone} " + ("the AI assistant sets the peak target, field capacity and re-water "
                                            "threshold itself (the owner's power): the learner's ladder steps aside"
                                            if owned else "the learner's ladder is back on the peak target, field "
                                            "capacity and re-water threshold"))
        writes = enabled and not planned
        stall = None
        note = stop = None  # today's plan: what the dryback gets, and when maintenance shots stop for it
        was = learn["outcome"]
        outcome = auto_setpoints.ramp_outcome(learn, st["phase"])
        if outcome != was:
            _C.log(f"[{room.slug}] Z{zone} P1 ramp outcome: {outcome} (peak {learn['peak']})")
            if outcome == "suspect":
                self._alert(f"auto_{room.slug}_z{zone}", "CS-404", "automatic targets paused",
                            "The controller paused the automatic changes to the targets of this zone, "
                            f"because the ramp of this morning was not correct: {auto_setpoints.frozen_reason(learn)}. "
                            "The shots continue with the current targets. The controller examines the "
                            "ramp again the next morning.",
                            room=room, zone=zone)
            self._save_state()
        if writes:
            current = {
                "p1_target_vwc": p.p1_target, "field_capacity": p.field_capacity,
                "p2_vwc_threshold": self._zone_num(room, zone, "p2_vwc_threshold", FALLBACK["p2_vwc_threshold"], optional=True),
                "p3_emergency_vwc_threshold": p.p3_emergency_floor, "p2_shot_size": p.p2_shot_size,
            }
            h = now.hour + now.minute / 60.0
            ctx = dict(
                lights_on_h=room.lights_on_hour, lights_off_h=room.lights_off_hour,
                minutes_since_lights_on=((h - room.lights_on_hour) % 24) * 60.0 if lights_on else None,
                shots_today=st["shots"], dryback_pct=p.dryback_target, p0_wait_min=p.p0_max_wait_min,
                p1_shot_pct=p.p1_initial, p1_gap_min=p.p1_time_between_min,
                start_vwc=learn["ramp_start"] if learn["ramp_start"] is not None else snap.vwc,
                generative=not self._veg(room, zone),
            )
            today = None if "p2_vwc_threshold" in judged else auto_setpoints.day_plan(learn, current, ctx)
            if today:
                note, stop = today[1].note, curve_tracker.clock(today[1].p2_stop_h)
            if owned:
                pass  # the AI assistant owns the ladder (brain_bridge.targets_owned): the learner writes none of it
            elif self._follow_fc(room, zone, p, now):
                pass  # the setpoints moved with the zone's highest readings; the learner acts on the next pass
            else:
                want = auto_setpoints.wanted(learn, current, snap.vwc, st["phase"], ctx, others=judged)
                for suffix in ("p1_target_vwc", "field_capacity"):  # the zone's highest readings set these
                    want.pop(suffix, None)
                stall = auto_setpoints.stalled(current, want)
                for suffix, value, _why in _C.setpoint_supervisor.writes(current, want):
                    value = self._step_bounded(room, zone, suffix, current[suffix], value, now)
                    if value is None:
                        continue
                    wrote = self._auto_write(room, zone, suffix, current[suffix], value, learn, now)
                    if wrote:
                        self._step_count(room, zone, suffix, current[suffix], value, now)
                    if (wrote
                            and suffix in ("p2_shot_size", "p2_vwc_threshold") and _C.brain_bridge.owns_setpoints(self)):
                        # the learner holds the judge's lever while the brain cannot act: not an edit by hand
                        _C.brain_bridge.learner_wrote(self, room, zone, suffix, current[suffix], value, now)
        state, attrs = auto_setpoints.status(learn, enabled, stall, note, stop)
        if enabled and planned:
            state, attrs["frozen_reason"] = "frozen", "an armed grow plan owns this room's targets"
        who = dict.fromkeys(auto_setpoints.MANAGED, "Auto setpoints learner")
        who["p1_target_vwc"] = "the zone's highest reading of the grow-day before"
        who["field_capacity"] = "the zone's highest reading of this grow-day or the one before"
        who.update(dict.fromkeys(judged, "the AI assistant's Setpoints judge, one notch a night"))
        if owned:  # the owner's power: the AI assistant sets the ladder and the rescue floor itself
            who.update(dict.fromkeys(("p1_target_vwc", "field_capacity", "p2_vwc_threshold",
                                      "p3_emergency_vwc_threshold"), "the AI assistant, with the owner's power"))
        number = f"number.crop_steering_{room.prefix}zone_{zone}_"
        attrs.update(
            # the hourly P2 check is retired: its keys stay for one release, for dashboards that read them; its saved
            # last answer and change are not shown, as nothing clears them at lights-on any more
            jev="disabled", jev_last=None, jev_changed_today=None,
            working_peak_adjust=learn["peak_adj"],
            updated=now.isoformat(), engine=_C.PRODUCT, friendly_name=f"Zone {zone} auto setpoints",
            managed=[number + s for s in who], managed_by={number + s: w for s, w in who.items()},
        )
        _C.ha_set(f"sensor.crop_steering_{room.prefix}zone_{zone}_auto_setpoints", state, attrs)

    def _vwc_maxima(self, st):
        """-> (field capacity, P1 target) from the zone's highest readings, or (None, None) until a lights-on has
        kept a day before.

        `fc_follow["peak"]` is the highest VWC since this grow-day's lights-on that the follower counts (_count_peak);
        `peak_prev` is the grow-day before's, kept at lights-on. Field capacity is the higher of the two; the P1 target
        is the day before's. Until the first lights-on after the update keeps one, nothing is written: the grow-day in
        progress is no stand-in for it (observed on a production room, 6 Oct 2026, updated after lights-on: a zone's
        ramp stopped at its shot limit at 51.4, and field capacity followed it down from 67.5)."""
        prev = st.get("peak_prev")
        if prev is None or prev <= 0.0:
            return None, None
        return max((st.get("fc_follow") or {}).get("peak") or 0.0, prev), prev

    @staticmethod
    def _count_peak(st, snap):
        """The follower counts this reading toward the grow-day's highest. Only trusted readings come here (a blind or
        distrusted probe never does); a zone held as backed up (CS-310) does not count for the rest of its grow-day,
        what it read before the rise was caught included."""
        fc = st["fc_follow"]
        if snap.backed_up:
            fc["peak"] = None
        elif fc["peak"] is not None and snap.vwc > fc["peak"]:
            fc["peak"] = snap.vwc

    @staticmethod
    def _keep_day_peak(st):
        """Lights-on: the grow-day's counted peak becomes the day before's. A day with none (blind all day, or a CS-310
        day) keeps the one before."""
        fc = st["fc_follow"]
        if fc["peak"]:
            st["peak_prev"] = fc["peak"]
        fc["peak"] = 0.0

    def _recording_days(self, room, now):
        """The room's Record grow days switch, read once a pass (off when it cannot be read)."""
        seen = room.__dict__.get("_record_days")
        if seen is None or seen[0] != now:
            seen = room._record_days = (now, self._on(f"switch.crop_steering_{room.prefix}record_grow_days", False))
        return seen[1]

    def _observe_grow_day(self, room, zone, st, snap, now):
        try:
            if not self._recording_days(room, now):
                day_summary.stop(st)
                return
            if snap is None:
                return
            day = self._grow_day_start(room, now).isoformat()
            stall = st.get("p1_stall")

            def recent(at):
                return isinstance(at, _C.datetime) and (now - at).total_seconds() < 600

            day_summary.observe(
                st, day=day, now=now, vwc=snap.vwc, ec=snap.ec,
                feed_ec=getattr(room, "_feed_last_good_value", None)
                if recent(getattr(room, "_feed_last_good_time", None)) else None,
                feed_ph=getattr(room, "_feed_ph_last_good", None)
                if recent(getattr(room, "_feed_ph_last_good_time", None)) else None,
                stalled=isinstance(stall, dict) and stall.get("day") == day)
        except Exception as e:  # a record never stops the room being decided and watered
            _C.log("grow-day summary error", room.slug, zone, e)

    def _grow_day_shot(self, room, zone, kind, litres, now):
        try:
            if litres > 0 and self._recording_days(room, now):
                day_summary.shot(room.state[zone], day=self._grow_day_start(room, now).isoformat(), now=now,
                                 kind=kind, litres=litres)
        except Exception as e:
            _C.log("grow-day summary error", room.slug, zone, e)

    def _close_grow_day(self, room, zone, st, now, p=None):
        """Lights-on: the grow-day that ended, summarised and queued for Home Assistant (_send_grow_days)."""
        try:
            if not st.get("day_acc"):
                return
            if not self._recording_days(room, now):
                day_summary.stop(st)
                return
            ended = st.get("last_daily_reset")
            day = ended.isoformat() if isinstance(ended, date) else st["day_acc"]["day"]
            targets = {k: getattr(p, k, None) for k in ("p1_target", "field_capacity", "p2_threshold", "dryback_target",
                                                        "p3_emergency_floor", "max_daily_volume", "ec_target_p2")}
            info = {
                "zone": zone,
                "lights": {"on": room.lights_on_hour, "off": room.lights_off_hour},
                "plant_count": self._zone_num(room, zone, "plant_count", FALLBACK["plant_count"]),
                "mode": "Vegetative" if self._veg(room, zone) else "Generative",
                "targets": {k: v for k, v in targets.items()
                            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)},
                "litres": st.get("daily_vol"),
                "plan_day": (getattr(room, "strategy_snapshot", None) or {}).get("grow_day"),
                "day_start": _C.datetime.combine(date.fromisoformat(day), _C.datetime.min.time())
                + timedelta(hours=room.lights_on_hour),
            }
            summary = day_summary.close(st, day=day, now=now, info=info)
            if summary is not None:
                room._grow_days_due = True
                _C.log(f"[{room.slug}] Z{zone} grow-day {day} summarised: {summary['litres']:g} L, "
                    f"{sum(summary['shots'].values())} shot(s)" + (" (partial)" if summary["partial"] else ""))
        except Exception as e:
            _C.log("grow-day summary error", room.slug, zone, e)

    def _sample_probes(self, room, now):
        """Every probe behind each zone, read in one request every GROW_DAY_PROBE_S, for the summaries."""
        last = room.__dict__.get("_probes_sampled")
        if last is not None and (now - last).total_seconds() < _C.GROW_DAY_PROBE_S:
            return
        room._probes_sampled = now
        states = {s.get("entity_id"): s for s in _C.ha_get_all() if isinstance(s, dict)}
        day = self._grow_day_start(room, now).isoformat()
        for zone in room.zones if states else ():
            rows = []
            for kind in ("vwc", "ec"):
                fused = states.get(self._fused_id(room.prefix, kind, zone, room.zones[zone].get(kind))) or {}
                attrs = fused.get("attributes") or {}
                used = [x for x in attrs.get("used") or [] if isinstance(x, str)]
                aside = attrs.get("excluded") if isinstance(attrs.get("excluded"), dict) else {}
                for pid in used + [x for x in aside if isinstance(x, str) and x not in used]:
                    probe = states.get(pid) or {}
                    pa = probe.get("attributes") or {}
                    try:
                        value = float(probe.get("state"))
                    except (TypeError, ValueError):
                        value = None
                    rows.append((kind, pid, pa.get("row_label") or pa.get("friendly_name"), pa.get("unit_of_measurement"), value, pid in used))
            if rows:
                day_summary.probes(room.state[zone], day=day, now=now, readings=rows)

    def _send_grow_days(self, room, now):
        """The summaries not yet taken, sent in one call (crop_steering.grow_day_record): at lights-on, else
        every GROW_DAY_PROBE_S while any wait. An integration without the service keeps them waiting, the
        newest day_summary.KEEP grow-days, and the log says so once."""
        try:
            if self._recording_days(room, now):
                self._sample_probes(room, now)
            pending = {z: list(room.state[z].get("day_out") or []) for z in room.zones}
            days = [s for rows in pending.values() for s in rows]
            if not days:
                return
            last = room.__dict__.get("_grow_days_tried")
            due = room.__dict__.pop("_grow_days_due", False)
            if not due and last is not None and (now - last).total_seconds() < _C.GROW_DAY_PROBE_S:
                return
            room._grow_days_tried = now
            status, _answer = _C.ha_service_response(
                "crop_steering", "grow_day_record", {"room_id": f"room:{room.prefix}", "days": days})
            if status is not None and 200 <= status < 300:
                for z, rows in pending.items():
                    day_summary.taken(room.state[z], [s.get("date") for s in rows])
                self._save_state()
                room._grow_days_refused = False
                _C.log(f"[{room.slug}] {len(days)} grow-day summary(ies) recorded in Home Assistant")
            elif not room.__dict__.get("_grow_days_refused"):
                room._grow_days_refused = True
                _C.log(f"[{room.slug}] Home Assistant did not take the grow-day summaries (HTTP {status}): kept, the "
                    f"newest {day_summary.KEEP} grow-days, and sent again later. An integration older than this "
                    "controller has no grow-day store: update it.")
        except Exception as e:
            _C.log("grow-day summary error", room.slug, e)

    def _follow_fc(self, room, zone, p, now):
        """The zone's setpoints follow its own highest readings -> True when anything was written.

        The rule (adopted 6 Oct 2026): the P1 target is the highest reading the zone reached the day before, field
        capacity rises as the probe's readings do, and the P2 dryback and the rescue floor move with field capacity,
        all without the operator having to do it. So:
          - field capacity = the highest reading of this grow-day or the one before (_vwc_maxima);
          - the P1 target = the highest reading of the grow-day before;
          - when field capacity moves by FC_SHIFT_MIN or more, the P2 re-water threshold moves by the same points, so
            the dryback under full keeps its size. The AI assistant's Setpoints judge takes a moved threshold as the new centre of
            its range (brain_bridge).
        Bounded, as following its own readings feeds a drifting probe back into the ladder (a 15-20 point flood jump
        dragged the whole ladder with it): each setpoint moves at most FC_STEP_MAX points a grow-day, counted from
        where it stood, so an operator's edit is moved from, never undone. The readings counted are the trusted
        ones outside a CS-310 day (_count_peak), and a zone without a usable probe is not followed at all. The
        rescue (P3 emergency) floor is the operator's and never moves (DB-04).
        Nothing is written that would leave the ladder inverted (rescue + 3 <= threshold < P1 target <= field
        capacity): then field capacity alone moves if that is valid, else nothing. Within the engine's bounds and each
        number's own min and max, which Home Assistant enforces. The ladder is written from the top when it moves up
        and from the bottom when it moves down, so it holds after every write, and a refused write stops the rest.
        Only under the room's Auto setpoints switch, never while a grow plan owns it."""
        if not self._on(f"switch.crop_steering_{room.prefix}auto_setpoints", False):
            return False
        if getattr(room, "strategy_required", False):
            return False
        st = room.state[zone]
        seen, yday = self._vwc_maxima(st)
        if seen is None:
            return False
        thr = self._zone_num(room, zone, "p2_vwc_threshold", None, optional=True)
        if thr is None:
            return False
        follow = st["fc_follow"]
        day = self._grow_day_start(room, now).isoformat()
        limit = self._step_limit(room)
        phase_options.step_left(follow, day, "field_capacity", limit)  # a new grow-day starts the ledger afresh
        used = follow["used"]

        def bounded(suffix, old, value):
            lo, hi = _C.setpoint_supervisor.BOUNDS[suffix]
            attrs = _C.ha_get(f"number.crop_steering_{room.prefix}zone_{zone}_{suffix}")[1] or {}
            try:
                lo = max(lo, float(attrs["min"]))
            except (KeyError, TypeError, ValueError):
                pass
            try:
                hi = min(hi, float(attrs["max"]))
            except (KeyError, TypeError, ValueError):
                pass
            left = max(0.0, limit - used.get(suffix, 0.0))  # what is left of this grow-day's step
            return round(max(lo, old - left, min(hi, old + left, value)), 1)

        fc = bounded("field_capacity", p.field_capacity, seen)
        target = bounded("p1_target_vwc", p.p1_target, min(yday, fc))
        delta = round(fc - p.field_capacity, 1)
        new_thr = bounded("p2_vwc_threshold", thr, thr + delta) if abs(delta) >= _profile(room)["fc_shift_min"] else thr
        rescue = p.p3_emergency_floor
        if rescue + 3.0 <= new_thr < target <= fc:
            writes = [("field_capacity", p.field_capacity, fc), ("p1_target_vwc", p.p1_target, target),
                      ("p2_vwc_threshold", thr, new_thr)]
            if delta < 0:
                writes.reverse()
        elif rescue + 3.0 <= thr < p.p1_target <= fc:
            writes = [("field_capacity", p.field_capacity, fc)]
        else:
            return False
        learn = st["learn"] if isinstance(st.get("learn"), dict) else {}
        wrote = False
        for suffix, old, value in writes:
            if abs(value - old) >= 0.05:
                if not self._auto_write(room, zone, suffix, old, value, learn, now, by="auto (highest reading)"):
                    break  # refused: what is still to move waits for the next loop, the ladder holds
                used[suffix] = round(used.get(suffix, 0.0) + abs(value - old), 1)
                wrote = True
                if suffix == "p2_vwc_threshold" and _C.brain_bridge.owns_setpoints(self):
                    try:  # the judge's range follows field capacity while the learner holds its levers
                        _C.brain_bridge.fc_moved(self, room, zone, old, value, now)
                    except Exception as e:
                        _C.log("brain fc error", room.slug, zone, e)
        if wrote:
            self._save_state()
        return wrote

    def _plan_follow(self, room, zone, st, now):
        """The plan follows the probe (plan_follow.decide): once a grow-day after the zone's ramp, move its VWC offset
        on the running plan (crop_steering.strategy_zone_offset), read the plan back and say so (CS-714).
        -> True when an offset was set and read back. Only under the room's Auto setpoints switch or its
        set_targets_from_achievable power, never while Pause AI changes runs, and never for a zone the plan holds on
        an earlier day (its probe stale) or one with no trusted reading this pass (it never comes here)."""
        rec = st.setdefault("plan_follow", plan_follow.fresh())
        day = self._grow_day_start(room, now).isoformat()
        if rec["checked"] == day or st.get("phase") not in ("P2", "P3"):
            return False
        state, attrs = getattr(room, "_strategy_raw", None) or (None, {})
        if state != "active" or (getattr(room, "strategy_snapshot", None) or {}).get("error"):
            return False
        if not (self._on(f"switch.crop_steering_{room.prefix}auto_setpoints", False)
                or self._on(f"switch.crop_steering_{room.prefix}ai_power_set_targets_from_achievable", False)):
            return False
        if self._no_touch_until(room, now) is not None:
            return False
        row = next((r for r in attrs.get("zones") or [] if isinstance(r, dict) and r.get("zone_id") == zone), None)
        if (row is None or row.get("status") != "active" or row.get("held")
                or row.get("applied_day", attrs.get("grow_day")) != attrs.get("grow_day")):
            return False
        params, base = row.get("parameters") or {}, row.get("vwc_base") or {}
        try:
            offset = float(row.get("vwc_offset") or 0.0)
            p1 = float(params["p1_target_vwc"])
            fc = float(params.get("field_capacity", p1))
            base_fc = float(base.get("field_capacity", base.get("p1_target_vwc", fc - offset)))
        except (KeyError, TypeError, ValueError):
            return False
        rec["checked"] = day
        got = plan_follow.decide(rec["days"], p1, fc, base_fc, offset)
        if got is None:
            self._save_state()
            return False
        peaks = ", ".join(f"{x:g}" for x in got["peaks"])
        n = len(got["peaks"])
        days = "the last clean grow-day" if n == 1 else f"the last {n} clean grow-days"
        reason = (("P1 target out of reach" if got["why"] == "unreachable" else "peaks over field capacity")
                  + f": {'peak' if n == 1 else 'peaks'} {peaks}% on {days}")
        status, _answer = _C.ha_service_response("crop_steering", "strategy_zone_offset", {
            "room_id": f"room:{room.prefix}", "zone_id": zone, "offset": got["offset"], "reason": reason})
        self._save_state()
        landed = next((r for r in (_C.ha_get(self._cs(room, "sensor", "strategy_plan"))[1] or {}).get("zones") or []
                       if isinstance(r, dict) and r.get("zone_id") == zone), {})
        try:
            read_back = float(landed.get("vwc_offset") or 0.0)
        except (TypeError, ValueError):
            read_back = None
        if not (status is not None and 200 <= status < 300) or read_back is None or abs(
                read_back - got["offset"]) > 0.05:
            _C.log(f"[{room.slug}] Z{zone} plan offset {offset:g} -> {got['offset']:g} not applied (HTTP {status}, "
                f"read back {read_back}): tried again next grow-day")
            return False
        _C.log(f"[{room.slug}] Z{zone} plan offset {offset:g} -> {got['offset']:g}: {reason}")
        new_p1 = (landed.get("parameters") or {}).get("p1_target_vwc")
        if got["why"] == "unreachable":
            words = (f"its P1 target was {got['gap']:g} points over that, more than the "
                     f"{plan_follow.UNREACHABLE_PTS:g} points the zone is allowed to miss it by")
        else:
            words = (f"that was {got['gap']:g} points over its field capacity, more than the "
                     f"{plan_follow.OVERSHOOT_PTS:g} points it is allowed to go over")
        why_days = (f"one clean grow-day is enough when a zone is more than {plan_follow.BIG_GAP_PTS:g} points off"
                    if n == 1 else f"all {n} days agreed")
        self._alert(
            f"plan_follow_{room.slug}_z{zone}", "CS-714", "plan moved to follow the probe",
            f"The grow plan's VWC offset for this zone changed from {offset:+g} to {got['offset']:+g} points, a move "
            f"of {got['offset'] - offset:+g} points in one step. On {days} the zone peaked at {peaks}% (median "
            f"{got['median']:g}%), and {words} ({why_days}). The new offset puts field capacity "
            f"{plan_follow.HEADROOM_PTS:g} point over the median peak. It moves field capacity, the P1 target, the P2 "
            "threshold and the P3 emergency floor together, each inside its own limits and in order."
            + (f" The P1 target is now {new_p1:g}%." if isinstance(new_p1, (int, float)) else "")
            + "\n\nThe plan itself does not change. If the probe was moved, check that it sits well in the "
            "substrate. To undo the change, set the offset to 0 with crop_steering.strategy_zone_offset.",
            room=room, zone=zone, quiet=False)
        return True

    def _step_limit(self, room):
        """The room's Max setpoint move per day, in VWC points (inf: no limit); FC_STEP_MAX when it cannot be read
        (an integration older than the setting)."""
        value = self._num_or_none(f"number.crop_steering_{room.prefix}setpoint_max_step_per_day")
        return phase_options.step_limit(value, _C.FC_STEP_MAX)

    def _step_limit_all(self, room):
        """True when the room's daily limit also holds the AI assistant's targets power and the learner (the select's
        second option). A missing select, as on an older integration, is the follower only, as before."""
        state = _C.ha_get(f"select.crop_steering_{room.prefix}setpoint_step_limit_applies_to")[0]
        return state == phase_options.STEP_SCOPE_ALL

    def _step_allowance(self, room, zone, suffix, now):
        """What is left of today's allowance for a ladder setpoint when the room's limit holds the learner and the AI
        assistant too (the follower's ledger, shared), or None when it does not apply to `suffix` or to them."""
        if suffix not in _C.FC_LADDER or not self._step_limit_all(room):
            return None
        return phase_options.step_left(room.state[zone]["fc_follow"], self._grow_day_start(room, now).isoformat(),
                                       suffix, self._step_limit(room))

    def _step_bounded(self, room, zone, suffix, old, value, now):
        """A learner write of a ladder setpoint inside what is left of today's allowance (_step_allowance); None when
        nothing is left. Any other setpoint, or the limit holding the follower only, is returned as it came."""
        left = None if old is None else self._step_allowance(room, zone, suffix, now)
        if left is None:
            return value
        bounded = phase_options.clamp_step(float(old), float(value), left)
        return None if abs(bounded - float(old)) < 0.05 else bounded

    def _step_count(self, room, zone, suffix, old, value, now):
        """A written ladder move, counted on today's ledger when the room's limit holds the learner and the AI too."""
        if self._step_allowance(room, zone, suffix, now) is not None:
            phase_options.step_used(room.state[zone]["fc_follow"], suffix, float(value) - float(old))

    def _flush_episode(self, room, zone, st, snap, p, fire, reason):
        """Latch or clear the zone's EC flush episode (core: ZoneSnapshot.ec_flushing) after this pass's decision."""
        was = bool(st.get("ec_flushing"))
        now_on = phase_options.flushing(was, p.ec_flush_target, getattr(reason, "kind", None) if fire else None,
                                        snap.ec_settled, _C.ec_flush_goal(snap, p))
        if now_on != was:
            st["ec_flushing"] = now_on
            _C.log(f"[{room.slug}] Z{zone} EC flush " + (f"to {_C.ec_flush_goal(snap, p):.1f} started" if now_on
                                                       else "episode ended"))
            self._save_state()

    def _zone_bounded(self, room, zone, suffix, value):
        """`value` inside the engine's bounds for `suffix` and the zone number's own min and max (which Home
        Assistant enforces), rounded to 0.1."""
        lo, hi = _C.setpoint_supervisor.BOUNDS[suffix]
        attrs = _C.ha_get(f"number.crop_steering_{room.prefix}zone_{zone}_{suffix}")[1] or {}
        try:
            lo = max(lo, float(attrs["min"]))
        except (KeyError, TypeError, ValueError):
            pass
        try:
            hi = min(hi, float(attrs["max"]))
        except (KeyError, TypeError, ValueError):
            pass
        return round(max(lo, min(hi, value)), 1)

    def _number_range(self, room, zone, suffix):
        """(lowest, highest) a zone's own number takes: the engine's bounds for it, inside the entity's own min and
        max (Home Assistant refuses a write outside them). The only limit on an AI assistant power's values."""
        lo, hi = _C.setpoint_supervisor.BOUNDS.get(suffix, (float("-inf"), float("inf")))
        attrs = _C.ha_get(f"number.crop_steering_{room.prefix}zone_{zone}_{suffix}")[1] or {}
        try:
            lo = max(lo, float(attrs["min"]))
        except (KeyError, TypeError, ValueError):
            pass
        try:
            hi = min(hi, float(attrs["max"]))
        except (KeyError, TypeError, ValueError):
            pass
        return float(lo), float(hi)

    def _auto_write(self, room, zone, suffix, old, value, learn, now, by="auto", reason=None, expected=None,
                    ledger_id=None):
        """Write one per-zone number -> False when it was not written (no such number, or Home Assistant refused).
        `reason` and `expected`: why, and the result expected, for the room's setpoint change log (an AI assistant
        power's write names both). `ledger_id`: the AI assistant's ledger row the write carries out, named in the
        claim so the integration's target.changed carries it (its ai.outcome finds the change by it)."""
        entity = f"number.crop_steering_{room.prefix}zone_{zone}_{suffix}"
        if _C.ha_get(entity)[0] in (None, "unknown", "unavailable", ""):
            return False  # no per-zone number on this install: room-level values are the operator's, never ours
        written = room.__dict__.setdefault("_auto_written", {})
        last = written.get((zone, suffix))
        if last and last[0] == value and (now - last[1]).total_seconds() < 300:
            return True  # HA has not reflected the last write yet: do not spam it
        # Home Assistant sees only this app's token: name the writer first, for the room's setpoint
        # change log (the integration's setpoint_log.py). The brain's put-back is the safety writer.
        who = ("safety" if by.endswith("(put back)") else "brain" if by.startswith(("Jev", "AI "))
               else "learner")
        claim = {"entity_id": entity, "value": value, "who": who, "claim_id": uuid.uuid4().hex}
        if reason:
            claim["reason"] = str(reason)[:200]
        if expected:
            claim["expected"] = str(expected)[:200]
        if ledger_id:
            claim["ledger_id"] = str(ledger_id)
        if by.startswith(("Jev", "AI setpoints judge")) and who == "brain":
            # An AI change is an overlay that goes back by itself (the integration's overlays.py): at the
            # lights-on that ends the grow-day it is for. A night move (P3) is for the next grow-day.
            local = now.astimezone().replace(tzinfo=None) if now.tzinfo else now
            day = self._grow_day_start(room, local) + timedelta(days=2 if room.state[zone].get("phase") == "P3" else 1)
            on = _C.datetime.combine(day, _C.datetime.min.time()) + timedelta(hours=room.lights_on_hour)
            claim["expires"] = on.astimezone().isoformat(timespec="seconds")
        _C.ha_fire("crop_steering_setpoint_write", claim)
        if not _C.ha_call("number", "set_value", entity_id=entity, value=value):
            # Not written: take the claim back, or the operator writing this value next is taken for us.
            _C.ha_fire("crop_steering_setpoint_claim_cancel", {k: claim[k] for k in ("entity_id", "value", "who", "claim_id")})
            return False
        written[(zone, suffix)] = (value, now)
        self.__dict__.setdefault("_settings_noted", {})[entity] = (value, now)  # said here, not again
        learn["last_change"] = f"{now.strftime('%H:%M')} {suffix} {old:g} -> {value:g}"
        tag = "" if room.prefix == "" else f"{room.slug} "
        self._activity.insert(0, f"{now.strftime('%H:%M')} {tag}Z{zone} {by} {suffix} {old:g} -> {value:g}"[:120])
        _C.log(f"[{room.slug}] Z{zone} {by} {suffix} {old:g} -> {value:g}")
        return True
