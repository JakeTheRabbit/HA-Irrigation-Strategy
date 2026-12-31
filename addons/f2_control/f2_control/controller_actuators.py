"""Hardware fault latching/recovery, inflight reconciliation, shot execution, flow meters, and safe shutdown."""

from __future__ import annotations

from crop_steering_engine.defaults import CONTROLLER_FALLBACKS as FALLBACK
from crop_steering_engine.flow import reconcile as reconcile_flow
from crop_steering_engine.flow import to_litres
from crop_steering_engine.ids import new_id
from datetime import timedelta
from datetime import timezone
from room_model import room_gate
import guards
import ha_pass_cache
import math
import os
import signal
import sys

_C = None


def _bind(controller_module):
    """Bind the parent controller module so monkeypatched helpers/constants resolve dynamically."""
    global _C
    _C = controller_module


class ActuatorShotMixin:
    @staticmethod
    def _hardware_entities(room):
        return {
            e
            for e in (
                room.hw.get("pump"),
                room.hw.get("mainline"),
                *room.hw.get("valves", {}).values(),
            )
            if e
        }

    @staticmethod
    def _undrivable(room, zone):
        """This zone's valve and the room's main line and pump that have no row in ACTUATORS. Setup refuses
        them; one mapped by hand holds its zone (CS-313) and is never sent a command."""
        hw = room.hw
        return [e for e in (hw.get("pump"), hw.get("mainline"), hw["valves"].get(zone))
                if e and e.split(".", 1)[0] not in _C.ACTUATORS]

    @staticmethod
    def _fault_record(fault, fallback_entities=()):
        entities = fault.get("entities") if isinstance(fault, dict) else None
        # Which switches did not read OFF, and how: a fault saved by an older controller has none.
        switches = fault.get("switches") if isinstance(fault, dict) else None
        return {
            "switches": [
                s
                for s in (switches if isinstance(switches, list) else [])
                if isinstance(s, dict) and isinstance(s.get("problem"), str)
            ],
            "reason": (
                str(fault.get("reason", "unconfirmed hardware close"))
                if isinstance(fault, dict)
                else "unconfirmed hardware close"
            ),
            "entities": (
                entities
                if isinstance(entities, list)
                and entities
                and all(isinstance(e, str) and e for e in entities)
                else sorted(fallback_entities)
            ),
        }

    @staticmethod
    def _fault_words(fault):
        """What a hardware fault was, in words: where, then each switch that did not read OFF and
        how ("zone 1 shot end: Pump (switch.pump) still read ON 16 s after it was switched off")."""
        told = []
        for s in fault.get("switches") or []:
            what = _C.CLOSE_FAILURES.get(s["problem"], f"read \"{s.get('state')}\" instead of OFF")
            entity = s.get("entity_id")
            if not entity:
                told.append(f"a pump or valve {what}")
                continue
            name = s.get("name")
            told.append(f"{name} ({entity}) {what}" if name and name != entity else f"{entity} {what}")
        return f"{fault['reason']}: {'; '.join(told)}" if told else fault["reason"]

    def _hardware_fault_block(self, room):
        entities = self._hardware_entities(room)
        for owner in self.rooms:
            fault = owner.hardware_fault
            if fault and (owner is room or entities.intersection(fault["entities"])):
                if owner is room:
                    return f"hardware fault (CS-301): {self._fault_words(fault)}"
                return (
                    f"hardware fault in {self._where(owner) or owner.slug} (CS-301), which shares "
                    f"this hardware: {self._fault_words(fault)}"
                )
        discovered = {r.slug for r in self.rooms}
        for slug, block in getattr(self, "_saved_room_blocks", {}).items():
            if (
                slug in discovered
                or not isinstance(block, dict)
                or "_hardware_fault" not in block
            ):
                continue
            fault = self._fault_record(block["_hardware_fault"])
            # If orphan metadata is damaged there is no safe hardware mapping to
            # infer: hold until its owner returns and can be verified explicitly.
            if not fault["entities"] or entities.intersection(fault["entities"]):
                return (
                    f"hardware fault in undiscovered room {slug}: {fault['reason']}; "
                    "restore the room descriptor before verified disarm/recovery"
                )
        return None

    def _hardware_fault_short(self, room):
        """A hardware fault holding this room, as each zone's status says it: briefly, with its code
        ("hardware fault (CS-301)"); the room's alert and notification name the switch. None when
        there is none."""
        block = self._hardware_fault_block(room)
        return block.split(":", 1)[0] if block else None

    def _latch_hardware_fault(self, room, reason, switches=None):
        room.hardware_fault = {
            "reason": reason,
            "entities": sorted(self._hardware_entities(room)),
            "switches": list(switches or []),
        }
        saved = self._save_state()
        self._alert_hardware_fault(room, saved)

    def _alert_hardware_fault(self, room, saved=True):
        self._alert(
            f"hardware_fault_{room.slug}",
            "CS-301",
            "CRITICAL hardware fault, no shots",
            f"{self._fault_words(room.hardware_fault)}.\n\nA pump or a valve did not read back off after "
            "the controller closed it. The controller stops the shots on this hardware and in each room "
            f"that shares it. CAUTION: Set the kill switch ({room_gate(room)}) of each of these rooms to "
            "off. A pump or a valve that stays on can flood the room. Check the switch at the device and "
            "in Home Assistant. The hold clears within a minute when all the pumps and valves read OFF. "
            "Then set the kill switch to on again."
            + (
                ""
                if saved
                else " THE FAULT COULD NOT BE SAVED. CAUTION: Do not restart the controller before the "
                "repair. A restart can lose the hold."
            ),
            room=room,
        )

    def _recover_hardware_faults(self):
        for room in self.rooms:
            fault = room.hardware_fault
            if not fault:
                continue
            entities = set(fault["entities"])
            affected = [
                r
                for r in self.rooms
                if r is room or entities.intersection(self._hardware_entities(r))
            ]
            if not all(_C.ha_get(room_gate(r))[0] == "off" for r in affected):
                continue
            for affected_room in affected:
                entities.update(self._hardware_entities(affected_room))
            if not entities or not all(_C.hw_get(e)[0] == "off" for e in entities):
                continue
            room.hardware_fault = None
            # an interrupted shot's record is settled too: every switch it could name reads OFF
            inflight, room.shot_inflight = getattr(room, "shot_inflight", None), None
            if not self._save_state():
                room.hardware_fault = fault  # clearing must also survive a restart
                room.shot_inflight = inflight
                continue
            _C.log(
                f"[{room.slug}] hardware hold (CS-301) cleared: watering is off and every pump and valve "
                "reads OFF; switch watering back on to resume"
            )
            if inflight and self._alerted.pop(f"inflight_{room.slug}", None):  # its card too (CS-308, CS-309)
                _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_inflight_{room.slug}")
            # The next hold is a new fault: announce it, don't take it for this one still quiet.
            self._alerted.pop(f"hardware_fault_{room.slug}", None)
        for room in self.rooms:
            if room.hardware_fault and f"hardware_fault_{room.slug}" not in self._alerted:
                # A hold latched while Home Assistant was unreachable (a failed close, typically) was never
                # announced, and one found at start-up is announced once: say it until HA has it.
                self._alert_hardware_fault(room)

    @staticmethod
    def _inflight_record(saved):
        """A saved write-ahead shot record (see _execute_shot), or None when absent or unusable."""
        if not isinstance(saved, dict):
            return None
        # A main line or pump of "" is none: the setup wizard writes "" for a room without one, and a record
        # that a version before this line saved with it must still be usable. A shot always has a valve.
        entities = {key: None if key != "valve" and saved.get(key) == "" else saved.get(key)
                    for key in ("valve", "mainline", "pump")}
        if (
            type(saved.get("zone")) is not int
            or not isinstance(saved.get("started"), str)
            or not any(entities.values())
            or not all(v is None or (isinstance(v, str) and v) for v in entities.values())
        ):
            return None
        record = {"zone": saved["zone"], **entities, "started": saved["started"]}
        if isinstance(saved.get("opened_at"), dict):
            record["opened_at"] = {
                str(k): str(v)
                for k, v in saved["opened_at"].items()
                if isinstance(k, str) and isinstance(v, str)
            }
        if isinstance(saved.get("opened_done"), str):
            record["opened_done"] = saved["opened_done"]
        return record

    def _reconcile_inflight(self):
        """Top of every loop, so also at start-up: settle any shot whose close was never confirmed."""
        for room in self.rooms:
            record = getattr(room, "shot_inflight", None)
            if record and not self._busy:
                try:
                    self._reconcile_room_inflight(room, record)
                except Exception as e:  # the recovery path must never stop the loop
                    _C.log("interrupted-shot check failed", room.slug, e)

    def _reconcile_room_inflight(self, room, rec):
        """Close what an interrupted shot opened, and nothing else.

        The record names the valve, main line and pump the shot opened, and when (_execute_shot writes it
        before opening anything). People run this hardware by hand: the tank is circulated for well over
        20 minutes to heat it, and zones are hand-watered with the valves and main line open. So:
          * the room's kill switch is not asked: a shot this controller opened is closed whatever the
            switch reads. "Watering off" means no water, and the alert for a switch that will not close
            (CS-301) itself says to set it to off. (Before, nothing was touched while it was not ON.)
          * a switch is closed only if it has been ON since this shot opened it (Home Assistant's
            last_changed inside INFLIGHT_OPEN_WINDOW_S of the record's start, or, when a Home Assistant
            restart or the switch reconnecting has moved last_changed, its recorded history ON since
            then). One a person has switched since, or that was already on, is theirs: it is left
            alone, and so is everything upstream of it (valve -> main line -> pump), and the record is
            closed;
          * the main line and pump are left alone while another valve on the same line is open, and the
            pump while any hold (dosing, fill, flush, circulation) is on;
          * manifold, circulation and tank-fill relays are never touched: the record only names the
            room's mapped valve, main line and pump.
        """
        zone = rec["zone"]
        tag = f"[{room.slug}] Z{zone} interrupted shot (started {rec['started']})"
        order = [e for e in (rec.get("valve"), rec.get("mainline"), rec.get("pump")) if e]
        reads = {e: _C.hw_get(e) for e in order}
        if all(read[0] == "off" for read in reads.values()):
            self._clear_inflight(room, f"{tag}: its valve/main line/pump read OFF - record closed")
            return
        if all(read[0] is None for read in reads.values()) and _C.ha_get_status(order[0])[0] != 404:
            # Home Assistant did not answer: nothing can be read or closed; try again next loop. One that
            # answers "no such entity" (404) did answer: that is a switch that cannot be read (CS-309, below).
            return
        close, left, unsure, why = self._inflight_plan(room, rec, reads)
        if close:
            failures = self._switch_off_failures(close)
            if failures and _C._GATE.state == "all":
                return  # Home Assistant refuses this controller's token: not a switch that is stuck; next loop
            if failures:
                if not room.hardware_fault:
                    self._latch_hardware_fault(room, f"zone {zone} interrupted shot", failures)
                self._alert(
                    f"inflight_{room.slug}",
                    "CS-308",
                    "CRITICAL, the hardware of an interrupted shot is still ON",
                    f"A shot that started {rec['started']} did not end correctly. The controller "
                    "stopped or lost Home Assistant during the shot, or a switch did not read back off "
                    "at the end. The controller set what the shot opened to off, but it still does not "
                    "read OFF. Water can still flow. CAUTION: Go to the room now, and stop the device by "
                    "hand if water flows. Water that flows can flood the room. The controller tries again "
                    f"each loop.\n\nStill ON: {', '.join(close)}",
                    room=room,
                    zone=zone,
                )
                return
            _C.log(f"{tag}: switched off {', '.join(close)} (ON since the shot opened them)")
        if unsure:
            self._alert(
                f"inflight_{room.slug}",
                "CS-309",
                "the hardware of an interrupted shot can still be ON",
                f"A shot that started {rec['started']} did not end. The controller cannot read what "
                "the shot opened, or Home Assistant has no time for its last change or no history since "
                "the shot started. So the controller cannot tell if a person changed it. The controller "
                "does not touch it, and checks again each loop. Check it now. If water flows, set it to "
                "off by hand. When the controller can read it, it sets to off only what it can prove "
                "that this shot opened. It leaves all other devices on for you."

                f"\n\nCan't be read: {', '.join(unsure)}",
                room=room,
                zone=zone,
            )
            return
        if left:
            self._clear_inflight(room, f"{tag}: left {', '.join(left)} alone ({why}) - record closed")
            return
        self._clear_inflight(room, f"{tag}: closed and read back OFF - record closed")

    def _inflight_plan(self, room, rec, reads, deadline=None):
        """Which of a recorded shot's switches are provably its own -> (close, left, unsure, why).

        Walks valve -> main line -> pump. A switch is the shot's own while it has been ON since the shot
        opened it (last_changed inside INFLIGHT_OPEN_WINDOW_S of the record's start; when last_changed is
        outside it, the switch's recorded history decides, because a Home Assistant restart or a
        reconnect moves last_changed too). The walk stops at the first switch that is not: one a person
        switched since, or that was on before, is theirs (`left`, with everything upstream of it), and so
        are the main line and pump while another valve on the line is open, and the pump while a hold is
        on. One that cannot be read, has no change time, or has no readable history stops it too
        (`unsure`): whose it is cannot be told. Inside the stop's `deadline` (a _Stop), so does a read
        it needed that was not made in time or not answered (a hold or another valve it could not read
        may be on); each read keeps time for the offs of what it would prove and of what is proven."""
        order = [e for e in (rec.get("valve"), rec.get("mainline"), rec.get("pump")) if e]
        started = _C._aware(rec.get("started"))
        opened_done = _C._aware(rec.get("opened_done"))
        opened_map = rec.get("opened_at") if isinstance(rec.get("opened_at"), dict) else {}
        lo, hi = _C.INFLIGHT_OPEN_WINDOW_S
        if opened_done is not None and started is not None:
            hi = max(hi, (opened_done - started).total_seconds() + 30.0)
        close, line_in_use = [], None
        for i, ent in enumerate(order):
            read = reads[ent]
            if read[0] == "off":
                continue
            changed = _C._aware(getattr(read, "last_changed", None))
            if read[0] != "on" or changed is None or started is None:
                return close, [], order[i:], ""
            part = None if deadline is None else deadline.keeping(len(close) + 1)
            recorded_ts = opened_map.get(ent)
            matched_recorded = bool(recorded_ts) and changed.isoformat() == str(recorded_ts)
            if not matched_recorded and not lo <= (changed - started).total_seconds() <= hi:
                # A Home Assistant restart or the switch reconnecting also moves last_changed: ask the
                # recorder whether anyone switched it since the shot opened it.
                own = _C._on_since_shot(_C._history(ent, started + timedelta(seconds=lo), part), started, window=(lo, hi))
                if own is None:
                    return close, [], order[i:], ""
                if not own:
                    return close, order[i:], [], f"{ent} changed at {changed.isoformat()}, not when the shot opened it"
            if ent != rec.get("valve"):
                if line_in_use is None:
                    line_in_use = self._line_in_use(room, rec, part)
                    if line_in_use is None:
                        return close, [], order[i:], ""
                if line_in_use:
                    return close, order[i:], [], "another valve on this line is open"
            if ent == rec.get("pump"):
                hold = self._hold_on(room, part)
                if hold is None:
                    return close, [], order[i:], ""
                if hold:
                    return close, order[i:], [], "a hold (dosing / fill / flush / circulation) is on"
            close.append(ent)
        return close, [], [], ""

    @staticmethod
    def _hold_split(entry):
        """(room slug, entity) of one hold_entities entry: `room=entity` holds that room, a bare entity every
        room ("*")."""
        name, sep, entity = str(entry).strip().partition("=")
        return (name.strip(), entity.strip()) if sep else ("*", name)

    def hold_ids(self):
        """Every hold entity, without its room: what Home Assistant is asked whether it has (_check_holds)."""
        out = []
        for entry in self.hold_entities:
            entity = self._hold_split(entry)[1]
            if entity and entity not in out:
                out.append(entity)
        return out

    def holds_for(self, room):
        """The holds (hold_entities) that stop this room's shots: one set for every room, one set for this room,
        and one set for a room that shares this room's pump or mainline (one feed path stops together). One that
        names a room this controller does not have holds every room, so a typo in a room's name stops shots
        rather than letting them through."""
        hw = getattr(room, "hw", None) or {}
        line = {hw.get("pump"), hw.get("mainline")} - {None, ""}
        rooms = list(getattr(self, "rooms", None) or [])
        known = {getattr(r, "slug", None) for r in rooms}
        mine = {getattr(room, "slug", None)}
        for r in rooms:
            other = getattr(r, "hw", None) or {}
            if line & ({other.get("pump"), other.get("mainline")} - {None, ""}):
                mine.add(getattr(r, "slug", None))
        out = []
        for entry in self.hold_entities:
            slug, entity = self._hold_split(entry)
            if entity and (slug == "*" or slug in mine or slug not in known) and entity not in out:
                out.append(entity)
        return out

    def _hold_on(self, room, deadline=None):
        """A hold of this room (holds_for) is on. Inside the stop's `deadline` (a _Stop), None when one was not
        read in time or not answered and none read is on: it may be on."""
        holds = self.holds_for(room)
        if deadline is None:
            return any(self._on(f, False) for f in holds)
        unread = False
        for entity in holds:
            v = _C._read(entity, deadline)[0]
            if v is None:
                unread = True
            elif v not in ("unknown", "unavailable", "") and str(v).lower() in _C.ON_STATES:
                return True
        return None if unread else False

    def _switch_off_failures(self, entities):
        """As _switch_off_confirmed, saying which did not read back OFF and how (_close_failures):
        empty when every one did."""
        refused = []
        for index, entity in enumerate(entities):
            if index == 1:
                _C.time.sleep(1)
            if not _C.hw_call(entity, False):
                refused.append(entity)
        if not refused and self._confirm_switches(entities, "off"):
            return []
        return self._close_failures(entities, refused)

    @staticmethod
    def _close_failures(entities, refused=()):
        """Each switch that did not read OFF after a close, and how (CLOSE_FAILURES): Home Assistant
        refused to switch it off, or it reads ON, unavailable, unknown or nothing. When every one
        reads OFF by now, one was late: the read-back gave up first, so the hold stands and says so."""
        failures = []
        for entity in entities:
            state, attributes = _C.hw_get(entity)[:2]
            if entity not in refused and state == "off":
                continue
            problem = (
                "refused"
                if entity in refused
                else state
                if state in ("on", "unavailable", "unknown")
                else "unreadable"
                if state is None
                else "other"
            )
            record = {"entity_id": entity, "problem": problem}
            name = attributes.get("friendly_name") if isinstance(attributes, dict) else None
            if isinstance(name, str) and name.strip():
                record["name"] = name.strip()
            if problem == "other":
                record["state"] = state
            failures.append(record)
        return failures or [{"entity_id": None, "problem": "late"}]

    def _switch_off_confirmed(self, entities, deadline=None):
        """Switch these off, the valve first and then back up the line as after a normal shot, and
        report whether every one reads back OFF (inside the stop's `deadline`, a _Stop, when given)."""
        ok = _C._switch_off(entities[0], deadline, len(entities) - 1)
        if len(entities) > 1:
            _C._pause(1, deadline)
        for i, ent in enumerate(entities[1:], 2):
            ok = _C._switch_off(ent, deadline, len(entities) - i) and ok
        return ok and self._confirm_switches(entities, "off", deadline)

    def _line_in_use(self, room, rec, deadline=None):
        """Another valve fed by this shot's main line or pump is open: someone is watering through it.
        Inside the stop's `deadline` (a _Stop), None when one was not read in time or not answered and
        none read is open: it may be."""
        line = {rec.get("mainline"), rec.get("pump")} - {None, ""}  # no main line is not a line that is shared
        unread = False
        for other in self.rooms:
            if other is not room and not line & {other.hw.get("mainline"), other.hw.get("pump")}:
                continue
            for valve in other.hw.get("valves", {}).values():
                if not valve or valve == rec.get("valve"):
                    continue
                v = _C._read(valve, deadline)[0]
                if v == "on":
                    return True
                unread = unread or (deadline is not None and v is None)
        return None if unread else False

    def _say_open(self, room, remaining):
        """In a round of a shot's wait, with `remaining` s of the shot left: tell Home Assistant the shot is
        open, once. The write is optional, as a keep-alive's is (_keep_alive): it is kept short, fits in the
        time the shot has left with a second to spare, and after INFLIGHT_SAY_TRIES rounds that failed it is
        given up. `opened_s`: how long ago the shot began to open, by this controller's monotonic clock, so
        every switch of the shot went on within that time before the write. `max_s`: what is left of the
        shot and INFLIGHT_CLOSE_S, by when a controller that still runs has closed it. ("idle" can come
        later: it is written when the whole pass is over.)"""
        due = getattr(room, "_inflight_due", None)
        timeout = min(0.5, (remaining - 1) / 2)
        if due is None or timeout < 0.25:
            return
        if getattr(room, "_inflight_said", None) is None:
            # Since the start it is not known what Home Assistant has: an "open" of a shot this controller
            # has no record of may stand there, and it is all the integration has to close that shot.
            return
        due["tries"] += 1
        self._say_inflight(room, {"opened_s": round(_C.time.monotonic() - due["at"], 1),
                                  "max_s": round(remaining + _C.INFLIGHT_CLOSE_S, 1)}, timeout=timeout)
        if room._inflight_said == "open" or due["tries"] >= _C.INFLIGHT_SAY_TRIES:
            room._inflight_due = None

    def _say_inflight(self, room, shot=None, timeout=3):
        """Tell Home Assistant which shot is open, as sensor.crop_steering_<prefix>shot_in_flight.

        `shot` ({opened_s, max_s}, from _say_open, in a shot's wait): state "open" with what the shot opened
        (its record), the holds, the other valves on its line and the two lengths. Without `shot`: state
        "idle" when no record is left and this controller has not written "idle" since its last "open" or
        its start. That is asked once a pass, after the pass's last pump closed (loop_once), and at a stop
        (_say_stopped): never before or between shots (R5). While a record stays (its close is not
        confirmed) nothing is written: the "open" stands. No record left does not mean every device is off:
        the controller leaves a pump under a hold, and a device a person switched, on purpose.

        At a start the controller does not know what Home Assistant has. An "open" can be there with no
        record here: the state file was lost, or its record could not be used. So the first "idle" is
        written only after that "open" was read and every device it names reads off (_inflight_settled);
        until then it stands, for the integration to act on, and no later shot writes over it (_say_open).

        The integration reads the state. When `max_s` and a margin have passed and it is still "open", it
        switches off what the shot opened and is still on, by the rules of _inflight_plan. Best effort: a
        write that fails never stops a shot, and that shot then has no second guard, as before this existed.
        A shot that dies while it opens, before its "open" is written, has none either."""
        try:
            rec = getattr(room, "shot_inflight", None)
            said = getattr(room, "_inflight_said", None)
            if shot is None:
                if rec or said == "idle" or (said is None and not self._inflight_settled(room)):
                    return
                state, attrs = "idle", {}
            else:
                line = {rec.get("mainline"), rec.get("pump")} - {None, ""}
                others = [valve for other in self.rooms
                          if other is room or line & {other.hw.get("mainline"), other.hw.get("pump")}
                          for valve in other.hw.get("valves", {}).values() if valve and valve != rec.get("valve")]
                state, attrs = "open", {
                    **rec, **shot, "holds": self.holds_for(room), "line_valves": sorted(set(others)),
                    "controller_instance": self.instance_id}
            room._inflight_said = "owed"  # not known until Home Assistant answers: an "idle" is owed
            status = _C.ha_set(f"sensor.crop_steering_{room.prefix}shot_in_flight", state,
                            {**attrs, "engine": _C.PRODUCT, "friendly_name": "Shot in flight (controller)"},
                            timeout=timeout)
            if status is not None and status < 300:
                room._inflight_said = state
        except Exception as e:  # never in the way of a shot or of the loop
            _C.log("shot-in-flight state not written", room.slug, e)

    def _inflight_settled(self, room):
        """At a start, with no record here: whether "idle" may be written over what Home Assistant has. Yes
        when it has no such state or not an "open", when the "open" is not one a controller wrote (a device
        that is not a name), when every device that "open" names reads off or is one Home Assistant no
        longer has, or when the "open" is INFLIGHT_STALE_S past its own time, by Home Assistant's stamps
        (the integration has had its time with it). No when a device does not read off or cannot be read,
        or when Home Assistant did not answer: asked again after the next pass, and said once in the log,
        because until then no shot of the room is written (_say_open)."""
        status, read = _C.ha_get_status(f"sensor.crop_steering_{room.prefix}shot_in_flight", timeout=2)
        if status == 404:
            return True
        if status != 200:
            return False
        state, attrs = read[0], read[1] or {}
        if state != "open":
            return True
        devices = [attrs.get(key) for key in ("valve", "mainline", "pump") if attrs.get(key)]
        if not all(isinstance(entity, str) for entity in devices):
            return True  # not a state this controller wrote
        waits = None
        for entity in devices:
            answered, device = _C.ha_get_status(entity, timeout=2)
            if answered == 404:
                continue  # Home Assistant no longer has it: nothing of it is on
            if answered != 200 or _C.hw_state(entity, device[0]) != "off":
                waits = entity
                break
        if waits is None:
            return True
        written, now = _C._aware(read[2]), read.served_at or _C.datetime.now(timezone.utc)
        long = attrs.get("max_s")
        if (written is not None and isinstance(long, (int, float)) and not isinstance(long, bool)
                and (now - written).total_seconds() >= long + _C.INFLIGHT_STALE_S):
            _C.log(f"[{room.slug}] the shot-in-flight state of an earlier run is long past its time ({waits} "
                "does not read off): written over")
            return True
        if not getattr(room, "_inflight_waits_said", False):
            room._inflight_waits_said = True
            _C.log(f"[{room.slug}] Home Assistant has a shot of an earlier run as open and {waits} does not read "
                "off: left for the integration to close; this room's shots are not written until it is settled")
        return False

    def _clear_inflight(self, room, message):
        room.shot_inflight = None
        self._save_state()
        _C.log(message)
        if self._alerted.pop(f"inflight_{room.slug}", None):
            _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_inflight_{room.slug}")

    def _operator_stop(self, room, zone, step, until=None, holds=False):
        """The operator's own switches for a shot, read in turn, each read bounded by `step` and by what
        is left to the monotonic `until` (none starts once it has passed): ("refused", None) when Home
        Assistant refuses this controller's token, ("abort", entity) for a definitive kill OFF / room
        OFF / zone OFF / override ON, else None. With `holds` (a shot still opening; _wait_shot reads
        them itself, with the valve) also ("external", entity) for a hold, or under a waste-valve rule
        the waste valve, that reads ON, as in _wait_shot."""
        for entity, stop_state in (
            (room_gate(room), "off"),
            (f"switch.crop_steering_{room.prefix}room_active", "off"),
            (f"switch.crop_steering_{room.prefix}zone_{zone}_enabled", "off"),
            (
                f"switch.crop_steering_{room.prefix}zone_{zone}_manual_override",
                "on",
            ),
        ):
            remaining = step if until is None else until - _C.time.monotonic()
            if remaining <= 0:
                return None
            if _C._GATE.state == "all":
                return ("refused", None)
            # Account for network time, and never start a read longer than what remains.
            # HTTP/socket scheduling can still overshoot; the caller measures time rather
            # than pretending sleep time was delivery.
            state = _C.ha_get(entity, timeout=min(step, remaining))[0]
            if state == stop_state:
                return ("abort", entity)
        waste = (room.waste,) if holds and self._waste_rule(room) != "Off" else ()
        for entity in [e for e in (*(self.holds_for(room) if holds else ()), *waste) if e]:
            remaining = step if until is None else until - _C.time.monotonic()
            if remaining <= 0:
                return None
            if _C._GATE.state == "all":
                return ("refused", None)
            if str(_C.hw_get(entity, timeout=min(step, remaining))[0]).lower() in _C.ON_STATES:
                return ("external", entity)
        return None

    def _wait_shot(self, room, zone, duration_s, started=None):
        """Wait to a monotonic deadline, including HA latency and valve-open command time.

        Check kill/override, the holds and the shot's valve between <=2 s sleeps using bounded
        reads. This remains synchronous: other rooms wait and network/device delays can delay
        shutdown. Returns actual seconds elapsed and what ended the shot early, or None:
          ("abort", entity): a definitive kill OFF / room OFF / zone OFF / override ON. The
            operator's own switches are read first in every round, so they win.
          ("refused", None): Home Assistant refused this controller's token (_AuthGate, a container):
            the shot closes as after a kill-switch abort, with nothing sent but its own offs.
          ("external", entity): something else closed the feed path: a hold (hold_entities) reads
            ON (the test _blocked applies before a shot), or the shot's own valve reads OFF. The
            caller closes only what is still this shot's (_close_cut_short).
        An unreadable entity retains the existing in-flight policy: it ends nothing.
        """
        started = _C.time.monotonic() if started is None else started
        deadline = started + duration_s
        step = 2.0
        valve = room.hw.get("valves", {}).get(zone)
        valve_seen_on = False
        # The waste valve, under a waste-valve rule: opened during the shot, it ends it (CS-307).
        waste = (room.waste,) if self._waste_rule(room) != "Off" else ()
        while _C.time.monotonic() < deadline:
            self._check_signal()
            stop = self._operator_stop(room, zone, step, deadline)
            if stop:
                return _C.time.monotonic() - started, stop
            for entity in [e for e in (*self.holds_for(room), *waste, valve) if e]:
                remaining = deadline - _C.time.monotonic()
                if remaining <= 0:
                    break
                if _C._GATE.state == "all":
                    return _C.time.monotonic() - started, ("refused", None)
                state = _C.hw_get(entity, timeout=min(step, remaining))[0]
                if entity != valve:
                    ended = str(state).lower() in _C.ON_STATES
                else:
                    # Right after turn_on Home Assistant can still show the valve's old OFF (a Zigbee
                    # plug reports its new state up to ~1.6 s late): only an OFF after it was seen ON
                    # is somebody closing it.
                    ended = state == "off" and valve_seen_on
                    valve_seen_on = valve_seen_on or state == "on"
                if ended:
                    return _C.time.monotonic() - started, ("external", entity)
            self._say_open(room, deadline - _C.time.monotonic())  # after the round's reads: they are never later for it
            self._keep_alive(deadline - _C.time.monotonic())
            remaining = deadline - _C.time.monotonic()
            if remaining > 0:
                # A dose or batch running goes on through the wait: a batch's open fill valve is still
                # watched for its full sensor (dosing_runner._fill). With none running, a plain sleep.
                if self.dosing is not None and self.dosing.running():
                    self._sleep_for(min(step, remaining))
                else:
                    _C.time.sleep(min(step, remaining))
        return _C.time.monotonic() - started, None

    @staticmethod
    def _hold_label(entity):
        name = str(entity or "").split(".")[-1].lower()
        if any(w in name for w in ("dosing", "dose", "injecting")):
            return "batch tank filling / dosing"
        if "fill" in name:
            return "batch tank filling"
        if "flush" in name:
            return "tank flushing"
        return name.replace("_", " ") or "external hold"

    def _cut_short_reason(self, room, zone, by, open_s, duration_s):
        valve = room.hw.get("valves", {}).get(zone)
        if by == valve:
            cause = f"valve closed externally ({by})"
        elif by == getattr(room, "waste", None):
            cause = f"waste valve opened ({by})"
        else:
            cause = f"{self._hold_label(by)} started ({by})"
        return f"Stopped after {open_s:.0f} s of {duration_s:.0f} s — {cause}"

    def _close_cut_short(self, room, zone, by, elapsed, duration_s, valve_opened, unconfirmed=None):
        """Close a shot that something else cut short (see _wait_shot) -> seconds its valve was open.

        The shot's valve and main line are its own: each is switched off unless it already reads OFF
        (a guard automation closed it first; it is not touched again). So is its pump, but never while
        a hold is ON: dosing, a fill, a flush or circulation owns the pump now, as in _inflight_plan.
        Only what this switches off is read back, so a feed path somebody else closed never latches a
        hardware hold. A switch of the shot's own that will not close still does, and the shot stays
        recorded for the reconciler.

        The seconds come from Home Assistant's last_changed for the valve when it reads OFF and that
        change falls between this shot opening it and the interruption being seen: it closed before
        the controller looked. Otherwise (still open, or no usable change time) they run to when the
        interruption was seen.

        `unconfirmed` (a shot cut short while it opened): the switch it had sent ON and not yet read back
        ON. Its OFF may only be its old state, the ON still to land, so it is switched off whatever it reads.
        """
        valve, mainline, pump = room.hw["valves"].get(zone), room.hw.get("mainline"), room.hw.get("pump")
        reads = {e: _C.hw_get(e) for e in (valve, mainline, pump) if e}
        close = [e for e in (valve, mainline) if e and (e == unconfirmed or reads[e][0] != "off")]
        left = []
        if pump and (pump == unconfirmed or reads[pump][0] != "off"):
            (left if any(self._on(f, False) for f in self.holds_for(room)) else close).append(pump)
        failures = self._switch_off_failures(close) if close else []
        if failures:
            if _C._GATE.state != "all":
                self._latch_hardware_fault(room, f"zone {zone} shot cut short", failures)
        else:
            room.shot_inflight = None  # as after a normal close: nothing of this shot's is left open
            self._save_state()
        changed = _C._aware(getattr(reads[valve], "last_changed", None)) if reads[valve][0] == "off" else None
        closed_after = (changed - valve_opened).total_seconds() if changed else None
        open_s = closed_after if closed_after is not None and 0 <= closed_after <= elapsed else elapsed
        what = (f"a device other than this controller set its valve {by} to OFF" if by == valve
                else f"the waste valve {by} opened" if by == getattr(room, "waste", None)
                else f"the hold {by} started")
        outcome = " ".join(
            ([f"The controller set {', '.join(close)} to off."] if close else [])
            + ([f"The controller left {', '.join(left)} on, because a hold uses it now."] if left else [])
        ) or "Nothing that the shot opened was still on."
        _C.log(f"[{room.slug}] Z{zone} shot cut short after {open_s:.1f}/{duration_s:.0f}s: {what}. {outcome}")
        self._alert(
            f"cutshort_{room.slug}_z{zone}",
            "CS-307",
            "shot stopped early by an external change",
            f"The shot stopped after {open_s:.0f} s of {duration_s:.0f} s, because {what}. The controller "
            f"counts only the water of those {open_s:.0f} s. {outcome}",
            room=room,
            zone=zone,
        )
        return open_s

    @staticmethod
    def _confirm_switches(entities, want, deadline=None, reads=None, stop=None, until=None,
                          first=None):
        """True only when every switch reads back `want`. Each state read is added to `reads` when given.

        With `stop` (a shot opening: _operator_stop for it), `stop(end of this stage)` is asked at most every
        2 s before a pause, and an answer raises _ShotStopped; each read is then also bounded by what is left of the
        read-back, so a hanging Home Assistant cannot stretch it while the shot's switches are on. With
        `until` (the monotonic clock) the read-back gives up then, whatever is left of its 16 s.

        Zigbee/MQTT plugs accept a command at once but report the new state later
        (a pump's OFF report: usually under 1 s; 1.6 s on 15 Sep and about 10 s on 28 Sep 2026 on a
        live install). A read-back that gives up too early latches a false hardware hold; one that
        waits too long stalls every room (this loop is synchronous) before a real stuck-open is caught.
        On the way out (SIGTERM) it gives up when the stop's `deadline` (a _Stop) runs out.
        """
        if first is None:
            first = _C.CONFIRM_FIRST_READ_S

        asked = [None]  # when stop() was last asked

        def check(end):
            if stop is not None and (asked[0] is None or _C.time.monotonic() - asked[0] >= 2.0):
                asked[0] = _C.time.monotonic()
                by = stop(end)
                if by:
                    raise _C._ShotStopped(by)

        def read(ent, end):
            if stop is not None:
                state = _C.hw_get(ent, timeout=min(8.0, max(_C.CONFIRM_POLL_S, end - _C.time.monotonic())))[0]
            else:
                state = _C._read(ent, deadline)[0]
            if reads is not None:
                reads.append(state)
            return state

        def settled(window, first):
            end = _C.time.monotonic() + window
            if deadline is not None:
                end = min(end, deadline.until)
            if until is not None:
                end = min(end, until)
            check(end)
            _C._pause(first, deadline)
            while True:
                if deadline is not None and deadline.timeout(8) is None:
                    return False  # no read-back fits in what is left of the stop
                if all(read(ent, end) == want for ent in entities):
                    return True
                if _C.time.monotonic() >= end:
                    return False
                check(end)
                _C._pause(_C.CONFIRM_POLL_S, deadline)

        # First read at 1 s (`first`: sooner inside a shorter prime or lead), exactly as before, so a plug
        # that reports promptly costs nothing extra. A late report is then re-read every 0.5 s up to 6 s.
        # The pump has already been commanded OFF by the time this runs.
        if settled(_C.CONFIRM_TIMEOUT_S, first):
            return True
        if deadline is not None and deadline.timeout(8) is None:
            return False
        if until is not None and _C.time.monotonic() >= until:
            return False
        # Then 10 s more: 16 s in all (a report about 10 s late was seen on a live install), still inside
        # the minute's loop for a genuinely stuck switch. Whatever still does not read OFF is first sent
        # OFF again (a plug may have missed the first); an ON is not sent again.
        if want == "off":
            for ent in entities:
                if _C._read(ent, deadline)[0] != "off":
                    _C._switch_off(ent, deadline)
        return settled(_C.CONFIRM_RETRY_S, _C.CONFIRM_POLL_S)

    def _execute_shot(self, room, zone, duration_s, size_pct, *, flow_lps=None, plan_exempt=False, steering=True,
                      actor="engine", program_id=None, reason_text=None, requested_at=None):
        # What _act_zone kept of the decision for shot.started (its snapshot and the shot's kind), taken now so
        # it never outlives this call.
        intent = room.__dict__.get("_shot_intent", {}).pop(zone, None) or {}
        learn = intent.get("kind") != "timer"  # a timer's water is never the Auto setpoints learner's input
        turn = room.__dict__.get("_turn", {}).pop(zone, None)  # its turn at the pump (_take_turn), likewise

        # Before anything opens: clear any pass state snapshot so pre-open guards and mid-shot
        # kill-switch / hold / flow / actuator readbacks always read live Home Assistant state.
        ha_pass_cache.clear_active()
        # Before anything opens: guards.PREOPEN, in order. Passing its last check marks the shot in flight (_busy).
        ctx = {"duration_s": duration_s, "size_pct": size_pct, "flow_lps": flow_lps, "plan_exempt": plan_exempt,
               "steering": steering}
        hit = guards.first(self, guards.PREOPEN, room, zone, ctx)
        if hit:
            g, why, code = hit
            if not g.quiet:  # a hardware fault returns without a word, as it always has
                _C.log(f"[{room.slug}] Z{zone} shot held: {why}")
                self._journal_held(room, zone, why, guard=g.guard, code=code, now=_C.datetime.now(),
                                   would=reason_text, actor=actor, program_id=program_id)
            return
        if turn:  # it runs: its wait and its pump load are given now
            self._turn_runs(room, zone, turn)
        nominal_l = ctx["litres"]  # frozen before anything opens (guards._pre_tank_short)
        shutdown_checked = False
        valve_started = valve_opened = None
        counted = False
        stopping = False
        errored = False
        # The journal's record of this shot: its shot.started intent id (None until it is written), the switches
        # sent ON and read back ON (#208), and how it ended (shot.completed, or shot.aborted's outcome and code).
        journaled = {"intent_id": None, "sent": [], "on": [], "refused": False, "end": None, "elapsed": None}
        meter = meter_before = None  # the zone's flow meter and its total before the pump opens (G4)

        def count_water_so_far():
            # The shot ended without its close counting it (stopped or errored): count the water given
            # since the valve opened, or the next pass waters the zone as if it had had none.
            nonlocal counted
            if valve_started is not None and not counted:
                counted = True
                run = (_C.time.monotonic() - valve_started) / duration_s if duration_s > 0 else 1.0
                self._advance_shot_counters(room, zone, size_pct * run, delivered_l=nominal_l * run,
                                            steering=steering, learn=learn)

        pending = [None]  # the switch sent ON and not yet read back ON

        def switch_on(ent, what, lead_s=0.0, until=None):
            """Switch `ent` on and read it back ON, then let what is left of `lead_s` from its ack run out
            -> (None, _, _) or (why not in the words of its alert, whether it may have been on all the same,
            what it does to the zone's run of failed shots: "count", "reset" (it read ON just too late) or
            "keep" (the shot's own time cut the read-back short: not a definite failure)). A relay that takes the command and stays off must not be counted as a shot. The read-back runs
            inside the lead time, so a switch that reports promptly costs a normal shot nothing; one that
            reports late stretches the pump's prime or the main line's lead by the difference. A read-back
            cut short by `until` (the monotonic clock) may have been on: nothing proved it off in time."""
            pending[0] = self._shot_pending = ent  # sent ON, not yet read back ON (_close_cut_short, _safe_off_room)
            journaled["sent"].append(ent)
            if not _C.hw_call(ent, True):
                journaled["refused"] = True
                if _C._GATE.state == "all":  # the token refused: not a switch that failed (no CS-302 to CS-304)
                    raise _C._ShotStopped(("refused", None))
                return f"Home Assistant returned an error when the controller tried to {what}.", False, "count"
            acked, reads = _C.time.monotonic(), []
            # The operator's switches are read through the read-back and the lead time too (_ShotStopped),
            # each check bounded by the end of its stage.
            def stop(end):
                return self._operator_stop(room, zone, 2.0, end, holds=True)

            # inside a prime or lead under 1 s, the first read comes at its end: a prompt report costs nothing
            first = min(lead_s, _C.CONFIRM_FIRST_READ_S) if lead_s > 0 else _C.CONFIRM_FIRST_READ_S
            if not self._confirm_switches((ent,), "on", reads=reads, stop=stop, until=until, first=first):
                # once more as it is switched off: an ON just after the window
                reads.append(_C.hw_get(ent, timeout=2.0)[0])
                if _C._GATE.state == "all":  # refused late in the read-back: not a switch that failed either
                    raise _C._ShotStopped(("refused", None))
                cut = until is not None and _C.time.monotonic() >= until
                waited = min(_C.SWITCH_ON_S, until - acked) if until is not None else _C.SWITCH_ON_S
                # "opening" (a valve. entity on its way) or anything but a definite OFF may be open
                tally = "reset" if reads[-1] == "on" else "keep" if cut else "count"
                maybe_on = cut or any(state != "off" for state in reads)
                journaled["off"] = not maybe_on  # read back a definite OFF (the journal's readback "off")
                return (f"Home Assistant took the command to {what}, but it did not read on within "
                        f"{waited:.0f} s."), maybe_on, tally
            pending[0] = self._shot_pending = None
            journaled["on"].append(ent)
            # Record HA's own last_changed timestamp for this opened switch so crash/SIGTERM
            # recovery matches it cleanly even under >5s NTP clock skew or >60s primed sequences.
            try:
                cur_read = _C.hw_get(ent, timeout=2.0)
                cur_changed = _C._aware(getattr(cur_read, "last_changed", None))
                if cur_changed is not None and isinstance(room.shot_inflight, dict):
                    room.shot_inflight.setdefault("opened_at", {})[ent] = cur_changed.isoformat()
            except Exception:
                pass
            while (left := lead_s - (_C.time.monotonic() - acked)) > 0:
                self._check_signal()
                by = stop(acked + lead_s)
                if by:
                    raise _C._ShotStopped(by)
                self._wait_interruptible(min(2.0, left))
            return None, False, None

        def cancelled(why, named, delivered_s=None, tally="count"):
            """The shot cancelled because a switch did not read on (`delivered_s`: the valve may have been
            open that long, and is counted). A definite failure (`tally` "count") is one more such shot in a
            row for this zone (_switch_on_retry_at); a switch that read ON just too late ("reset") ends the
            run; one whose read-back the shot's own time cut short ("keep") leaves it as it is
            -> its alert's message and quiet."""
            st = room.state[zone]
            failures = (st.get("on_failures") or {}).get("count", 0)
            if tally == "count":
                failures += 1
                st["on_failures"] = {"count": failures, "last": _C.datetime.now().isoformat()}
            elif tally == "reset":
                st["on_failures"], failures = None, 0
            water = (
                "No water went to the zone, and the controller did not count the shot."
                if delivered_s is None
                else "The controller cannot tell whether water went to the zone, so it counts the "
                f"{delivered_s:.0f} s from opening the valve to closing it as delivered."
            )
            backoff = (
                f" The last {failures} shots of this zone in a row could not start, so the controller "
                f"now tries this zone at most once every {_C.SWITCH_ON_BACKOFF_MIN} min, rescue shots too, until "
                "its switches read on again."
                if tally == "count" and failures >= _C.SWITCH_ON_BACKOFF_AFTER
                else ""
            )
            # the zone backing off is news: never held back
            quiet = not (tally == "count" and failures == _C.SWITCH_ON_BACKOFF_AFTER)
            return f"{why} {water} {_C._CANCELLED_SHOT_CLEANUP}{backoff}\n\n{named}", quiet

        def stopped_early(aborted, elapsed):
            """A shot the operator's switches (or a refused token) ended early: CS-305, or a log line.
            `elapsed` None: it stopped before its valve was sent ON."""
            when = (f"after {elapsed:.0f} s of {duration_s:.0f} s" if elapsed is not None
                    else f"before its valve opened (a {duration_s:.0f} s shot)")
            if aborted[0] == "refused":
                journaled["stop_reason"] = f"Stopped {when} — Home Assistant refused controller token"
                _C.log(f"[{room.slug}] Z{zone} shot ended {when}: Home Assistant refused this controller's token")
                return
            by = aborted[1]
            why = {
                room_gate(room): "the kill switch was set to off",
                f"switch.crop_steering_{room.prefix}room_active": "Room Active was set to off",
                f"switch.crop_steering_{room.prefix}zone_{zone}_enabled": "this zone was set to off",
            }.get(by, "manual override was set to on")
            journaled["stop_reason"] = f"Stopped {when} — {why}"
            self._alert(
                f"killshot_{room.slug}_z{zone}",
                "CS-305",
                "shot stopped early",
                f"The shot stopped {when}, because "
                f"{why} ({by}). The controller set the valve and the hardware upstream of it to off. "
                "It counts the water of the shot up to the stop.",

                room=room,
                zone=zone,
            )

        commanded = False  # a switch has been sent ON: from here an error must close what may be open
        try:  # from the moment _busy is set: an error before any valve opens must not leave it set
            hw = room.hw
            valve = hw["valves"].get(zone)
            pump, mainline = hw.get("pump"), hw.get("mainline")
            # Read before anything opens, so nothing waits on Home Assistant between the steps.
            # An integration older than these settings has neither: the 2 s and 1 s always waited apply.
            prime = lead = 0.0
            if pump:
                prime = _C._lead_time(
                    self._zone_num(room, zone, "pump_prime_time", FALLBACK["pump_prime_time"], optional=True),
                    FALLBACK["pump_prime_time"], _C.PUMP_PRIME_MAX_S)
            if mainline:
                lead = _C._lead_time(
                    self._zone_num(room, zone, "main_line_lead_time", FALLBACK["main_line_lead_time"], optional=True),
                    FALLBACK["main_line_lead_time"], _C.MAIN_LINE_LEAD_MAX_S)
            meter = self._flow_meter(room, zone)  # None with no supply or no meter: no read, as before
            if meter:
                if self.__dict__.get("_flow_late", {}).pop(meter, None):  # a dict, no Home Assistant call (R5)
                    _C.log(f"[{room.slug}] flow meter {meter}: the last shot through it is not reconciled, the meter "
                        "did not report before this one")
                # this pass's reading, or the last shot's after it (_meter_fresh): never a read that waits (R5);
                # with neither, no baseline and no flow check for this shot
                meter_before = self.__dict__.get("_meter_fresh", {}).get(meter)
            # WRITE-AHEAD: what this shot is about to open, and when, saved BEFORE anything opens. If the
            # controller dies, is killed or loses Home Assistant mid-shot, the next loop closes exactly what
            # this shot opened, from this record, and nothing else (see _reconcile_room_inflight).
            room.shot_inflight = {
                "zone": zone, "valve": valve, "mainline": mainline or None, "pump": pump or None,
                "started": _C.datetime.now(timezone.utc).isoformat(),
            }
            saved = self._save_state()
            unsaved = getattr(self, "_unsaved_rooms", {}).get(room.slug)
            if not saved or unsaved:  # no record on disk, nothing opens (raised below: CS-212)
                raise RuntimeError(f"Z{zone} shot refused, its in-flight record was not saved: "
                                   f"{unsaved or 'the state file could not be written'}")
            # Said to Home Assistant once the valve is open (_wait_shot): nothing new waits on it before that (R5).
            room._inflight_due = {"at": _C.time.monotonic(), "tries": 0}
            self._journal_shot_started(room, zone, journaled, intent, duration_s, size_pct, nominal_l,
                                       actor, program_id, reason_text, requested_at)
            commanded = True
            # OPEN sequence — FAIL CLOSED: if any service call errors, cut what's on, alert, and DO NOT count the shot
            # (otherwise daily_vol / last_shot lie after an auth/entity/service failure and a zone silently starves).
            # Pump and mainline are optional (a one-switch tent has neither): each is sequenced when
            # mapped and skipped, with its lead time, when not. The valve is always required.
            why, _maybe, tally = switch_on(pump, "start the pump", prime) if pump else (None, False, None)
            if why:
                _C.hw_call(pump, False)  # it may be on all the same: off before the alert
                message, quiet = cancelled(why, f"Pump: {pump}", tally=tally)
                journaled["end"] = ("failed", "CS-302")
                journaled["stop_reason"] = f"Cancelled — pump did not start ({why})"
                self._alert(f"hw_{room.slug}_z{zone}", "CS-302", "shot cancelled, the pump did not start",
                            message, room=room, zone=zone, quiet=quiet, entity_id=pump)
                return
            why, _maybe, tally = (switch_on(mainline, "open the main-line valve", lead) if mainline
                                  else (None, False, None))
            if why:
                _C.hw_call(mainline, False)  # it may open all the same
                if pump:
                    _C.hw_call(pump, False)
                message, quiet = cancelled(why, f"Main-line valve: {mainline}", tally=tally)
                journaled["end"] = ("failed", "CS-303")
                journaled["stop_reason"] = f"Cancelled — main-line valve did not open ({why})"
                self._alert(f"hw_{room.slug}_z{zone}", "CS-303", "shot cancelled, the main-line valve did not open",
                            message, room=room, zone=zone, quiet=quiet, entity_id=mainline)
                return
            # The valve's read-back runs inside the shot's own time, counted from its turn_on. A valve that
            # reports late enough can hold a very short shot open past its nominal length: that time is
            # counted too, so such a shot is over-counted, never under-counted (the safe direction).
            # And it ends with the shot: a valve not read ON once the shot's time (or, for a shot shorter
            # than it, the first read-back stage) is up may be open, and is closed and counted, so a late
            # report cannot run a short shot to several times its length.
            valve_started = _C.time.monotonic()
            valve_opened = _C.datetime.now(timezone.utc)  # on Home Assistant's clock too: see _close_cut_short
            why, maybe_open, tally = switch_on(valve, "open the valve of this zone",
                                        until=valve_started + max(duration_s, _C.CONFIRM_TIMEOUT_S))
            if why:
                _C.hw_call(valve, False)  # it may open all the same
                for upstream in (mainline, pump):
                    if upstream:
                        _C.hw_call(upstream, False)
                delivered_s = None
                if maybe_open:
                    # Unreadable, or ON too late: water may have flowed. Count it to the off, as a stop does.
                    delivered_s = _C.time.monotonic() - valve_started
                    count_water_so_far()
                message, quiet = cancelled(why, f"Valve: {valve}", delivered_s, tally)
                journaled["end"] = ("failed", "CS-304")
                journaled["stop_reason"] = f"Cancelled — zone valve did not open ({why})"
                self._alert(f"hw_{room.slug}_z{zone}", "CS-304", "shot cancelled, the zone valve did not open",
                            message, room=room, zone=zone, quiet=quiet, entity_id=valve)
                return
            room.state[zone]["on_failures"] = None  # pump, main line and valve all read on
            if isinstance(room.shot_inflight, dict):
                room.shot_inflight["opened_done"] = _C.datetime.now(timezone.utc).isoformat()
                self._save_state()
            elapsed, aborted = self._wait_shot(
                room, zone, duration_s, started=valve_started
            )
            if aborted and aborted[0] == "external":
                # Something else closed the feed path (dosing, a tank fill, a guard automation, a person).
                # Only what is still this shot's is closed, so the error cleanup below, which switches off
                # all three (a pump a hold now owns too), must never run for it: anything left recorded is
                # settled by the reconciler at the next loop.
                shutdown_checked = True
                elapsed = self._close_cut_short(room, zone, aborted[1], elapsed, duration_s, valve_opened)
                # Counted as a kill-switch abort is: the shot counts, with only the water it delivered.
                run = elapsed / duration_s if duration_s > 0 else 1.0
                counted = True
                self._advance_shot_counters(room, zone, size_pct * run, delivered_l=nominal_l * run,
                                            steering=steering, learn=learn)
                journaled["end"], journaled["elapsed"] = ("aborted", "CS-307"), elapsed
                journaled["stop_reason"] = self._cut_short_reason(room, zone, aborted[1], elapsed, duration_s)
                return
            # CLOSE sequence. A failed close (e.g. HA went unreachable mid-shot) leaves the valve
            # OPEN and the SOFTWARE CANNOT fix it — only the hardware fail-safe (NC valve /
            # pump-relay-default-off / independent watchdog) can. So check EVERY turn_off + the
            # read-back and ALERT loudly on any non-close (the old code ignored turn_off failures
            # and a dead-HA read-back masked a stuck-open valve as "closed" — silent danger).
            closing_at = _C.datetime.now(timezone.utc)  # a meter reading is this shot's whole water from here (M1)
            refused = [] if _C.hw_call(valve, False) else [valve]
            # Delivery is estimated, not flow-metered. Include the acknowledgement
            # interval conservatively because the exact physical close time is unknown.
            elapsed = max(elapsed, _C.time.monotonic() - valve_started)
            upstream = [e for e in (mainline, pump) if e]  # closed valve first, then back up the line
            if upstream:
                _C.time.sleep(1)
            for ent in upstream:
                if not _C.hw_call(ent, False):
                    refused.append(ent)
            # Only a definitive OFF is safe, including pump/mainline read-back.
            closed = self._confirm_switches((valve, *upstream), "off")
            if (refused or not closed) and _C._GATE.state == "all":
                # Refused, not stuck: what is not confirmed stays recorded for the reconciler, which
                # reads it back once Home Assistant accepts this controller again.
                _C.log(f"[{room.slug}] Z{zone} shot closed with Home Assistant refusing: its offs were sent, "
                    "not read back; left recorded")
                journaled["close"] = None  # not closed as far as anyone can tell: no code (not CS-301)
            elif refused or not closed:
                # Which one, and how, as it is now: before the second try below changes it.
                failures = self._close_failures((valve, *upstream), refused)
                for ent in reversed(upstream):
                    _C.hw_call(ent, False)
                self._latch_hardware_fault(room, f"zone {zone} shot end", failures)
                journaled["close"] = "CS-301"
            else:
                room.shot_inflight = None  # closed and read back OFF: this shot left nothing open
            shutdown_checked = True
            # Count the shot — water WAS delivered, so daily_vol/last_shot must reflect it (else the
            # daily cap under-counts and the zone can over-water). A kill-switch/override abort mid-shot
            # only delivered part of the shot, so scale the volume by the fraction actually run.
            delivered_pct = size_pct * (elapsed / duration_s if duration_s > 0 else 1.0)
            counted = True
            self._advance_shot_counters(
                room, zone, delivered_pct,
                delivered_l=nominal_l * (elapsed / duration_s if duration_s > 0 else 1.0),
                steering=steering, learn=learn,
            )
            journaled["elapsed"] = elapsed
            journaled["end"] = ("aborted", None if aborted[0] == "refused" else "CS-305") if aborted else "completed"
            if meter_before is not None and not aborted and "close" not in journaled:
                # closed and read back OFF: what the meter saw of this shot (_journal_shot_end reconciles it)
                after, reported = self._meter_reading(meter, _C.METER_READ_TIMEOUT_S)
                if after is not None and after >= meter_before:
                    if reported is None or reported >= closing_at:
                        journaled["metered_l"] = after - meter_before
                        journaled.setdefault("meters_after", {})[meter] = after  # next baseline (_meters_fresh_after)
                    else:  # not reported since the close: judged once it has (_flow_late_check), never on part of it
                        journaled["meter_late"] = (meter, meter_before, closing_at)
                    # CS-319 moves past this shot's water, not past what leaked before it: what the meter saw, or
                    # what the shot counted when the meter has yet to report all of it (_meters_rebase)
                    journaled["meter_moved"] = (meter, max(after - meter_before, nominal_l * min(
                        1.0, elapsed / duration_s if duration_s > 0 else 1.0)))
            if meter and not aborted and "close" not in journaled:
                # the room's other meters after the close (a pump's, through which this water ran too): the next
                # shot's baselines, when read in full since the close or unmoved since this pass's reading
                fresh = self.__dict__.get("_meter_fresh", {})
                for other, _zone in self._room_meters(room):
                    if other != meter:
                        litres, reported = self._meter_reading(other, _C.METER_READ_TIMEOUT_S)
                        if litres is not None and (reported is None or reported >= closing_at
                                                   or litres == fresh.get(other)):
                            journaled.setdefault("meters_after", {})[other] = litres
            if aborted:
                stopped_early(aborted, elapsed)
        except _C._ShotStopped as stopped:
            # The operator (or a refused token, or a hold) stopped the shot while it was opening. Not a switch
            # that failed to switch on, so no backoff. Water counts only from the valve's turn_on, to the stop.
            # A failure in here is logged, and the cleanup below runs as after any shot error.
            journaled["end"] = ("aborted", {"external": "CS-307", "refused": None}.get(stopped.by[0], "CS-305"))
            try:
                elapsed = None if valve_started is None else _C.time.monotonic() - valve_started
                journaled["elapsed"] = elapsed
                if stopped.by[0] == "external":
                    # As _wait_shot's: only what is still this shot's is closed, never a pump a hold now owns.
                    elapsed = self._close_cut_short(room, zone, stopped.by[1], elapsed or 0.0, duration_s,
                                                    valve_opened or _C.datetime.now(timezone.utc), pending[0])
                    journaled["elapsed"] = elapsed
                    journaled["stop_reason"] = self._cut_short_reason(room, zone, stopped.by[1], elapsed, duration_s)
                    shutdown_checked = True
                if valve_started is not None and not counted:
                    counted = True
                    run = elapsed / duration_s if duration_s > 0 else 1.0
                    self._advance_shot_counters(room, zone, size_pct * run, delivered_l=nominal_l * run,
                                                steering=steering, learn=learn)
                if stopped.by[0] != "external":  # _close_cut_short raised its CS-307
                    stopped_early(stopped.by, elapsed)
            except Exception as e:
                _C.log("shot error", room.slug, zone, e)
                errored = True  # its water is still counted, after the cleanup below (count_water_so_far)
        except SystemExit:
            # SIGTERM/SIGINT mid-shot (the app stopped or updated): _safe_exit has already closed what this
            # shot has open, by the reconciler's rules, and the switch it was opening (_safe_off_room), so
            # the cleanup below must not switch the rest off.
            # Count the water this shot delivered before the process goes, or the next start would water
            # the zone as if it had had none.
            stopping = True
            journaled["end"] = ("aborted", None)
            count_water_so_far()
            raise
        except Exception as e:
            _C.log("shot error", room.slug, zone, e)
            journaled["end"] = ("failed", None)
            if not commanded:  # nothing opened: the room's pass stops here and says so (CS-212)
                raise
            errored = True
        finally:
            try:
                # Early command failures and unexpected exceptions need the SAME hold
                # guarantee as normal shutdown; no path may start the next row blindly.
                if not commanded and not stopping:
                    # Nothing was sent ON, so nothing is switched off (a person may be running the pump),
                    # and the record of this shot (it held every shot of the room until reconciled) goes.
                    if getattr(room, "shot_inflight", None):
                        room.shot_inflight = None
                        try:
                            self._save_state()
                        except Exception as e:
                            _C.log("state save failed", e)
                elif not shutdown_checked and not stopping:
                    closing = [
                        e for e in (valve, hw.get("mainline"), hw.get("pump")) if e
                    ]
                    refused = [
                        ent
                        for ent in closing
                        if not _C.hw_call(ent, False)
                    ]
                    # Read back as patiently as after a normal close: a plug that reports OFF 1.6 s
                    # late is not a stuck pump (the 15 Sep false hold, on this very path).
                    closed = self._confirm_switches(closing, "off")
                    if (refused or not closed) and _C._GATE.state == "all":
                        # Refused, not stuck (as after a normal close): left recorded for the reconciler.
                        _C.log(f"[{room.slug}] Z{zone} shot cleanup with Home Assistant refusing: its offs were "
                            "sent, not read back; left recorded")
                    elif refused or not closed:
                        self._latch_hardware_fault(
                            room,
                            f"zone {zone} shot error cleanup",
                            self._close_failures(closing, refused),
                        )
                    else:
                        room.shot_inflight = None
                        self._save_state()
                if errored:  # after the close, as a normal shot is: its time counts too
                    count_water_so_far()
            finally:
                self._busy = False
                self._shot_room = None
                self._shot_pending = None
                if commanded:  # this shot's water is no leak (_watch_meters)
                    self._meters_rebase(room, journaled.get("meter_moved"))
                    self._meters_fresh_after(room, journaled.get("meters_after"))
                if journaled["intent_id"] is not None:  # its end, after its water is counted (#197)
                    self._journal_shot_end(room, zone, journaled, valve_started)
                room._inflight_due = None  # "idle" is said once the pass is over (loop_once), not between shots

    def _journal_shot_started(self, room, zone, journaled, intent, duration_s, size_pct, nominal_l, actor,
                              program_id, reason_text, requested_at):
        """shot.started, flushed to the OS (no fsync, ruling R5) before the pump opens (_execute_shot), with a new
        intent id that its end carries too. A journal problem never stops the shot."""
        try:
            st, snap = room.state[zone], intent.get("snap")
            started = _C.datetime.now().astimezone()
            requested = requested_at or started
            vwc = snap.vwc if snap is not None else None
            rise = snap.p1_expected_rise if snap is not None else None
            journaled["intent_id"] = new_id()
            journaled["vol_before"] = float(st.get("daily_vol") or 0.0)
            journaled["vwc_before"], journaled["ec_before"] = vwc, snap.ec if snap is not None else None
            self._journal(
                room.prefix, "shot.started", zone=zone, actor=actor, program_id=program_id, detail=reason_text,
                correlation={"intent_id": journaled["intent_id"]}, durable=True, now=started,
                data={
                    "phase": st.get("phase"),
                    "kind": intent.get("kind"),
                    "reason": reason_text,
                    "size_pct": size_pct,
                    "duration_s": duration_s,
                    "commanded_l": round(nominal_l, 3),
                    "vwc_before": vwc,
                    "vwc_expected": (round(vwc + rise, 2) if st.get("phase") == "P1" and vwc is not None
                                     and rise is not None else None),
                    "requested_at": requested.isoformat(timespec="milliseconds"),
                    "pump_wait_s": round(max(0.0, (started - requested).total_seconds())),
                },
            )
        except Exception as e:
            _C.log("journal shot.started error", room.slug, zone, e)

    def _journal_shot_end(self, room, zone, journaled, valve_started):
        """shot.completed, or shot.aborted with its outcome and code, with the litres the shot counted (#197) and
        what read back ON (#208): `verified` only when every switch sent ON read back ON, `off` when one read back a
        definite OFF. A shot whose close failed completes `failed`, with CS-301 when it latched a hardware fault."""
        try:
            end = journaled["end"] or ("failed", None)  # an end no path named: not a shot that completed
            elapsed = journaled["elapsed"]
            if elapsed is None and valve_started is not None:
                elapsed = _C.time.monotonic() - valve_started
            sent, on = journaled["sent"], journaled["on"]
            status = ("verified" if sent and on == sent
                      else "refused" if journaled["refused"] or _C._GATE.state is not None
                      else "off" if journaled.get("off") else "unread")
            litres = float(room.state[zone].get("daily_vol") or 0.0) - journaled["vol_before"]
            completed = end == "completed"
            outcome, code = ("ok", None) if completed else end
            if completed and "close" in journaled:
                outcome, code = "failed", journaled["close"]
            commanded_l = round(max(0.0, litres), 3)
            metered = journaled.get("metered_l")
            metered_l = round(metered, 3) if completed and metered is not None else None
            end_data = {
                "elapsed_s": round(elapsed, 1) if elapsed is not None else 0.0,
                "commanded_l": commanded_l,
                "metered_l": metered_l,
                "vwc_before": journaled["vwc_before"],
                "ec_before": journaled["ec_before"],
            }
            if not completed and journaled.get("stop_reason"):
                end_data["stop_reason"] = journaled["stop_reason"]
            self._journal(
                room.prefix, "shot.completed" if completed else "shot.aborted", zone=zone,
                outcome=outcome, code=code,
                correlation={"intent_id": journaled["intent_id"]},
                data=end_data,
                readback={"status": status, "entities": list(on),
                          "at": _C.datetime.now().astimezone().isoformat(timespec="milliseconds")},
            )
            if metered_l is not None:
                self._flow_reconciled(room, zone, journaled["intent_id"], commanded_l, metered_l)
            elif completed and journaled.get("meter_late"):
                meter, before, closed = journaled["meter_late"]
                self.__dict__.setdefault("_flow_late", {})[meter] = {
                    "room": room.prefix, "zone": zone, "intent_id": journaled["intent_id"],
                    "commanded_l": commanded_l, "before": before, "closed": closed}
        except Exception as e:
            _C.log("journal shot end error", room.slug, zone, e)

    def _flow_reconciled(self, room, zone, intent_id, commanded_l, metered_l):
        """G4: a completed shot's metered litres against the litres it counted -> flow.reconciled (an outbox append),
        and its sensor and CS-318 kept for the end of the room's pass (_flow_done): nothing here touches Home
        Assistant, and nothing here changes the water."""
        verdict = reconcile_flow(commanded_l, metered_l)
        if verdict["verdict"] == "unmetered":  # nothing counted: no ratio to give
            return
        data = {"ratio": verdict["ratio"], "commanded_l": commanded_l, "metered_l": metered_l,
                "verdict": verdict["verdict"]}
        self._journal(room.prefix, "flow.reconciled", zone=zone, actor="system",
                      correlation={"intent_id": intent_id}, data=data)
        # one row a zone, its latest shot's: a pass that errors before _flow_done never piles them up
        room.__dict__.setdefault("_flow_pending", {})[zone] = {"zone": zone, "intent_id": intent_id, **data}

    def _flow_done(self, room):
        """The end of the room's pass: each reconciled shot's sensor.crop_steering_<px>zone_N_flow_ratio, and CS-318
        raised for a zone that got under flow.LOW of its water, taken down by a shot that got enough. Only tells.
        A shot whose meter had not reported since its close is reconciled here once it has (M1)."""
        self._flow_late_check(room)
        for row in room.__dict__.pop("_flow_pending", {}).values():
            try:
                zone, key = row["zone"], f"flow_low_{room.slug}_z{row['zone']}"
                _C.ha_set(f"sensor.crop_steering_{room.prefix}zone_{zone}_flow_ratio", row["ratio"],
                       {"commanded_l": row["commanded_l"], "metered_l": row["metered_l"],
                        "intent_id": row["intent_id"]})
                if row["verdict"] != "low":
                    self._dismiss(key)
                    continue
                meter = self._flow_meter(room, zone)
                self._alert(
                    key,
                    "CS-318",
                    "less water than expected",
                    f"The flow meter saw {row['metered_l']:.2f} L of the {row['commanded_l']:.2f} L that the "
                    f"controller counted for the last shot of this zone ({row['ratio'] * 100:.0f}%). The controller "
                    "counts the water from the dripper settings, so the zone can get less than it counts and dry "
                    "out. Check the line, the drippers and the filter of this zone, and the meter."
                    + (f"\n\nMeter: {meter}" if meter else ""),
                    room=room,
                    zone=zone,
                    entity_id=meter,
                )
            except Exception as e:
                _C.log("flow reconcile error", room.slug, row.get("zone"), e)

    def _flow_late_check(self, room):
        """The room's shots whose meter had not reported since their close: each is reconciled once its meter reports
        after that close, or given up, unjudged, FLOW_LATE_S after it."""
        late = self.__dict__.get("_flow_late") or {}
        for meter, row in [(m, r) for m, r in late.items() if r["room"] == room.prefix]:
            try:
                after, reported = self._meter_reading(meter, _C.METER_READ_TIMEOUT_S)
                if after is not None and reported is not None and reported >= row["closed"]:
                    del late[meter]
                    if after >= row["before"]:
                        self._flow_reconciled(room, row["zone"], row["intent_id"], row["commanded_l"],
                                              round(after - row["before"], 3))
                elif (_C.datetime.now(timezone.utc) - row["closed"]).total_seconds() > _C.FLOW_LATE_S:
                    del late[meter]
                    _C.log(f"[{room.slug}] Z{row['zone']} flow meter {meter} did not report in {_C.FLOW_LATE_S // 60} min "
                        "after the shot closed: the shot is not reconciled (meter did not report)")
            except Exception as e:
                _C.log("flow reconcile error", room.slug, row.get("zone"), e)

    def _flow_meter(self, room, zone):
        """The flow meter of a zone in this pass's supply (sensor.crop_steering_supply_config): its own in zone_meters
        ("room:<prefix>" -> zone number as a string), else its pump's flow_meter; None when there is none."""
        try:
            supply = getattr(self, "_supply", None) or {}
            meter = ((supply.get("zone_meters") or {}).get("room:" + room.prefix) or {}).get(str(zone))
            return meter if isinstance(meter, str) and meter else self._pump_meter(room)
        except Exception as e:
            _C.log("flow meter error", room.slug, zone, e)
            return None

    def _pump_meter(self, room):
        """The flow_meter of the room's pump in this pass's supply, or None."""
        pump_id = room.hw.get("pump")
        pump = next((p for p in (getattr(self, "_supply", None) or {}).get("irrigation_pumps") or []
                     if isinstance(p, dict) and pump_id and p.get("entity_id") == pump_id), {})
        meter = pump.get("flow_meter")
        return meter if isinstance(meter, str) and meter else None

    def _room_meters(self, room):
        """Every flow meter this room's zones are read on -> [(entity, its zone, or None for the pump's)]."""
        pump, out = self._pump_meter(room), {}
        for zone in room.zones:
            meter = self._flow_meter(room, zone)
            if meter:
                out.setdefault(meter, None if meter == pump else zone)
        return list(out.items())

    def _meter_litres(self, entity, timeout=8):
        """A flow meter's total in litres (flow.to_litres), or None: unreadable, or a unit it does not know, which is
        logged once for the meter (no guess at what a pulse is worth)."""
        return self._meter_reading(entity, timeout)[0]

    def _meter_reading(self, entity, timeout=8):
        """(_meter_litres, when the meter last reported: the later of its last_updated and last_reported, aware, or
        None when Home Assistant gives neither)."""
        try:
            read = _C.ha_get(entity, timeout=timeout)
            state, attrs, updated = read
            value = float(state)
        except (TypeError, ValueError):
            return None, None
        except Exception as e:
            _C.log("flow meter read error", entity, e)
            return None, None
        if not math.isfinite(value):
            return None, None
        stamps = [t for t in (_C._aware(updated), _C._aware(getattr(read, "last_reported", None))) if t is not None]
        reported = max(stamps) if stamps else None
        unit = (attrs or {}).get("unit_of_measurement")
        litres = to_litres(value, unit)
        if litres is None:
            warned = self.__dict__.setdefault("_meter_unit_warned", set())
            if entity not in warned:
                warned.add(entity)
                _C.log(f"flow meter {entity} reports in {unit!r}, not L, m³ or gal: it is not read")
        return litres, reported

    def _meters_rebase(self, room, moved=None):
        """A shot of this room ran. The meter it read before and after (`moved`: (entity, litres)) keeps its baseline,
        moved up by that shot's water, so a leak that runs while the room shoots is still seen. Every other meter of
        the room, which the shot did not read, loses its baseline and the next pass takes it again (_watch_meters)."""
        watch = self.__dict__.get("_meter_watch")
        try:
            read, litres = moved or (None, 0.0)
            for entity, _zone in self._room_meters(room) if watch else ():
                if entity == read and entity in watch:
                    watch[entity]["base"] += litres
                else:
                    watch.pop(entity, None)
        except Exception as e:
            _C.log("flow meter error", room.slug, e)

    def _meters_fresh_after(self, room, after=None):
        """A shot of this room ran: every meter of the room loses this pass's reading (its water may have moved
        it), but those the shot read in full after its close (`after`: {entity: litres}), which are the next
        shot's baselines. No Home Assistant call."""
        fresh = self.__dict__.get("_meter_fresh")
        try:
            for entity, _zone in self._room_meters(room) if fresh else ():
                fresh.pop(entity, None)
            if fresh is not None:
                fresh.update(after or {})
        except Exception as e:
            _C.log("flow meter error", room.slug, e)

    def _watch_meters(self):
        """Once a pass, before any room waters: each flow meter of the supply is read. Its baseline moves past each
        shot's own water (_meters_rebase), or is the first reading after a shot that did not read it, so the meter's
        late report of a shot is not counted. A rise of more than METER_IDLE_L above it, with no shot in flight in any
        room that reads it, is CS-319, and the baseline moves up to it; the card goes once the meter stops. A meter
        that falls (a reset) starts again. A meter, or a zone's meter, no longer in the supply takes its CS-319, or
        the zone's CS-318, down. Only tells."""
        watch = self.__dict__.setdefault("_meter_watch", {})
        fresh = self._meter_fresh = {}  # meter -> litres read this pass: each shot's baseline (_execute_shot)
        listed = {}  # meter -> [(room, zone)] of every room that reads it; none with no supply
        for room in self.rooms:
            for entity, zone in self._room_meters(room):
                listed.setdefault(entity, []).append((room, zone))
            for zone in room.zones:
                if not self._flow_meter(room, zone):
                    self._dismiss(f"flow_low_{room.slug}_z{zone}")
        for entity in [e for e in watch if e not in listed]:
            del watch[entity]
        for key in [k for k in self._alerted if k.startswith("flow_idle_") and k[len("flow_idle_"):] not in listed]:
            self._dismiss(key)
        for entity, readers in listed.items():
            room, zone = readers[0]
            key = f"flow_idle_{entity}"
            if any(getattr(r, "shot_inflight", None) for r, _z in readers):  # a shot still recorded: its water may
                watch.pop(entity, None)  # be flowing through this meter, whichever room it is in
                continue
            litres = self._meter_litres(entity, _C.METER_READ_TIMEOUT_S)
            if litres is None:
                continue
            fresh[entity] = litres
            st = watch.get(entity)
            if st is None or litres < st["last"]:
                watch[entity] = {"base": litres, "last": litres}
                continue
            rise = litres - st["base"]
            if rise > _C.METER_IDLE_L:
                st["base"] = litres
                self._alert(
                    key,
                    "CS-319",
                    "water flows with no zone on",
                    f"The flow meter counted {rise:.2f} L while the controller ran no shot. A valve can be stuck open or leak, a line can be broken, or "
                    "someone waters by hand. Check the valves and the lines of this meter now. The controller "
                    f"does not switch anything off.\n\nMeter: {entity}",
                    room=room,
                    zone=zone,
                    entity_id=entity,
                )
            elif litres <= st["last"]:
                self._dismiss(key)
            st["last"] = litres

    def _safe_off(self, deadline=None):
        """Stopping (SIGTERM: the app stopped, updated or restarted): close only what this controller has
        in flight, by the reconciler's rules (_inflight_plan), and nothing else.

        With no shot in flight nothing is switched off: the tank is circulated for well over 20 minutes to
        heat it and zones are hand-watered with the valves and main line open, and stopping the app must
        end neither. The shot running NOW is closed whatever its kill switch reads (it is this process's
        own); an older interrupted shot is left to the operator while its kill switch is not ON, as in the
        loop. Anything that cannot be closed and read back OFF stays recorded for the next start. One
        thing goes past the reconciler's rules: a switch the shot running now has sent ON, and that does
        not read ON yet (it reads OFF, or cannot be read), is switched off all the same, and the shot stays
        recorded. Never one that reads ON, and never a pump while a hold is on or cannot be read
        (_safe_off_room).

        With a `deadline` (the monotonic clock) every room with a shot recorded gets an equal share of the
        time left, the room whose shot is running now first, so a slow room never takes the next one's
        time. What no longer fits is not read or sent, and stays recorded (see _Stop)."""
        shot_room = getattr(self, "_shot_room", None)
        rooms = [room for room in self.rooms if getattr(room, "shot_inflight", None)]
        rooms.sort(key=lambda room: room is not shot_room)
        slowest = [0.0]  # how slow Home Assistant is answering, carried from room to room
        for i, room in enumerate(rooms):
            stop = None
            if deadline is not None:
                now = _C.time.monotonic()
                stop = _C._Stop(now + max(0.0, deadline - now) / (len(rooms) - i), slowest)
            self._safe_off_room(room, room is shot_room, stop)

    def _safe_off_room(self, room, running, stop):
        rec = room.shot_inflight
        order = [e for e in (rec.get("valve"), rec.get("mainline"), rec.get("pump")) if e]
        # Each read keeps time for its own switch's off and those of the switches read before it.
        reads = {e: _C._read(e, stop and stop.keeping(i)) for i, e in enumerate(order, 1)}
        # The shot running now may have sent a switch ON that does not read ON yet (a plug can report seconds
        # late). What it reads is then only its old state, the ON still to land, so it is switched off whatever
        # it reads, as a shot cut short while it opens is (_close_cut_short): otherwise it would go ON after
        # this process has gone, with no record left to close it at the next start. One that reads ON has no ON
        # still to land: whose it is is told as for any other switch (_inflight_plan).
        pending = getattr(self, "_shot_pending", None) if running else None
        blind = pending in order and reads[pending][0] != "on"
        if not blind and all(read[0] == "off" for read in reads.values()):
            room.shot_inflight = None
            return
        if not running and _C._read(room_gate(room), stop and stop.keeping(1))[0] != "on":
            return
        close, left, unsure, why = self._inflight_plan(room, rec, reads, stop)
        if running and unsure[:1] == [rec.get("valve")]:
            # The valve of the shot running now is this process's own: when whose it is could not be told
            # (no time left, or no read), it is switched off all the same. What is upstream stays recorded.
            close, unsure = unsure[:1], unsure[1:]
        if blind and pending not in close:
            # Never a pump a hold owns now (dosing, a fill, a flush, circulation), as in _close_cut_short; and
            # when the hold could not be read in time, whose pump it is cannot be told: it is left recorded.
            hold = self._hold_on(room, stop and stop.keeping(len(close) + 1)) if pending == rec.get("pump") else False
            if hold is False:
                close = [e for e in order if e in close or e == pending]  # the valve first, then up the line
                left = [e for e in left if e != pending]
            elif hold:
                left = [e for e in order if e in left or e == pending]
                why = why or "a hold (dosing / fill / flush / circulation) is on"
        if close and not self._switch_off_confirmed(close, stop):
            _C.log(f"[{room.slug}] stopping: {', '.join(close)} not confirmed OFF - left recorded for the next start")
            return
        if close:
            _C.log(f"[{room.slug}] stopping: switched off {', '.join(close)} (the shot in flight)")
        if left:
            _C.log(f"[{room.slug}] stopping: left {', '.join(left)} alone ({why})")
        if blind:
            # Its OFF read back OFF, but so did the switch before the OFF was sent: that proves nothing while
            # its ON may still land. The record stays, and the next start closes it if it did.
            _C.log(f"[{room.slug}] stopping: {pending} was still opening - left recorded for the next start")
        elif not unsure:
            room.shot_inflight = None

    def _on_signal(self, signum=None, _frame=None):
        """OS signal handler (SIGTERM/SIGINT): async-signal-safe ONLY. Never runs HTTP, file I/O, or
        acquires locks here (including threading.Event's internal condition lock, which could
        self-deadlock if SIGTERM interrupts a wait on the main thread). Only sets the stop flag so
        interruptible waits and the main loop dispatch _safe_exit() cleanly."""
        self._signal_stop = signum or signal.SIGTERM

    def _check_signal(self):
        if getattr(self, "_signal_stop", None) is not None and not getattr(self, "_exiting_now", False):
            self._safe_exit()

    def _wait_interruptible(self, seconds):
        if seconds <= 0:
            self._check_signal()
            return
        if _C.time.sleep is _C._REAL_SLEEP:
            deadline = _C.time.monotonic() + seconds
            while getattr(self, "_signal_stop", None) is None:
                remaining = deadline - _C.time.monotonic()
                if remaining <= 0:
                    break
                _C.time.sleep(min(0.25, remaining))
            self._check_signal()
        else:
            _C.time.sleep(seconds)
            self._check_signal()

    def _safe_exit(self, *_):
        if getattr(self, "_exiting_now", False):
            return
        self._exiting_now = True
        budget = _C.runtime_env.stop_budget(os.environ)
        deadline = _C.time.monotonic() + budget
        _C.log(f"SIGTERM — closing what is in flight within {budget:g} s, saving state, exiting")
        # The signal lands on the main loop: in the middle of a dosing switch-on, the way out waits for
        # that call to land (dosing_runner.defer_exit), so dosing's offs come after it.
        try:
            if self.dosing is not None and self.dosing.defer_exit(lambda: self._exit_within(budget, deadline)):
                self._exiting_now = False
                return
        except Exception as e:
            _C.log("dosing: could not be asked to hold the way out:", e)
        self._exit_within(budget, deadline)

    def _exit_within(self, budget, deadline):
        try:
            try:
                # Dosing starts nothing from here on. Then the shot in flight: it is water running now.
                # Dosing's own offs go last, in the time the stop keeps for them.
                self._stop_dosing_starts()
                reserve = min(_C.STOP_DOSING_S, budget / 5) if self._dosing_recorded() else 0.0
                self._safe_off(deadline - reserve)
                self._exit_dosing(deadline)
            finally:
                self._save_state()
                self._say_stopped(_C.datetime.now(), deadline)
        finally:
            self._exiting_now = False
            sys.exit(0)

    def _say_stopped(self, now, deadline):
        """Stopping (an update, a restart or by hand): each room's heartbeat says so, so the dashboard
        shows a stopped controller, and since when, rather than one that stopped reporting. It keeps
        what the integration reads to find the engine switch, and leaves out strategy_snapshot_version,
        so no grow plan is armed on a stopped controller. Last, after the safe-off and the state file,
        and only in what is left of the stop's budget (`deadline`, the monotonic clock): requests
        applies the timeout to the connect and the read separately, so each write gets half its share,
        at most 2 s, and none is sent once that is under 0.25 s."""
        try:
            for i, room in enumerate(self.rooms):
                timeout = min(2.0, (deadline - _C.time.monotonic()) / (2 * (len(self.rooms) - i)))
                if timeout < 0.25:
                    return
                beat = getattr(room, "_beat", None)
                _C.ha_set(
                    f"sensor.crop_steering_{room.prefix}ai_heartbeat",
                    "stopped",
                    {
                        "engine": _C.PRODUCT,
                        "controller_version": _C.CONTROLLER_VERSION,
                        "controller_instance": self.instance_id,  # ours: not another controller's write
                        "controller_runtime": "container" if _C._GATE.container else "addon",
                        "stopped_at": now.isoformat(),
                        "last_beat": now.isoformat(),
                        "enable_flag": room_gate(room),
                        "hardware_fault": self._hardware_fault_block(room),
                        "setup_revision": getattr(room, "setup_revision", 0),
                        "setup_active": getattr(room, "setup_active", True),
                        "room_active": beat[1] if beat else True,
                    },
                    timeout=timeout,
                )
                # The shot this run closed is closed: said now, or its "open" would stand until the next
                # start and a device somebody switches in between would look like that shot's.
                timeout = min(1.0, (deadline - _C.time.monotonic()) / (2 * (len(self.rooms) - i)))
                if timeout >= 0.25 and getattr(room, "_inflight_said", None) in ("open", "owed"):
                    self._say_inflight(room, timeout=timeout)
        except Exception as e:
            _C.log("could not say stopped on the heartbeat:", e)

    def _stop_dosing_starts(self):
        try:
            if self.dosing is not None:
                self.dosing.stop_starting()
        except Exception as e:
            _C.log("dosing: could not be stopped from starting on the way out:", e)

    def _dosing_recorded(self):
        try:
            return self.dosing is not None and self.dosing.recorded()
        except Exception:
            return True  # whether it has anything to switch off can't be told: keep it its time

    def _exit_dosing(self, deadline=None):
        """Stopping: no dosing switch-on starts from here, and what a dose or batch has recorded is
        switched off again, each off with a short timeout
        (dosing_runner.exit), all before the stop's `deadline` (the monotonic clock) when given. Its
        record stays in dosing_state.json, so the next start reads it back OFF and raises CS-803."""
        try:
            if self.dosing is not None:
                self.dosing.exit(None if deadline is None else max(0.0, deadline - _C.time.monotonic()))
        except Exception as e:
            _C.log("dosing: could not switch off on the way out:", e)

    def _start_dosing(self):
        """Before the first loop: settle what a dose or batch left running before this start
        (docs/DOSING.md, After a restart). It cannot stop the controller starting: a failure is tried
        again by every dosing step (dosing_runner.step)."""
        if self.dosing is None:
            return
        try:
            self.dosing.recover()
        except Exception as e:
            _C.log("dosing: start-up recovery failed; dosing tries again:", e)

    def _sleep_for(self, seconds):
        """Wait `seconds` for the next pass, waking whenever dosing is due to run its next step
        (dosing_runner.step) or immediately on SIGTERM/SIGINT."""
        end = _C.time.monotonic() + seconds
        while True:
            self._check_signal()
            left = end - _C.time.monotonic()
            if left <= 0:
                return
            due = self.dosing.step() if self.dosing is not None else left
            self._wait_interruptible(max(0.0, min(left, due)))
