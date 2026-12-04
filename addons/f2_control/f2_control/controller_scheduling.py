"""Journal outbox/backfill, supply pump queue, irrigation modes/timers, projection, and strategy plan handling."""

from __future__ import annotations

from crop_steering_engine import Reason
from crop_steering_engine.guards import order as supply_order
from crop_steering_engine.timers import _window as timer_window
from crop_steering_engine.timers import project as project_timer_program
from datetime import date
from datetime import timedelta
from datetime import timezone
from room_model import _phase_at
from room_model import _skipped_by
from room_model import _timer_reason
from room_model import _wall_clock
from room_model import shot_actor
from room_model import shot_priority
from strategy_runtime import merge_bridge
from strategy_runtime import parse_snapshot
from strategy_runtime import strategy_block
import guards
import json
import math
import os
import plan_adherence
import plan_follow

_C = None


def _bind(controller_module):
    """Bind the parent controller module so monkeypatched helpers/constants resolve dynamically."""
    global _C
    _C = controller_module


class SchedulingJournalMixin:
    def _journal(self, room_prefix, kind, **kw):
        """One event to the journal's outbox (journal_out.Outbox.emit: a local append that never raises)
        -> its id, or None for a controller built without one."""
        journal = getattr(self, "journal", None)
        return journal.emit(room_prefix, kind, **kw) if journal is not None else None

    def _journal_backfill(self):
        """A room's history from before the journal, queued over the passes after them, never at start, in two halves
        with ids derived from each row: its dosing history (dosing_state.json, dosing_runner.history_events) and the AI
        assistant's ledger rows for it (jev_ledger.jsonl, brain_bridge.ledger_events).
        - At most JOURNAL_BACKFILL_CHUNK events a pass, and only while the outbox holds under JOURNAL_BACKFILL_SHARE of
          its cap, so the cap never drops a live event for it.
        - What is left is kept in memory per room and half. After a restart it starts again from the files: the same
          ids, which journal_append keeps once.
        - The room's `_journal_backfill: 1` is set once both its halves are queued. Queued is not delivered: when a
          flush has since dropped events over the outbox cap (the integration down for long, Outbox.trimmed), every
          room's flag is cleared and its history queued again, with the same ids, so none of it is lost for good.
        - Each file is read on its own. One that cannot be read holds back only its own half: it is tried again
          JOURNAL_BACKOFF_PASSES passes later, logged once for each run of failures. After BACKFILL_LEDGER_TRIES failed
          runs the ledger is read line by line and its unreadable lines are left out (a damaged ledger never stops
          anything, brain/ledger.py)."""
        journal = getattr(self, "journal", None)
        if journal is None:
            return
        queues = self.__dict__.setdefault("_backfill_queue", {})  # (slug, half) -> [(when, kind, keywords)]
        trimmed = getattr(journal, "trimmed", 0)
        if trimmed > self.__dict__.setdefault("_backfill_trimmed", 0):
            self._backfill_trimmed = trimmed
            if any(getattr(r, "journal_backfill", False) for r in self.rooms) or queues:
                _C.log("journal backfill: the outbox dropped events before they were delivered; the history is "
                    "sent again")
            for room in self.rooms:
                room.journal_backfill = False
            queues.clear()
        todo = [r for r in self.rooms if not getattr(r, "journal_backfill", False)]
        if not todo:
            return
        skip = self.__dict__.setdefault("_backfill_skip", {})  # half -> passes it still waits
        failed = self.__dict__.setdefault("_backfill_failed", {})  # half -> failed runs in a row
        for half, read in (("dosing", self._backfill_dosing), ("ledger", self._backfill_ledger)):
            missing = [r for r in todo if (r.slug, half) not in queues]
            if not missing:
                continue
            if skip.get(half, 0) > 0:
                skip[half] -= 1
                continue
            try:
                source = read(failed.get(half, 0) >= _C.BACKFILL_LEDGER_TRIES)
                for room in missing:
                    queues[(room.slug, half)] = self._backfill_events(room, half, source)
                failed[half] = 0
            except Exception as e:
                if not failed.get(half):
                    _C.log(f"journal backfill: {half}: error, tried again later:", e)
                failed[half] = failed.get(half, 0) + 1
                skip[half] = _C.JOURNAL_BACKOFF_PASSES
        try:
            budget = min(_C.JOURNAL_BACKFILL_CHUNK, int(journal.cap * _C.JOURNAL_BACKFILL_SHARE) - journal.count())
        except OSError as e:
            _C.log("journal backfill: the outbox could not be counted:", e)
            return
        for room in todo:
            for half in ("dosing", "ledger"):
                queue = queues.get((room.slug, half))
                if not queue:
                    continue
                take = queue[:max(0, budget)]
                for _at, kind, kw in take:
                    journal.emit(room.prefix, kind, **kw)
                budget -= len(take)
                queues[(room.slug, half)] = queue[len(take):]
            if all(queues.get((room.slug, half)) == [] for half in ("dosing", "ledger")):
                for half in ("dosing", "ledger"):
                    del queues[(room.slug, half)]
                room.journal_backfill = True

    def _backfill_dosing(self, _lenient=False):
        """dosing_state.json's rooms; a missing file is empty, one that cannot be read raises (DosingRunner._write
        writes through a tmp file, fsync and os.replace, so that is a damaged file, not a torn write)."""
        try:
            with open(os.path.join(os.path.dirname(self._state_path) or ".", "dosing_state.json"),
                      encoding="utf-8") as fh:
                dosing = json.load(fh).get("rooms") or {}
        except FileNotFoundError:
            return {}
        if not isinstance(dosing, dict):
            raise ValueError("dosing_state.json has no rooms")
        return dosing

    def _backfill_ledger(self, lenient=False):
        """jev_ledger.jsonl's rows; a missing file is empty. A line that cannot be read raises (Ledger writes through a
        tmp file and os.replace, so that is damage, which the ledger's next save heals), unless `lenient`: then it is
        left out, with one log line."""
        rows, bad = [], 0
        try:
            with open(os.path.join(os.path.dirname(self._state_path) or ".", "jev_ledger.jsonl"),
                      encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        if not lenient:
                            raise
                        bad += 1
        except FileNotFoundError:
            return []
        if bad:
            _C.log(f"journal backfill: ledger: {bad} unreadable lines skipped")
        return rows

    @staticmethod
    def _backfill_events(room, half, source):
        """One half of the room's backfill, oldest first: [(when, kind, Outbox.emit keywords)]. A row it cannot read
        is left out."""
        events = []
        if half == "dosing":
            block = source.get(room.slug)
            history = block.get("history") if isinstance(block, dict) else None
            events = [(kw["now"], kind, kw) for kind, kw in
                      _C.dosing_runner.history_events(room.slug, history if isinstance(history, list) else [])]
        else:
            for row in source:
                if isinstance(row, dict) and row.get("room") == room.slug:
                    try:
                        events += [(kw["now"], kind, kw) for kind, kw in _C.brain_bridge.ledger_events(row)]
                    except (KeyError, TypeError, ValueError):
                        continue
        return sorted(events, key=lambda e: e[0].timestamp())

    def _journal_recovered(self):
        """What a restart interrupted (dosing_runner.DosingRunner.journal_recovered), to the journal after the pass."""
        dosing = getattr(self, "dosing", None)
        if dosing is None:
            return
        try:
            dosing.journal_recovered()
        except Exception as e:
            _C.log("journal: interrupted dosing not journaled", e)

    def _flush_journal(self):
        """The outbox to the integration (crop_steering.journal_append), once, after every room's pass and never
        before or during a shot (ruling R5): a 1 s timeout, stopping at the first failure, after which the next
        JOURNAL_BACKOFF_PASSES passes send nothing. What is not sent stays in the outbox for a later pass."""
        journal = getattr(self, "journal", None)
        if journal is None:
            return
        if getattr(self, "_journal_skip", 0) > 0:
            self._journal_skip -= 1
            return
        failed = []

        def send(room_id, events):
            status, answer = _C.ha_service_response(
                "crop_steering", "journal_append", {"room_id": room_id, "events": events}, timeout=1)
            if status != 200 or not isinstance(answer, dict):
                failed.append(status)
                return None
            return answer.get("accepted") or [], answer.get("duplicate") or [], answer.get("rejected") or []

        try:
            journal.flush(send, budget_s=_C.JOURNAL_FLUSH_BUDGET_S)
        except Exception as e:
            _C.log("journal flush error", e)
            failed.append(e)
        if failed:
            self._journal_skip = _C.JOURNAL_BACKOFF_PASSES

    def _journal_held(self, room, zone, reason, *, guard=None, code=None, now, would=None, actor="engine",
                      program_id=None):
        """intent.held for a shot the act loop held (_act_zone, and _execute_shot before anything opens), once per
        (room, zone, guard, reason) and again each HELD_REEMIT_S while it stands. Never from _blocked: it also only
        describes (_publish_waiting_for's gates). A hold is known by its guard and its words without their numbers
        and times: a reading that drifts while it holds is one hold, and two holds under one guard are two. A journal
        error is only logged."""
        try:
            seen = self.__dict__.setdefault("_held_journaled", {})
            key = (room.slug, zone, guard, _C._HELD_NUMBERS.sub("#", str(reason)))
            self.__dict__.setdefault("_held_touched", set()).add(key)
            last = seen.get(key)
            if last is not None and 0 <= (now - last).total_seconds() < _C.HELD_REEMIT_S:
                return
            seen[key] = now
            data = {"reason": str(reason)}
            if guard:
                data["guard"] = guard
            data["would"] = None if would is None else str(would)
            self._journal(room.prefix, "intent.held", zone=zone, outcome="held", code=code, actor=actor,
                          program_id=program_id, data=data)
        except Exception as e:
            _C.log("journal intent.held error", room.slug, zone, e)

    def _sweep_held(self, room, zone):
        """After the zone's act (_loop_room): the holds it no longer has (it fired, or nothing holds it) are
        forgotten, so one that comes back is journaled again and the keys never grow."""
        seen = self.__dict__.get("_held_journaled", {})
        touched = self.__dict__.get("_held_touched", set())
        for key in [k for k in seen if k[:2] == (room.slug, zone) and k not in touched]:
            del seen[key]
        touched.difference_update([k for k in touched if k[:2] == (room.slug, zone)])

    def _read_supply(self):
        """The attributes of sensor.crop_steering_supply_config (the integration's site store, G1), read once a pass,
        or None: no supply saved, or one that does not read. None runs every room's act loop as it always ran."""
        try:
            state, attrs, _ = _C.ha_get(_C.SUPPLY_SENSOR)
        except Exception as e:
            _C.log("supply read error", e)
            return None
        if state in (None, "", "unknown", "unavailable") or not isinstance(attrs, dict):
            return None
        return attrs if isinstance(attrs.get("irrigation_pumps"), list) else None

    def _pump_line(self, room, decisions):
        """Guards 16-17 (spec 2.7, ruling R1): with a supply saved, this pass's turns at the room's pump, or None.
        The zones that fire take their turns in crop_steering_engine.guards.order (rescue, steering, timer, manual;
        the first asked first), in the act loop's slots for firing zones; every other zone keeps its slot. The
        controller opens one zone at a time whatever the supply says, so the line only orders, journals and shows:
        a zone held is held by its own guards, never by the line. Whatever goes wrong here, None: as before."""
        room.__dict__.pop("_requested_at", None)  # an earlier pass's, should one have been left by an error
        room.__dict__.pop("_turn", None)
        supply = getattr(self, "_supply", None)
        if not supply:
            return None
        try:
            room_id = "room:" + room.prefix
            pump_id = room.hw.get("pump")
            pump = next((p for p in supply["irrigation_pumps"]
                         if isinstance(p, dict) and pump_id and p.get("entity_id") == pump_id), {})
            demand = {int(z): float(lph) for z, lph in ((supply.get("zone_demand_lph") or {}).get(room_id) or {}).items()
                      if lph is not None}
            groups = {int(z): g for z, g in ((supply.get("zone_groups") or {}).get(room_id) or {}).items()}
            requested_at = _C.datetime.now().astimezone()
            firing = [z for z in room.zones if z in decisions and decisions[z][0]]
            turns = supply_order([{"zone": z, "priority": shot_priority(decisions[z][2]),
                                   "requested_at": requested_at} for z in firing])
            slots = iter([t["zone"] for t in turns])
            for z in firing:  # _act_zone journals the shot as asked for now, however long it waits
                room.__dict__.setdefault("_requested_at", {})[z] = requested_at
            return {"pump_id": pump_id, "pump": pump, "demand": demand, "groups": groups, "turns": turns, "ran": [],
                    "taken": {}, "peak": None, "alerts": [],
                    "visit": [next(slots) if z in firing else z for z in room.zones]}
        except Exception as e:
            _C.log("pump line error", room.slug, e)
            return None

    def _take_turn(self, room, zone, reason, line):
        """A zone about to water with a supply saved (_loop_room, once nothing holds it). Works out, and calls nothing:
        when a zone watered before it this pass it waited, and why (the first QUEUE guard that says, pump_capacity
        when none: the controller opens one zone at a time). _execute_shot journals that (intent.queued, an outbox
        append) once the shot passed every check before it opens (_turn_runs); _turn_over and _line_done say the rest
        once the pass is over. Nothing here or there touches Home Assistant before a pump opens (R5: nothing new slows watering)."""
        try:
            turns, ahead, lph = line["turns"], line["ran"], line["demand"].get(zone)
            turn = next(t for t in turns if t["zone"] == zone)
            most = line["pump"].get("max_flow_lph")
            queued = None
            if ahead:
                hit = guards.first(self, guards.QUEUE, room, zone,
                                   {"lph": lph, "ahead": ahead, "pump": line["pump"], "groups": line["groups"]})
                queued = {"position": len(ahead), "priority": turn["priority"],
                          "requested_at": turn["requested_at"].isoformat(timespec="milliseconds"),
                          "guard": hit[0].guard if hit else "pump_capacity"}
            line["taken"][zone] = room.__dict__.setdefault("_turn", {})[zone] = {
                "queued": queued, "actor": shot_actor(reason), "program_id": getattr(reason, "program_id", None),
                "lph": lph, "load": lph / most * 100 if lph is not None and most else None, "behind": len(ahead),
                "waited": (_C.datetime.now().astimezone() - turn["requested_at"]).total_seconds()}
        except Exception as e:
            _C.log("pump turn error", room.slug, zone, e)

    def _turn_runs(self, room, zone, turn):
        """_execute_shot, once its shot passed every check before it opens: its intent.queued when it waited
        (_take_turn). An outbox append only; a problem here never stops the shot."""
        try:
            if turn["queued"]:
                self._journal(room.prefix, "intent.queued", zone=zone, outcome="queued", actor=turn["actor"],
                              program_id=turn.get("program_id"), data=turn["queued"])
        except Exception as e:
            _C.log("pump turn error", room.slug, zone, e)

    def _turn_over(self, room, zone, line, ran):
        """After a zone's act (_loop_room): for a shot that ran, its pump load is counted and CS-214 decided (it alone
        needs more than its pump, or waited longer than QUEUE_ALERT_S; it watered all the same). Nothing is said
        here: _line_done says it all once every zone had its turn, after the pass's last pump closed."""
        try:
            turn = line["taken"].get(zone)
            if not ran or turn is None:
                return
            pump, most, lph, waited = line["pump_id"], line["pump"].get("max_flow_lph"), turn["lph"], turn["waited"]
            if turn["load"] is not None:
                line["peak"] = max(line["peak"] or 0.0, turn["load"])
            line["alerts"].append((
                f"pump_wait_{room.slug}_z{zone}",
                (f"zone {zone} waited {waited / 60:.0f} min for {pump}, behind {turn['behind']} other shot(s) of this "
                 "pass; it watered after them") if turn["behind"] and waited > _C.QUEUE_ALERT_S else None,
                "the zone waited long for its pump", zone))
            line["alerts"].append((
                f"pump_short_{room.slug}_z{zone}",
                f"zone {zone} needs {lph:.0f} L/h, {pump} gives {most:.0f} L/h; it waters anyway"
                if lph is not None and most and lph > most else None,
                "the zone needs more than its pump", zone))
        except Exception as e:
            _C.log("pump turn error", room.slug, zone, e)

    def _line_done(self, room, line):
        """The end of the room's pass, every zone visited and the last pump closed: nobody waits (shot_queued off),
        pump_load_pct is the most a shot of this pass put on its pump (0 when none ran, unknown without a demand or
        the pump's max flow), and the CS-214 raises and dismissals the turns decided are made. Never before a pump
        opens (R5: nothing new slows watering)."""
        try:
            self._publish_queue(room, [])
            self._publish_load(room, line["pump_id"], line["peak"] if line["peak"] is not None
                               else 0.0 if line["pump"].get("max_flow_lph") else None)
            for key, message, title, zone in line["alerts"]:
                if message is None:
                    self._dismiss(key)
                    continue
                self._alert(key, "CS-214", title, message, room=room, zone=zone, entity_id=line["pump_id"])
        except Exception as e:
            _C.log("pump line error", room.slug, e)

    def _show_line(self, entity, state, attrs):
        """Write one of the pump line's states, only when it changes."""
        shown = self.__dict__.setdefault("_line_shown", {})
        if shown.get(entity) != (state, attrs):
            shown[entity] = (state, attrs)
            _C.ha_set(entity, state, attrs, timeout=_C.LINE_SET_TIMEOUT_S)

    def _publish_queue(self, room, queue):
        """binary_sensor.crop_steering_<px>shot_queued, attribute queue: [{zone, position, requested_at, priority}],
        written at the pass's end (_line_done), when nobody waits any more, and on a room error (_clear_queue)."""
        self._show_line(f"binary_sensor.crop_steering_{room.prefix}shot_queued", "on" if queue else "off",
                        {"room_id": "room:" + room.prefix, "queue": queue, "friendly_name": "Shot queued"})

    def _publish_load(self, room, pump, load):
        """sensor.crop_steering_<px>pump_load_pct: the most a shot of the room's last pass put on its pump (its demand
        against the pump's max_flow_lph), written at the pass's end (_line_done)."""
        self._show_line(f"sensor.crop_steering_{room.prefix}pump_load_pct",
                        "unknown" if load is None else round(load, 1),
                        {"room_id": "room:" + room.prefix, "pump": pump, "unit_of_measurement": "%",
                         "friendly_name": "Pump load"})

    def _clear_queue(self, room):
        """A room's pass raised mid-loop (loop_once): a queue or a pump load it showed is taken down, not left until its
        next pass. Only what this controller showed: a room with no supply saved is never written to."""
        try:
            shown = self.__dict__.get("_line_shown", {})
            entity = f"binary_sensor.crop_steering_{room.prefix}shot_queued"
            if shown.get(entity, ("off",))[0] == "on":
                self._publish_queue(room, [])
            load = shown.get(f"sensor.crop_steering_{room.prefix}pump_load_pct")
            if load is not None and load[0] not in (0.0, "unknown"):
                self._publish_load(room, load[1].get("pump"), 0.0)
        except Exception as e:
            _C.log("pump queue error", room.slug, e)

    def _irrigation_modes(self, room):
        """{zone: steering|timer|off} this pass (R2). The select zone_N_irrigation_mode, read each pass; a mode that
        reads is the zone's last-known one (room._irrigation_mode, saved in state.json), anything else (unknown,
        unavailable, absent) uses that, and steering only when no mode was ever seen: an off zone stays off through a
        Home Assistant restart, and a room whose integration has no select runs as it always ran."""
        known = room.__dict__.setdefault("_irrigation_mode", {})
        modes, changed = {}, False
        for zone in room.zones:
            state = _C.ha_get(f"select.crop_steering_{room.prefix}zone_{zone}_irrigation_mode")[0]
            if state in _C.IRRIGATION_MODES and known.get(str(zone)) != state:
                known[str(zone)], changed = state, True
            modes[zone] = known.get(str(zone), "steering")
        if changed:
            self._save_state()
        return modes

    def _project(self, room, program, start, end):
        """One timer program's slots in [start, end) (crop_steering_engine.timers.project, the room's lights), or []
        for a program that cannot be projected: logged once for each new error, and only it is left out."""
        try:
            return project_timer_program(program, (room.lights_on_hour, room.lights_off_hour), start, end)
        except Exception as e:
            said = self.__dict__.setdefault("_timer_errors", {})
            key = (room.slug, str(program.get("id")))
            if said.get(key) != str(e):
                said[key] = str(e)
                _C.log(f"[{room.slug}] timer program {program.get('name') or program.get('id')!r} not run: {e}")
            return []

    def _slot_expiry(self, room, slot, program):
        """When an owed timer slot is no longer given: TIMER_OWED_MIN after its time, or the end of the program window
        it belongs to (a lights-on window ends at lights-off), whichever comes first, in UTC: the minutes are real
        ones across a DST change, and a window's end is a wall-clock time."""
        late = slot.at.astimezone(timezone.utc) + timedelta(minutes=_C.TIMER_OWED_MIN)
        window = program.get("window") or {"kind": "all"}
        if program.get("type") == "one_off" or not isinstance(window, dict) or window.get("kind") == "all":
            return late
        try:
            start, length = timer_window(window, (room.lights_on_hour, room.lights_off_hour))
        except Exception:
            return late
        into = (slot.at.hour * 60 + slot.at.minute + slot.at.second / 60.0 - start) % 1440
        return min(late, (slot.at + timedelta(minutes=length - into)).astimezone(timezone.utc))

    def _apply_modes(self, room, decisions, now, since):
        """Each zone's Watering by on this pass's decisions, before anything opens (R2, R3; spec 6.1):
        - off: no shot at all, the rescues included;
        - timer: of the engine's shots only TIMER_KEEPS, plus its program's latest slot in (since, now] (`since` is
          the room's last decided pass, kept in memory: the first pass after a restart only starts the clock, so no
          missed slot is owed). A rescue or floor shot due in the same pass goes first, never delayed: the slot stays
          owed (room._timer_owed, in memory) until it is the zone's decision, a later slot replaces it, or the zone
          leaves timer mode;
        - steering: as always.
        A skip (timers_config.skips, compared as UTC instants) drops a timer slot at its `at`, or the zone's first
        engine shot outside TIMER_KEEPS in [at, until), once. Both are journaled intent.refused (guard skipped).
        The slots are decisions like any other: every guard holds them (PASS, SIZED, QUEUE, PREOPEN). A test shot a
        person asks for is decided after this, untouched, even on an off zone: it is the operator's own act (journaled
        actor manual), and the kill switch and every other guard still hold it. Nothing here writes to Home
        Assistant."""
        modes = self._irrigation_modes(room)
        warned = self.__dict__.setdefault("_timers_warned", set())  # rooms whose timers_config did not parse
        state = None
        try:  # whatever it holds, the zones still act on the engine under their modes (R5)
            state, attrs, _ = _C.ha_get(_C.TIMERS_SENSOR.format(room.prefix))
            readable = state not in (None, "", "unknown", "unavailable") and isinstance(attrs, dict)
            programs = [p for p in attrs.get("programs") or [] if isinstance(p, dict)] if readable else []
            skips = [s for s in attrs.get("skips") or [] if isinstance(s, dict)] if readable else []
            warned.discard(room.slug)
        except Exception as e:
            programs, skips = [], []
            if room.slug not in warned:
                warned.add(room.slug)
                _C.log(f"[{room.slug}] timer programs not read, none run until they are: {e}")
        room._timers = {"modes": modes, "programs": programs, "published": state is not None}
        until = _wall_clock(now)
        self._timer_last_pass[room.slug] = until
        tick = timedelta(microseconds=1)  # project() is [start, end): (since, until] is [since + tick, until + tick)
        owed = room.__dict__.setdefault("_timer_owed", {})  # zone -> (slot, program) not yet the zone's decision
        for zone in [z for z in owed if modes.get(z) != "timer"]:
            del owed[zone]
        for program in programs if since is not None else ():
            for slot in self._project(room, program, since + tick, until + tick):
                if modes.get(slot.zone) == "timer":
                    owed[slot.zone] = (slot, program)  # in time order: the latest slot is the one owed
        for zone, (slot, program) in list(owed.items()):  # never given late: TIMER_OWED_MIN, or its window's end
            if until >= self._slot_expiry(room, slot, program):
                del owed[zone]
                timed = _timer_reason(program, slot.duration_s)
                why = f"the {slot.at:%H:%M} slot was not given in time (its window or {_C.TIMER_OWED_MIN} min passed)"
                self._journal(room.prefix, "intent.refused", zone=zone, outcome="refused", actor="timer",
                              program_id=timed.program_id, data={"guard": "expired", "reason": why,
                                                                 "would": str(timed)})
                _C.log(f"[{room.slug}] Z{zone} {why}: would {timed}")
        used = room.__dict__.setdefault("_skips_used", set())  # (zone, at) of the skips an engine shot used up
        now_utc = until.astimezone(timezone.utc)
        used.difference_update([k for k in used if k[1] < now_utc - timedelta(days=1)])  # long past their until

        def skip_of(zone, test):
            for s in skips:
                at, end = _C._aware(s.get("at")), _C._aware(s.get("until"))
                if s.get("zone") == zone and at is not None and test(at.astimezone(timezone.utc), end):
                    return s, (zone, at.astimezone(timezone.utc))
            return None, None

        def refuse(zone, skip, actor, would, program_id=None):
            self._journal(room.prefix, "intent.refused", zone=zone, outcome="refused", actor=actor,
                          program_id=program_id, data={"guard": "skipped", "reason": _skipped_by(skip),
                                                       "would": str(would)})
            _C.log(f"[{room.slug}] Z{zone} {_skipped_by(skip)}: would {would}")

        for zone in room.zones:
            mode, (fire, _size, reason) = modes[zone], decisions.get(zone, (False, 0.0, None))
            kind = getattr(reason, "kind", None)
            if mode == "off":
                if fire:
                    decisions[zone] = (False, 0.0, Reason("OFF: this zone is set to no watering", "mode_off"))
                continue
            if fire and mode == "timer" and kind not in _C.TIMER_KEEPS:
                fire = False
                decisions[zone] = (False, 0.0, Reason(f"TIMER: the engine's {kind} shot is not given", "mode_timer"))
            if fire and kind not in _C.TIMER_KEEPS:
                skip, key = skip_of(zone, lambda at, end, _z=zone: (_z, at) not in used and at <= now_utc
                                    and end is not None and now_utc < end.astimezone(timezone.utc))
                if skip is not None:
                    used.add(key)
                    refuse(zone, skip, "engine", reason)
                    decisions[zone] = (False, 0.0, Reason(f"SKIPPED: {_skipped_by(skip)}", "skipped"))
            if zone in owed and not fire:  # a rescue or floor shot firing now goes first; the slot waits a pass
                slot, program = owed.pop(zone)
                timed = _timer_reason(program, slot.duration_s)
                timed.slot = (slot, program)  # owed again should a test shot take this turn (_loop_room)
                skip, _key = skip_of(zone, lambda at, end, _s=slot: at == _s.at.astimezone(timezone.utc))
                if skip is not None:
                    refuse(zone, skip, "timer", timed, timed.program_id)
                    continue
                flow, substrate = self._zone_flow_lps(room, zone), self._substrate_l(room, zone)
                sized = math.isfinite(flow) and flow > 0 and math.isfinite(substrate) and substrate > 0
                # its size is what the counters add up; unsized, _act_zone says why (CS-204) and runs nothing
                decisions[zone] = (True, slot.duration_s * flow / substrate * 100.0 if sized else 0.0, timed)

    def _publish_projection(self, room, now):
        """sensor.crop_steering_<prefix>projection_app (attribute intents), at the end of the room's pass, only when
        it changes: the next PROJECTION_H hours of its timer zones' program slots, and each steering zone's next shot
        as the engine expects it (its waiting_for, `expected: true`), each with a stable id. Written only once the
        integration publishes timer programs (an older one has no timeline to read it). Each program is projected on
        its own (_project); whatever else goes wrong is logged: it never stops watering (R5). Each intent carries
        `phase`, the phase the engine expects the zone in then (_phase_at; None where moisture decides)."""
        timers = getattr(room, "_timers", None)
        if not timers or not timers["published"]:
            return
        try:
            # the slots on the zone-aware wall clock (a DST change inside the 24 h moves the later ones), each in UTC
            start, intents = _wall_clock(now), []
            clocks = getattr(room, "_phase_clock", None) or {}

            def phase(zone, at):
                clock, then = clocks.get(zone) or (None, None)
                return None if clock is None else _phase_at(
                    clock, (at - then.astimezone(timezone.utc)).total_seconds() / 60.0)
            end = (start.astimezone(timezone.utc) + timedelta(hours=_C.PROJECTION_H)).astimezone(start.tzinfo)
            for program in timers["programs"]:
                for slot in self._project(room, program, start, end):
                    if timers["modes"].get(slot.zone) == "timer":
                        at = slot.at.astimezone(timezone.utc)
                        intents.append((at, {
                            "id": _C.derived_id(at, f"{room.prefix}:{slot.zone}:timer:{slot.program_id}"),
                            "zone": slot.zone,
                            "at": at.isoformat(), "duration_s": slot.duration_s, "source": "timer",
                            "program_id": slot.program_id, "expected": False, "phase": phase(slot.zone, at)}))
            for zone, (conditions, at) in (getattr(room, "_waiting", None) or {}).items():
                waits = [c["in_min"] for c in conditions if c.get("shot") and c.get("in_min") is not None]
                if timers["modes"].get(zone) != "steering" or not waits:
                    continue
                when = (_wall_clock(at).astimezone(timezone.utc)
                        + timedelta(minutes=min(waits))).replace(second=0, microsecond=0)
                intents.append((when, {
                    "id": _C.derived_id(when, f"{room.prefix}:{zone}:engine:"), "zone": zone, "at": when.isoformat(),
                    "duration_s": None, "source": "engine", "expected": True,
                    # the shot is the rule of the phase the zone is in, unless a timed move comes first
                    "phase": next((c["to"] for c in sorted(
                        (c for c in conditions if c.get("to") and c.get("in_min") is not None),
                        key=lambda c: c["in_min"]) if c["in_min"] <= min(waits)),
                        (clocks.get(zone) or ({"phase": None}, None))[0]["phase"])}))
            intents = [i for _at, i in sorted(intents, key=lambda pair: pair[0])]
            self._show_line(_C.PROJECTION_SENSOR.format(room.prefix), str(len(intents)), {
                "room_id": "room:" + room.prefix, "intents": intents,
                "friendly_name": "Crop Steering planned shots (controller)", "engine": _C.PRODUCT})
        except Exception as e:
            _C.log("projection error", room.slug, e)

    def _room_error(self, room, now, err):
        """A room's pass raised (loop_once). The room says so: its heartbeat and its status read error,
        its decision fires nothing (an earlier pass's shot must not look live), and CS-212 names it, at
        most each 30 min while the fault stays (_alert); loop_once dismisses it after the room's next
        pass. The report and the alert are tried apart, so one that fails as well never stops the
        other, nor the next room."""
        error = f"{type(err).__name__}: {err}"
        _C.log(f"[{room.slug}] room error", error)
        try:
            _C.ha_set(f"sensor.crop_steering_{room.prefix}app_status", "error",
                   {"engine": _C.PRODUCT, "updated": now.isoformat()})
            _C.ha_set(f"sensor.crop_steering_{room.prefix}current_decision", f"Controller error: {error}"[:255],
                   {"fired": [], "blocked": [f"Controller error: {error}"]})
            active = room._beat[1] if room._beat else True  # as its last beat said: an off room stays off
            self._heartbeat(room, now, self._hardware_fault_block(room), active, loop_error=error)
        except Exception as e:
            _C.log(f"[{room.slug}] room error report error", e)
        try:
            self._alert(
                f"room_error_{room.slug}",
                "CS-212",
                "controller error, this room is skipped",
                "An error stopped the controller in this room. The room gets no shots until the error "
                "stops. The controller tries the room again each minute, and the other rooms continue. "
                f"Read the controller log, and report the error.\n\n{error}",
                room=room,
            )
        except Exception as e:
            _C.log(f"[{room.slug}] room error alert error", e)

    def _guard_read(self, room):
        """Read the room's heartbeat for the duplicate-controller guard (duplicate_hold). Another
        controller's write is a beat whose controller_instance is not ours, or missing (a controller
        from before the guard), with a last_updated other than the last such one seen. Home Assistant
        stamps last_updated itself, so neither controller's clock or time zone matters; only at the
        first answer is a beat's age judged, by Home Assistant's own clock when it says (its Date), and
        an old one is not counted. No heartbeat at all (404: Home Assistant restarted, as a state set
        over REST is not restored) is nobody's. No answer changes nothing."""
        status, beat = _C.ha_get_status(f"sensor.crop_steering_{room.prefix}ai_heartbeat")
        if status not in (200, 404):
            return
        with self._guard_lock:
            guard = self._guard.setdefault(room.slug, {"answered": False, "seen": None, "until": None})
            first, guard["answered"] = not guard["answered"], True
            _state, attributes, stamp = beat
            if status == 404 or attributes.get("controller_instance") == self.instance_id or stamp == guard["seen"]:
                return
            guard["seen"] = stamp
            when, now = _C._aware(stamp), beat.served_at or _C.datetime.now(timezone.utc)
            if first and when is not None and (now - when).total_seconds() >= _C.DUPLICATE_HOLD_S:
                return
            guard["until"] = _C.time.monotonic() + _C.DUPLICATE_HOLD_S
        _C.log(f"[{room.slug}] another controller wrote this room's heartbeat "
            f"({attributes.get('controller_instance') or 'no id: a version before the guard'}): holding")

    def duplicate_hold(self, room):
        """Whether the room holds for another controller: from start until its heartbeat has been read,
        and for DUPLICATE_HOLD_S of this process's monotonic clock after the last read that saw another
        controller write it. A lock and a clock read, so the dosing thread asks it too."""
        with self._guard_lock:
            guard = self._guard.get(room.slug)
            return (guard is None or not guard["answered"]
                    or (guard["until"] is not None and _C.time.monotonic() < guard["until"]))

    def _hold_duplicate(self, room, now):
        """A room duplicate_hold holds: nothing in it is switched on and none of its logic runs, so no
        phase, setpoint, EC step or shot, and the dosing thread refuses its dose and batch requests.
        Offs still run. Only its heartbeat is written, which makes the other controller hold too."""
        with self._guard_lock:
            seen = (self._guard.get(room.slug) or {}).get("until") is not None
        if seen:
            self._alert(
                f"duplicate_{room.slug}",
                "CS-609",
                "a second controller writes the heartbeat of this room, hold",
                "A different controller reports for this room. This controller does not water or dose in "
                "this room until it sees no other report for 3 min. After an update, this is usual: the "
                "old version reported with no ID, and this alert clears in about 3 min. If the alert "
                "stays, two controllers run this room (an app and a container, or two apps). Stop and "
                "remove the controller that you do not use.",

                room=room,
            )
        self._heartbeat(room, now, self._hardware_fault_block(room))

    def _blind_time_transition(self, room, zone, now, lights_on, lights_just_on, p=None):
        """Time-only phase forces for a BLIND zone (dead/missing probe), so it can never
        strand overnight while `decide()` is skipped: lights-off -> P3, and P3 -> P0 at the
        new photoperiod (with the daily-counter reset: _change_phase, as for decide()),
        also from a P1/P2 left over from a grow-day the controller did not see end (as decide()).
        With the zone's params `p`, decide()'s two exits that need no probe as well: P0 -> P1
        once p0_max_wait_min has passed, and P1 -> P2 at p1_max_shots. The VWC-driven
        transitions (dryback, the P1 rise rule, predictive P3) need a probe and stay paused.
        """
        st = room.state[zone]
        new_grow_day = self._new_grow_day(room, st, now, lights_on)
        waited = (now - st["last_phase_change"]).total_seconds() / 60.0
        new_phase = None
        why = None
        if not lights_on and st["phase"] != "P3":
            new_phase, why = "P3", "lights-off (no moisture reading)"
        elif st["phase"] == "P3" and (lights_just_on or new_grow_day):
            new_phase, why = "P0", "lights-on (no moisture reading)"
        elif st["phase"] in ("P1", "P2") and new_grow_day:
            new_phase, why = "P0", "a new grow-day (no moisture reading)"
        elif p is not None and st["phase"] == "P0" and waited >= p.p0_max_wait_min:
            new_phase, why = "P1", f"P0 timeout {waited:.0f}min (no moisture reading)"
        elif p is not None and st["phase"] == "P1" and st["shots"] >= p.p1_max_shots:
            new_phase, why = "P2", f"P1 max shots {st['shots']}/{p.p1_max_shots} (no moisture reading)"
        if new_phase and new_phase != st["phase"]:
            _C.log(f"[{room.slug}] Z{zone} {st['phase']} -> {new_phase}: {why}")
            self._change_phase(room, zone, st, new_phase, why, now, p)

    def _change_phase(self, room, zone, st, new_phase, why, now, p=None, snap=None):
        """Move a zone to `new_phase`, for decide() and for the dead-probe path alike: tell the
        operator, keep the zone's history, and reset what the new phase starts from. Into P0 (a new
        grow-day): the day is closed, its counters, EC offset and P1 wet-up curve start again, and the
        peak is the reading now (no reading: 0.0, and _snapshot takes it from the next one). Into P1:
        the ramp counts its shots from one again, as the engine's own P1 does."""
        was = st["phase"]
        self._notify_event("phase", room, zone, was, new_phase, why)
        self._record_phase(room, zone, st, was, new_phase, now, why, snap, p)
        if new_phase == "P0":
            self._close_grow_day(room, zone, st, now, p)
            ended = st.get("last_daily_reset")
            plan_follow.close_day(st.setdefault("plan_follow", plan_follow.fresh()), ended.isoformat() if isinstance(ended, date) else "",
                                  (st.get("fc_follow") or {}).get("peak"))
            self._keep_day_peak(st)  # the grow-day ending: tomorrow's P1 target (_vwc_maxima)
            st["daily_vol"], st["shots"] = 0.0, 0
            st["peak"] = snap.vwc if snap is not None else 0.0
            st["ec_offset"], st["last_ec_steer"] = 0.0, None
            st["last_daily_reset"] = self._grow_day_start(room, now)
            st["vmax_wetup"] = []  # fresh wet-up curve for today's ramp
        if new_phase == "P1":
            st["shots"] = 0
            if snap is not None:
                # entering P1 already at the target: the shot decide() fires on this tick is the extra shot
                st["p1_reached"] = snap.vwc >= min(p.p1_target, p.field_capacity)
        st["phase"] = new_phase
        st["last_phase_change"] = now
        self._save_state()

    def _apply_phase_request(self, room, zone, st, now):
        """Move a zone to the phase the operator picked on its Set Phase select, once. The select is
        set back to Keep first; if that write fails the request waits for the next loop, so a phase
        the engine has since moved on from is never applied twice. The move is made as the engine's
        own would be: P1 ramps from its first shot again, and P0 measures its dry-back from the
        moisture now (_snapshot takes the peak from the next reading). Nothing else is reset, today's
        water included, and the engine's rules carry on from the new phase: lights-off still moves
        a zone to P3 and lights-on to P0."""
        entity = f"select.crop_steering_{room.prefix}zone_{zone}_set_phase"
        wanted = _C.ha_get(entity)[0]
        if wanted not in ("P0", "P1", "P2", "P3"):
            return
        if not _C.ha_call("select", "select_option", entity_id=entity, option="Keep"):
            return
        was = st["phase"]
        if wanted == was:
            return
        self._record_phase(room, zone, st, was, wanted, now, "set by hand")
        if wanted == "P0":
            st["peak"] = 0.0
        if wanted == "P1":
            st["shots"] = 0
        st["phase"], st["last_phase_change"] = wanted, now
        tag = "" if room.prefix == "" else f"{room.slug} "
        self._activity.insert(0, f"{now.strftime('%H:%M')} {tag}Z{zone} phase {was} -> {wanted}, set by hand"[:120])
        _C.log(f"[{room.slug}] Z{zone} phase {was} -> {wanted}: set by hand")
        self._save_state()
        self._notify_event("phase", room, zone, was, wanted, "set by hand")

    def _no_touch_until(self, room, now):
        """When the room's no-touch window ends, or None when none runs. The operator chose it on the room's
        Pause AI Changes select; it runs from that choice (the select's `since`, else when its value changed)
        for an hour, a day or until the next lights-on. Once it is over the select is set back to Off."""
        entity = f"select.crop_steering_{room.prefix}ai_no_touch"
        read = _C.ha_get(entity)
        if read[0] not in _C.NO_TOUCH_HOURS:
            return None  # Off, or a Home Assistant without the select
        since = _C._aware(read[1].get("since") or read.last_changed)
        if since is None:
            return None
        since = since.astimezone().replace(tzinfo=None)
        hours = _C.NO_TOUCH_HOURS[read[0]] or self._hours_to(since, room.lights_on_hour) or 24.0
        until = since + timedelta(hours=hours)
        if now < until:
            return until
        _C.ha_call("select", "select_option", entity_id=entity, option="Off")
        return None

    def _plan_fetch(self, room, now, state, attrs, expected_day, lights_on_at):
        """The plan (strategy_get) and today's and yesterday's previews (strategy_preview), kept on the room and
        fetched again only when the plan sensor's revision, status or day changes, once 10 min after lights-on and
        every PLAN_FETCH_H hours: the integration's own code says what the plan wants, never this controller's.
        A call that fails keeps what was had; its age says how old it is. -> the runtime record."""
        rt = room.__dict__.setdefault("_plan_rt", {"key": None, "at": None, "plan": None, "preview": {},
                                                   "natives_at": None, "natives": None})
        rev = attrs.get("revision")
        if state not in ("draft", "armed", "active", "disarming", "error") or (
                state == "draft" and not (type(rev) is int and rev >= 1)):
            rt.update(key=None, at=None, plan=None, preview={}, natives_at=None, natives=None)
            return rt
        key = (rev, state, attrs.get("grow_day"))
        settled = lights_on_at + timedelta(minutes=10) if lights_on_at is not None else None
        due = (rt["key"] != key or rt["at"] is None or now - rt["at"] >= timedelta(hours=self.PLAN_FETCH_H)
               or (settled is not None and rt["at"] < settled <= now))
        room_id = {"room_id": f"room:{room.prefix}"}
        if due:
            status, body = _C.ha_service_response("crop_steering", "strategy_get", room_id)
            if status == 200 and isinstance(body, dict) and isinstance(body.get("plan"), dict):
                previews = {}
                if state in ("armed", "active", "disarming"):
                    for name, day in (("today", expected_day), ("yesterday", expected_day - timedelta(days=1))):
                        got = _C.ha_service_response("crop_steering", "strategy_preview",
                                                  {**room_id, "date": day.isoformat()})[1]
                        rows = ((got or {}).get("preview") or {}).get("zones") if isinstance(got, dict) else None
                        if isinstance(rows, list):
                            previews[name] = {r["zone_id"]: r for r in rows
                                              if isinstance(r, dict) and type(r.get("zone_id")) is int}
                rt.update(key=key, at=now, plan=body, preview=previews)
        if state in ("active", "disarming") and rt["plan"] is not None and (
                rt["natives_at"] is None or now - rt["natives_at"] >= timedelta(minutes=self.PLAN_NATIVES_MIN)):
            wanted = {e for z in (rt["plan"].get("catalog") or {}).values() for v in (z or {}).values()
                      for e in (v or {}).get("entity_ids") or ()}
            found = {}
            for st in _C.ha_get_all():
                if st.get("entity_id") in wanted:
                    try:
                        found[st["entity_id"]] = float(st.get("state"))
                    except (TypeError, ValueError):
                        pass
            rt.update(natives=found, natives_at=now)
        return rt

    def _plan_view(self, room, now, lights_on, params):
        """This pass of the room as plan adherence reads it (plan_adherence.View)."""
        state, attrs = getattr(room, "_strategy_raw", None) or (None, {})
        expected = self._grow_day_start(room, now)
        lights_on_at = (None if room.lights_on_hour == room.lights_off_hour
                        else _C.datetime.combine(expected, _C.datetime.min.time()) + timedelta(hours=room.lights_on_hour))
        rt = self._plan_fetch(room, now, state, attrs, expected, lights_on_at)
        source = getattr(room, "_lights_source", "integration")
        rt["lights_bad_since"] = None if source == "integration" else (rt.get("lights_bad_since") or now)
        if attrs.get("degraded_kind") != rt.get("degraded_kind"):  # since when, as this controller first saw it
            rt["degraded_kind"], rt["degraded_since"] = attrs.get("degraded_kind"), now
        light = getattr(room, "light_entity", "")  # the room's grow light, when setup maps one
        light_state = _C.ha_get(light)[0] if light else None
        light_state = light_state if light_state in ("on", "off") else None
        disagrees = light_state is not None and (light_state == "on") != lights_on
        rt["light_since"] = (rt.get("light_since") or now) if disagrees else None
        zones = {}
        for z in room.zones:
            st, p = room.state[z], params.get(z)
            zones[z] = {"phase": st.get("phase"), "last_phase_change": st.get("last_phase_change"),
                        "last_daily_reset": st.get("last_daily_reset"), "shots": st.get("shots"),
                        "blind": z in getattr(room, "_blind_zones", set()),
                        "p0_wait": getattr(p, "p0_max_wait_min", None), "p1_shots": getattr(p, "p1_max_shots", None),
                        "p1_gap": getattr(p, "p1_time_between_min", None)}
        active = state == "active"
        return plan_adherence.View(
            now=now, expected_day=expected, uptime_min=(now - self._start).total_seconds() / 60.0,
            lights_on=lights_on, on_hour=room.lights_on_hour, off_hour=room.lights_off_hour, lights_source=source,
            status=state if state in ("draft", "armed", "active", "disarming", "error") else "none", attrs=attrs,
            plan=rt["plan"], plan_age_h=None if rt["at"] is None else (now - rt["at"]).total_seconds() / 3600.0,
            preview=rt["preview"], natives=rt["natives"],
            steering={z: "vegetative" if self._veg(room, z) else "generative" for z in room.zones} if active else {},
            zones=zones, titles={z: self._zone_title(room, z) for z in room.zones},
            lights_bad_since=rt["lights_bad_since"], light_state=light_state, light_since=rt["light_since"],
            slug=room.slug)

    def _watch_plan(self, room, now, lights_on, params):
        """Plan adherence, every pass under every brain: the drifts code finds (plan_adherence.detect), one CS-713
        card per episode, the plan line for the brain panel and, under the Claude brain, its plan task. It never
        writes a number, and never arms, edits or disarms a plan."""
        adh = room.__dict__.setdefault("_adherence", plan_adherence.fresh())
        before = json.dumps(adh, sort_keys=True, default=str)
        view = self._plan_view(room, now, lights_on, params)
        on = view.lights_on_at
        day_start = now if on is None else (on if now >= on else on - timedelta(days=1))
        hows = {z: str(d[2]) for event, r, z, d in self.__dict__.get("_events", [])
                if event == "phase" and r is room and len(d) > 2}
        for z in room.zones if plan_adherence.has_plan(view) else ():  # a room with no plan keeps no record
            plan_adherence.observe(adh, z, room.state[z].get("phase"), now, hows.get(z), day_start)
        drifts = plan_adherence.detect(view, adh)
        for d in drifts:
            if not plan_adherence.due(adh, d, view.expected_day):
                continue
            if d.cls in plan_adherence.TRIPWIRES:
                _C.log(f"[{room.slug}] PLAN TRIPWIRE {d.cls} Z{d.zone}: {d.line} state={room.state.get(d.zone)}")
            words = d.line[:1].upper() + d.line[1:]
            if self._alert(d.key, "CS-713", d.title, f"{words}\n\n{d.suggestions[0]}" if d.suggestions else words,
                           room=room, zone=d.zone):
                plan_adherence.raised(adh, d, view.expected_day)
        notes = None
        if getattr(self, "jev", None) is not None:
            try:  # the brain's plan task (brain_bridge.plan_task): what a drift means, never a write
                notes = _C.brain_bridge.plan_task(self, room, now, view, drifts)
            except Exception as e:
                _C.log("plan task error", room.slug, e)
        room._plan_panel = plan_adherence.panel(view, drifts, notes, adh.get("bridge"))
        if json.dumps(adh, sort_keys=True, default=str) != before:
            self._save_state()

    def _strategy_preflight(self, room, zone, now):
        if getattr(room, "_strategy_batch_invalid", False):
            return "Strategy changed or held; recompute the irrigation batch on the next loop"
        previous = getattr(room, "strategy_snapshot", None) or {}
        before = (
            previous.get("required", False),
            previous.get("managed", set()),
            previous.get("zones", {}),
        )
        self._load_strategy_snapshot(room, now)
        current = room.strategy_snapshot
        hold = strategy_block(current, zone)
        if hold:
            room._strategy_batch_invalid = True
            return hold
        after = (
            current.get("required", False),
            current.get("managed", set()),
            current.get("zones", {}),
        )
        if before != after:
            room._strategy_batch_invalid = True
            return (
                "Strategy changed; recompute the irrigation decision on the next loop"
            )
        return None

    def _load_strategy_snapshot(self, room, now):
        state, attrs, _ = _C.ha_get(self._cs(room, "sensor", "strategy_plan"))
        room._strategy_raw = (state, attrs if isinstance(attrs, dict) else {})  # what plan adherence reads
        was_required = getattr(room, "strategy_required", False)
        snapshot = parse_snapshot(
            state, attrs, room.prefix, now.timestamp(), was_required
        )
        if (
            snapshot["required"]
            and not snapshot["error"]
            and snapshot["managed"] != set(room.zones)
        ):
            snapshot["error"] = (
                "Strategy zones do not match room setup; disarm and reconcile the draft"
            )
        changed = was_required != snapshot["required"]
        room.strategy_required = snapshot["required"]
        if changed:
            room._strategy_persisted = False
        if not getattr(room, "_strategy_persisted", True):
            if self._save_state():
                room._strategy_persisted = True
            else:
                # Never permit activation or a return to legacy behaviour without
                # preserving that decision across a controller/container restart.
                room.strategy_required = was_required or snapshot["required"]
                snapshot["required"] = True
                snapshot["error"] = "Strategy state could not be persisted"
        room.strategy_snapshot = snapshot
        if (getattr(room, "_adherence", None) or {}).get("bridge"):
            room.strategy_snapshot = self._bridged(room, snapshot, state, room._strategy_raw[1], now)

    def _bridged(self, room, snapshot, state, attrs, now):
        """The snapshot with a plan-day catch-up merged in (strategy_runtime.merge_bridge), or without it once it is
        over: the plan applied the day itself (its values should be the same: CS-713 if not), the plan, its zones or
        its revision changed, its day is no longer held by a stale probe, or the next lights-on came. The first pass
        that merges it reads every value back through the read path the engine uses; a mismatch drops it."""
        adh = room._adherence
        bridge = adh["bridge"]
        day = self._grow_day_start(room, now).isoformat()
        zones = {int(z): v for z, v in (bridge.get("zones") or {}).items()}
        rows = snapshot.get("zones") or {}
        why, caught = None, False
        if bridge.get("day") != day:
            why = "the next lights-on came"
        elif (state != "active" or not snapshot.get("required") or snapshot.get("error")
              or bridge.get("revision") != snapshot.get("revision")):
            why = "the plan changed or is held"
        elif not set(zones) <= set(snapshot.get("managed") or ()):
            why = "the plan's zones changed"
        elif all(str((rows.get(z) or {}).get("applied_day") or "") >= day for z in zones):
            why, caught = "the plan applied the day itself", True
            differ = [z for z in zones if (rows.get(z) or {}).get("parameters") != zones[z]]
            if differ:
                self._alert(f"plan_bridge_differs_{room.slug}", "CS-713",
                            "the values of the plan differ from the values that the controller applied",
                            f"The plan applied day {day} itself. Its values for zone(s) "
                            f"{', '.join(map(str, differ))} differ from the values that the controller applied while "
                            "the plan waited. This is not usual. The controller continues with the values of the "
                            "plan. Report this with the controller log.", room=room)
        elif attrs.get("degraded_kind") != "probe_stale":
            why = "the plan's day is no longer held by a stale probe"
        if why is None:
            merged = merge_bridge(snapshot, bridge, day)
            if not bridge.get("checked"):
                room.strategy_snapshot = merged
                read = {(z, k): self._zone_num(room, z, k, None) for z, values in zones.items() for k in values}
                wrong = [(z, k) for (z, k), got in read.items()
                         if got is None or abs(got - float(zones[z][k])) > 1e-6]
                if wrong:
                    why = f"read back {wrong[0][1]} on zone {wrong[0][0]} wrong"
                    adh["cooldown_until"] = (now + timedelta(days=7)).isoformat(timespec="minutes")
                    self._alert(f"plan_bridge_{room.slug}", "CS-713", "today's plan targets could not be applied",
                                "The controller applied the plan targets of today while the plan waited. It could "
                                f"not read them back ({why}). It went back to the targets of the plan, and does not "
                                "try again for 7 days. Report this with the controller log.", room=room)
                else:
                    bridge["checked"] = True
                    self._save_state()
                    return merged
            else:
                return merged
        _C.log(f"[plan] {room.slug} catch-up of day {bridge.get('day')} ended: {why}")
        adh["bridge"] = None
        if caught:
            adh["bridge_outcome"] = bridge.get("day")
        room.strategy_snapshot = snapshot
        room._strategy_batch_invalid = True
        self._save_state()
        return snapshot
