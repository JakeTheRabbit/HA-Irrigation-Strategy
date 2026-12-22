"""Alerts, notification routing, safety watches (sump, runoff, tank, idle, dosing, held, dry-dim, deadhead, max-run)."""

from __future__ import annotations

from datetime import timedelta
from datetime import timezone
from room_model import _epoch
from room_model import room_gate
import day_summary
import dry_dim
import math
import runoff_balance
import safety_ops
import tank_level

_C = None


def _bind(controller_module):
    """Bind the parent controller module so monkeypatched helpers/constants resolve dynamically."""
    global _C
    _C = controller_module


class MonitorsAlertsMixin:
    @staticmethod
    def _zone_names(attrs):
        """The names the operator gave the zones ({2: "GT4"}), from the room's descriptor. A zone
        still called "Zone N", or a descriptor without names, has none."""
        names = (attrs or {}).get("zone_names")
        found = {}
        for key, name in (names.items() if isinstance(names, dict) else ()):
            try:
                zone = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(name, str) and name.strip() and name.strip() != f"Zone {zone}":
                found[zone] = name.strip()[:40]
        return found

    @staticmethod
    def _zone_cultivars(attrs):
        """The cultivar label of each zone that has one ({2: "Gelato"}), from the room's descriptor. An older
        integration publishes none."""
        labels = (attrs or {}).get("zone_cultivars")
        found = {}
        for key, label in (labels.items() if isinstance(labels, dict) else ()):
            try:
                zone = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(label, str) and label.strip():
                found[zone] = label.strip()[:40]
        return found

    @staticmethod
    def _substrate(attrs):
        """What the room grows in, from its descriptor: "generic" when an older integration publishes
        none or the value is one this controller does not know."""
        value = (attrs or {}).get("substrate", "generic")
        return value if value in _C.SUBSTRATES else "generic"

    @staticmethod
    def _legacy_feed_ec(attrs):
        """The feed EC (mS/cm) controller 3.17.0 assumed when nothing measured or declared one, which the
        integration's upgrade keeps for a room with no feed EC probe (`legacy_feed_ec_fallback`), or None:
        absent, or not a number in 0.1-10."""
        value = (attrs or {}).get("legacy_feed_ec_fallback")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if 0.1 <= value <= 10 else None

    @staticmethod
    def _room_name(attrs):
        """The name the operator gave the room, from its descriptor. "" when it has none: an older
        integration publishes none, and the wizard's own default is not a name anyone chose."""
        name = (attrs or {}).get("room_name")
        if not isinstance(name, str):
            return ""
        name = name.strip()[:40]
        return "" if name.lower() in ("default", "crop steering", "crop steering system") else name

    def _where(self, room, zone=None):
        """Where a notification is about, the way the operator named it: "Tent · GT4 (Z2)". An
        install with one unnamed room says nothing about the room; the internal "default" is
        never shown unless two rooms would otherwise read the same."""
        name = getattr(room, "room_name", "")
        if not name and len(self.rooms) > 1:
            name = room.slug
        if zone is None:
            return name
        return " · ".join(p for p in (name, self._zone_title(room, zone)) if p)

    @staticmethod
    def _zone_title(room, zone):
        """A zone in a notification: "GT4 (Z2)" when the operator named it, else "Zone 2". The
        number is always there, because the entity ids and the log say zone N."""
        name = getattr(room, "zone_names", {}).get(zone)
        return f"{name} (Z{zone})" if name else f"Zone {zone}"

    def _alert_due(self, key, code=None):
        """Whether `key` may be raised now: out of its 30-minute repeat window, or raised under a
        different code at least 5 minutes ago. One key can carry several codes (a probe going from
        CS-101 to CS-102, a zone from CS-206 to CS-205), and its card must not keep the old
        diagnosis for half an hour; the 5 minutes stop a flapping cause re-raising it every loop."""
        last = self._alerted.get(key)
        if not last:
            return True
        age = (_C.datetime.now() - last).total_seconds()
        if code is not None and self._alert_codes.get(key, code) != code:
            return age >= 300
        return age >= 1800

    def _push_due(self, key, code, now):
        """Whether this raise of `key` also pushes to a phone (see NOT_WATERING_CODES): the first raise of an
        episode always does; its repeats decay by the code's severity. A push only ever goes with a card, so a
        step falls due at the card's next update after it. Call before the raise is recorded in _alerted."""
        pushes = self.__dict__.setdefault("_pushes", {})  # key -> (pushes this episode, the last one's time, code)
        last = self._alerted.get(key)
        count, pushed, was = pushes.get(key, (0, None, None))
        if last is None or was != code or (now - last).total_seconds() > _C.ALERT_EPISODE_GAP_S:
            count, pushed = 0, None  # a new episode
        if pushed is None:
            due = True
        elif code in _C.CRITICAL_CODES or code in _C.NOT_WATERING_CODES:
            due = (now - pushed).total_seconds() >= 1800
        elif code in _C.INFO_CODES:
            due = False
        else:
            step = _C.WARNING_REPUSH_MIN[min(count, len(_C.WARNING_REPUSH_MIN)) - 1]
            due = (now - pushed).total_seconds() >= step * 60
        pushes[key] = (count + 1, now, code) if due else (count, pushed, code)
        return due

    def _carry_retired_switches(self, room):
        """Switch the engine switch off for each RETIRED_SWITCHES entry that reads off, and return
        their names. Only ever OFF: an off one never switches watering back on. A retired switch
        that is on, missing or unreadable changes nothing (the integration will remove them).
        Not while an interrupted shot is unsettled: the shot is settled first. (_reconcile_room_inflight
        once left what the shot opened running while the engine switch was off; it no longer asks that
        switch, and the order is kept.) The names still hold the room (_blocked) until the switch goes
        off after the shot is settled."""
        off = []
        for key, name in _C.RETIRED_SWITCHES:
            entity = f"switch.crop_steering_{room.prefix}{key}"
            state, _, _ = _C.ha_get(entity)
            if str(state).lower() != "off":
                continue
            off.append(name)
            if getattr(room, "shot_inflight", None) or not self._on(room_gate(room), False):
                continue  # a shot still to settle, or watering is off already: nothing is switched
            _C.ha_call(room_gate(room).split(".", 1)[0], "turn_off", entity_id=room_gate(room))
            _C.log(f"[{room.slug}] {name} ({entity}) is off: engine switch {room_gate(room)} switched off")
            self._alert(
                f"retired_switch_{room.slug}_{key}",
                "CS-208",
                f"{name} is off, so the kill switch is off",
                f"{name} is retired. The kill switch of the room ({room_gate(room)}) now stops the "
                f"water. {name} ({entity}) is off, so the controller set the kill switch to off. The "
                f"controller does this again while {name} stays off. Set {name} to on in Home Assistant. "
                "Then set Watering to on in Crop Steering → Settings → Watering.",
                room=room,
            )
        return off

    def _alert(self, key, code, title, message, room=None, zone=None, quiet=True, entity_id=None):
        """Raise notification `f2_{key}` with its error code (docs/error-codes.json; the dashboard's
        Settings > Help page lists the same catalog). The key, and so the notification id, never changes
        with the wording: an update replaces an old notification instead of adding a second one.
        True once Home Assistant has it; False while it is inside its quiet period (`quiet`: for a
        condition re-checked every loop) or could not be created. The first raise of an episode Home Assistant
        took is journaled (alert.raised), with `entity_id`: the sensor or switch it is about, when it is about one;
        a standing alert's repeats are not (a new code, a raise after it cleared, or one after over
        ALERT_EPISODE_GAP_S is a new episode, as for the push)."""
        if room is not None and zone is not None and zone in getattr(room, "state", {}):
            day_summary.alert(room.state[zone], code)  # the code, for the zone's grow-day summary
        if quiet and not self._alert_due(key, code):
            return False
        now = _C.datetime.now()
        where = self._where(room, zone) if room is not None else ""
        title = f"{where}: {title} ({code})" if where else f"{title[:1].upper()}{title[1:]} ({code})"
        _C.log("ALERT", title, "-", " ".join(message.split()))
        message = (
            f"{message}\n\nCode {code}. What it means and what to do: "
            "Crop Steering → System → Help & codes → Alert codes."
        )
        # The 30-minute quiet period starts only once Home Assistant HAS the notification: an alert
        # raised while it is unreachable (the moment a close fails, typically) is raised again on the
        # next call, not silenced for half an hour. The phone push goes with it, never without it.
        if not _C.ha_call(
            "persistent_notification",
            "create",
            title=title,
            message=message,
            notification_id=f"f2_{key}",
        ):
            return False
        last = self._alerted.get(key)
        new_episode = (last is None or self._alert_codes.get(key) != code
                       or (now - last).total_seconds() > _C.ALERT_EPISODE_GAP_S)
        push = self._push_due(key, code, now)
        self._alerted[key] = now
        self._alert_codes[key] = code
        prefix = getattr(room, "prefix", "") or ""
        self.__dict__.setdefault("_alert_rooms", {})[key] = prefix  # alert.cleared goes to the same room
        data = {"key": key, "title": title}
        if entity_id:
            data["entity_id"] = entity_id
        if new_episode:
            self._journal(prefix, "alert.raised", zone=zone, code=code, data=data)
        if push and self._muted(room, code):
            _C.log("ALERT push held:", key, "its room is muted in Crop Steering")
            push = False
        if push:
            self._push(key, code, title, message, room, zone, self._notify_config()[0])
        return True

    def _push(self, key, code, title, message, room, zone, recipients):
        """An alert's phone push (docs/NOTIFICATIONS.md). With phones set up in the integration it goes through
        crop_steering.notify to the ones whose row ticks its kind of alert, and nothing is pushed here. With none,
        or when that call fails, it goes to the notify_service option exactly as it always did: never both, and
        never lost to the router."""
        if recipients:
            try:
                if self._route(key, code, None, room, zone, title, message, code in _C.CRITICAL_CODES):
                    return
            except Exception as e:  # whatever goes wrong, the push goes the old way
                _C.log("notify: crop_steering.notify failed", key, e)
        dom, _, svc = self.notify_service.partition("/")
        if dom and svc:
            _C.ha_call(dom, svc, title=title, message=message)
        else:
            _C.log("notify: the push for", key, "went to no phone: none takes it in Crop Steering, and the "
                "notify_service option is empty")

    def _route(self, key, code, event, room, zone, title, message, urgent=False, timeout=None,
               overlays=None):
        """Hand one push to crop_steering.notify, asking for its answer -> True when the integration took it: sent
        to the phones that ask for it, or to none because none does. False when it could not be asked, refused it
        (HTTP 4xx or 5xx, no answer in `timeout`), sent it nowhere and said why (nobody set up after all, or every
        phone it tried failed), or when an emergency (`urgent`) reached no phone at all."""
        if timeout is None:
            timeout = _C.NOTIFY_TIMEOUT_S
        data = {"key": key, "title": title, "message": message}
        for name, value in (("code", code), ("event", event), ("zone", zone)):
            if value is not None:
                data[name] = value
        if room is not None:
            data["room"] = room.prefix
        if urgent:
            data["urgent"] = True
        if overlays:  # the AI's settings this push is about: Keep and Undo on the phone (the integration's overlays.py)
            data["overlays"] = overlays
        status, answer = _C.ha_service_response("crop_steering", "notify", data, timeout)
        if status is None or not 200 <= status < 300:
            _C.log("notify: crop_steering.notify did not take", key, "HTTP", status)
            return False
        sent = answer.get("sent_to") if isinstance(answer, dict) else None
        if isinstance(answer, dict) and answer.get("error") and not sent:
            _C.log("notify: crop_steering.notify sent", key, "to nobody:", answer["error"])
            return False
        if urgent and not sent:  # an emergency must reach a phone: the notify_service option is tried next
            _C.log("notify: emergency", key, "reached no phone through crop_steering.notify")
            return False
        return True

    def _notify_config(self, refresh=False):
        """(recipients, idle_hours) from the integration's sensor.crop_steering_notify_config, and the rooms muted
        in it into _notify_mutes (_muted): read by each loop at
        most once a minute (`refresh`), and otherwise the last reading, so an alert never waits on the read. An
        integration without it (older than notifications) or unable to read its store: (0, 3.0), so every push
        goes to the notify_service option exactly as before and CS-209 counts 3 hours."""
        now = _C.time.monotonic()
        cached = getattr(self, "_notify_cfg", None)
        if cached is not None and (not refresh or 0 <= now - cached[0] < _C.NOTIFY_CONFIG_S):
            return cached[1]
        attrs = _C.ha_get(_C.NOTIFY_CONFIG)[1]
        attrs = attrs if isinstance(attrs, dict) else {}
        # An integration that puts Keep and Undo on a push about the AI's settings says so; an older one would
        # refuse the push that names them.
        self._notify_overlays = attrs.get("overlay_actions") is True
        try:
            recipients = max(0, int(attrs.get("recipients") or 0))
        except (TypeError, ValueError):
            recipients = 0
        try:
            idle = float(attrs.get("idle_hours"))
        except (TypeError, ValueError):
            idle = _C.IDLE_HOURS
        idle = min(_C.IDLE_HOURS_RANGE[1], max(_C.IDLE_HOURS_RANGE[0], idle)) if math.isfinite(idle) else _C.IDLE_HOURS
        mutes = {}  # room prefix -> until; an integration from before mutes has none
        for prefix, until in (attrs.get("muted") if isinstance(attrs.get("muted"), dict) else {}).items():
            try:
                until = _C.datetime.fromisoformat(until)
            except (TypeError, ValueError):
                continue
            if until.tzinfo is not None:
                mutes[prefix] = until
        self._notify_mutes = mutes
        self._notify_cfg = (now, (recipients, idle))
        return recipients, idle

    def _muted(self, room, code):
        """Whether an alert's push stays with nobody because its room is muted until a later time (the
        integration's sensor.crop_steering_notify_config `muted`, as last read): never a critical code, nor an
        alert about no room in particular. Covers the notify_service fallback too."""
        if room is None or code in _C.CRITICAL_CODES:
            return False
        self._notify_config()  # the last reading, or the first
        until = self._notify_mutes.get(room.prefix)
        return until is not None and until > _C.datetime.now(timezone.utc)

    def _notify_event(self, event, room, zone, *detail):
        """A phase change ("phase": was, to, why) or a setting the AI assistant moved ("jev_setpoint": words, why[, the number's
        entity id when it was written, for Keep and Undo on the phone]): not an
        alert, so no card, and pushed only through crop_steering.notify, never to the notify_service option
        (docs/NOTIFICATIONS.md). Queued, and sent once the loop's shots are done (_send_events), so a slow Home
        Assistant never holds one up."""
        self.__dict__.setdefault("_events", []).append((event, room, zone, detail))

    def _send_events(self):
        """The events queued this loop, to the phones that ask for them, when any phone is set up at all: one push
        per room and kind (lights-off moves every zone at once), within EVENTS_BUDGET_S for the lot. One that
        fails, or is left when the time is up, is logged and dropped: an event is never worth a retry, nor a push
        to notify_service."""
        events = self.__dict__.pop("_events", None) or []
        if not events or not self._notify_config()[0]:
            return
        grouped = {}
        for event, room, zone, detail in events:
            grouped.setdefault((event, room.slug), (event, room, []))[2].append((zone, detail))
        deadline = _C.time.monotonic() + _C.EVENTS_BUDGET_S
        for event, room, items in grouped.values():
            left = deadline - _C.time.monotonic()
            if left <= 0:
                _C.log("notify: no time left this loop, not sent:", event, room.slug, len(items))
                continue
            try:
                zone = items[0][0] if len(items) == 1 else None
                title, message = self._event_text(event, room, items)
                key = f"{event}_{room.slug}" + (f"_z{zone}" if zone is not None else "")
                overlays = [d[2] for _z, d in items if event == "jev_setpoint" and len(d) > 2]
                self._route(key, None, event, room, zone, title, message, timeout=min(_C.NOTIFY_TIMEOUT_S, left),
                            overlays=overlays if getattr(self, "_notify_overlays", False) else None)
            except Exception as e:
                _C.log("notify: event not sent", event, room.slug, e)

    def _event_text(self, event, room, items):
        """A room's events of one kind this loop as one push -> (title, message): one zone's in its own words, or
        a line for each ("Zone 1: P2 → P3, lights-off -> P3")."""
        moves = []
        for zone, detail in items:
            if event == "phase":
                was, to, why = detail
                moves.append((zone, f"{was} → {to}", why))
            else:
                words, why = detail[:2]
                moves.append((zone, f"the AI assistant changed {words}", why))
        if len(moves) == 1:
            zone, head, why = moves[0]
            return f"{self._where(room, zone)}: {head}", why or head
        what = "phase changes" if event == "phase" else "settings the AI assistant changed"

        name = self._where(room)
        title = f"{name}: {what}" if name else what[:1].upper() + what[1:]
        return title, "\n".join(
            f"{self._zone_title(room, zone)}: {head}" + (f", {why}" if why else "") for zone, head, why in moves
        )

    def _watch_backup(self, room, zone, snap, now):
        """CS-310 (docs/error-codes.json) -> whether the zone is held as backed up. Its moisture rose by
        BACKUP_RISE_PTS within BACKUP_WINDOW_MIN while its valve, opened by the controller or by hand, stayed shut
        for that time and the BACKUP_GRACE_MIN before it: water coming up from below, a table that isn't draining.
        The readings compared start only BACKUP_GRACE_MIN after the zone's last water and after the controller
        started (a valve opened before a restart is not known). Held until the reading has not risen for
        BACKUP_CLEAR_MIN, then the card goes. A room that drains freely is not watched, and a card it had goes."""
        free = _C.ha_get(f"select.crop_steering_{room.prefix}drainage")[0] == "free_drain"
        valve = room.hw["valves"].get(zone)
        last = room.__dict__.setdefault("_last_water", {})
        if valve and _C.hw_get(valve)[0] == "on":
            last[zone] = now
        shot = room.state[zone].get("last_shot")
        wet = max((t for t in (last.get(zone), shot if isinstance(shot, _C.datetime) else None) if t), default=None)
        start = max(now - timedelta(minutes=_C.BACKUP_WINDOW_MIN), self._start + timedelta(minutes=_C.BACKUP_GRACE_MIN))
        if wet is not None:
            start = max(start, wet + timedelta(minutes=_C.BACKUP_GRACE_MIN))
        track = room.__dict__.setdefault("_vwc_track", {}).setdefault(zone, [])
        track.append((now, snap.vwc))
        track[:] = [(t, v) for t, v in track if t >= start]
        recent = sorted(v for t, v in track if t > now - timedelta(minutes=5))
        low = min((v for _, v in track), default=None)
        rising = (not free and len(track) >= 3 and (now - track[0][0]).total_seconds() >= 20 * 60
                  and recent[len(recent) // 2] - low >= _C.BACKUP_RISE_PTS)
        held = room.__dict__.setdefault("_backed_up", {})
        key = f"backup_{room.slug}_z{zone}"
        if rising:
            held[zone] = now
            since = f"since {wet:%H:%M}" if wet else "since before the controller started"
            self._alert(
                key,
                "CS-310",
                "VWC increases with no water: the table does not drain",
                f"The VWC went from {low:.1f}% to {recent[len(recent) // 2]:.1f}% in the last "
                f"{(now - track[0][0]).total_seconds() / 60:.0f} min, but this zone got no water {since}. "
                "Water comes up from below. The table, its drain or the sump is blocked, and the slabs stand "
                "in runoff. Check the table, its drains and the sump pump now. The controller holds the daily "
                "minimum of the zone until the reading stops its increase.",
                room=room,
                zone=zone,
            )
        elif zone in held and (free or now - held[zone] >= timedelta(minutes=_C.BACKUP_CLEAR_MIN)):
            del held[zone]
            _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}")
            self._alerted.pop(key, None)
            self._alert_codes.pop(key, None)
        return zone in held

    def _watch_sump(self, room, now):
        """CS-311 (docs/error-codes.json): the sump pump this room's tables drain to (option sump_power_sensor) has
        drawn no power for sump_silent_h (the room's own hours in sump_silent_hours_by_room, if any) while the room is
        on: no reading above the room's Sump Pump Run Threshold (SUMP_RUN_W when it has none, or it can't be read). Read from Home Assistant's history every SUMP_CHECK_MIN
        (a run lasts about a minute); no evidence either way says nothing. The card goes at its next run.
        CS-320, from the same read: the pump is on now and has not stopped for SUMP_STUCK_MIN."""
        entity = self.sump_sensors.get(room.slug) or self.sump_sensors.get("*")
        checked = getattr(room, "_sump_checked", None)
        if not entity or (checked is not None and now - checked < timedelta(minutes=_C.SUMP_CHECK_MIN)):
            return
        room._sump_checked = now
        silent_h = self.sump_silent_rooms.get(room.slug, self.sump_silent_h)
        hours = max(silent_h, 2 * _C.SUMP_STUCK_MIN / 60)  # enough for CS-320 under a short silent time
        utc = _C.datetime.now(timezone.utc)
        rows = self._device_history(entity, "power", utc - timedelta(hours=hours), gaps=True)
        if rows is None:
            return
        run_w = self._num(f"number.crop_steering_{room.prefix}sump_power_threshold_w", _C.SUMP_RUN_W)
        now_s = utc.timestamp()
        runs = runoff_balance.spans(runoff_balance.bridge([(w, _epoch(t)) for w, t in rows]),
                                    lambda w: w is not None and w > run_w, now_s)
        self._sump_stuck_on(room, entity, runs, run_w, now_s)
        if hours > silent_h:
            ran = any(end > now_s - silent_h * 3600 for _start, end in runs)
        else:
            ran = any(watts is not None and watts > run_w for watts, _changed in rows)
        key = f"sump_{room.slug}"
        if ran:
            self._drop_sump_card(key)
            return
        self._alert(
            key,
            "CS-311",
            "the sump pump has not run",
            f"The sump pump of this room used no power for {silent_h:g} h. Usually it runs each hour "
            "or two while the room gets water. The runoff cannot go out. The sump fills, the water goes back into "
            "the tables, and the slabs stand in it. CS-310 follows when the VWC of a zone increases with no water. "
            "Check the sump pump now: its power, its float switch and that it pumps the water out. If the reading "
            f"is unavailable, check its power plug.\n\nSensor: {entity}",
            room=room,
            entity_id=entity,
        )

    def _drop_sump_card(self, key):
        if key in self._alerted:
            _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}")
            self._alerted.pop(key, None)
            self._alert_codes.pop(key, None)

    def _sump_stuck_on(self, room, entity, runs, run_w, now_s):
        """CS-320: the sump pump is on now and has not stopped for SUMP_STUCK_MIN. A plug that is unavailable now is
        no evidence, so a card already up stays."""
        watts = self._device(entity, "power")[0]
        if watts is None:
            return
        key = f"sump_on_{room.slug}"
        if watts <= run_w or not runs or runs[-1][1] < now_s or now_s - runs[-1][0] < _C.SUMP_STUCK_MIN * 60:
            self._drop_sump_card(key)
            return
        self._alert(
            key,
            "CS-320",
            "the sump pump does not stop",
            f"The sump pump of this room has been on for at least {(now_s - runs[-1][0]) / 60:.0f} min. A normal run "
            "takes a few minutes. The float is probably stuck, or the pump runs but moves no water. A pump that runs "
            "dry can burn out, and then the runoff cannot go out. Check the water level in the sump, the float switch "
            f"and the pump now. The runoff estimate is not valid until it stops.\n\nSensor: {entity}",
            room=room,
            entity_id=entity,
        )

    def _watch_runoff(self, room, now):
        """The room's runoff estimate from its sump's water balance (runoff_balance.py), with the select
        runoff_estimator not off and a sump power sensor mapped. Records the sump runs and each mapped AC and
        dehumidifier's run time from history, closes each grow-day's sealed-room balance, refits, and publishes
        sensor.crop_steering_<prefix>runoff_estimate_app. In shown_alerts and ai, a grow-day whose balance does not
        close raises CS-314. Never waters, holds or moves a setting."""
        mode = _C.ha_get(f"select.crop_steering_{room.prefix}runoff_estimator")[0]
        room._runoff_mode = mode if mode in _C.RUNOFF_MODES else "off"
        if room._runoff_mode == "off":
            room._runoff_words = None
            return
        entity = self.sump_sensors.get(room.slug) or self.sump_sensors.get("*")
        sensor = f"sensor.crop_steering_{room.prefix}runoff_estimate_app"
        if not entity:
            room._runoff_words = None
            _C.ha_set(sensor, "no_sump", {"why": "no sump power sensor mapped for this room (option sump_power_sensor)",
                                       "friendly_name": "Runoff estimate (room-wide)", "engine": _C.PRODUCT})
            return
        st, now_s = room._runoff, now.timestamp()
        units = list(getattr(room, "hvac_units", None) or [])
        if st["cursor"] is None or now_s - st["cursor"] >= _C.RUNOFF_CHECK_MIN * 60:
            since_s = (st["cursor"] - 600) if st["cursor"] else now_s - _C.RUNOFF_FIRST_H * 3600
            since = _C.datetime.fromtimestamp(since_s, timezone.utc)
            run_w = self._num(f"number.crop_steering_{room.prefix}sump_power_threshold_w", _C.SUMP_RUN_W)
            hvac_w = self._num(f"number.crop_steering_{room.prefix}hvac_run_power_w", _C.HVAC_RUN_W)
            rows = self._device_history(entity, "power", since, gaps=True)
            if rows is not None:
                st["runs"] = runoff_balance.merge(st["runs"], runoff_balance.spans(
                    runoff_balance.bridge([(w, _epoch(t)) for w, t in rows]),
                    lambda w: w is not None and w > run_w, now_s))
            for unit in units:
                st["on"][unit] = runoff_balance.merge(st["on"].get(unit, []),
                                                      self._unit_spans(unit, since, hvac_w, now_s))
            st["cursor"] = now_s
            runoff_balance.prune(st, now_s)
            day_start = self._grow_day_start(room, now)
            closed = runoff_balance.day_tick(st, day_start.isoformat(), self._lights_on_s(room, day_start),
                                             self._substrate_water(room))
            self._save_state()
            if closed is not None and room._runoff_mode in ("shown_alerts", "ai"):
                self._runoff_closure_alert(room, closed)
        fitted = getattr(room, "_runoff_fit", None)
        if fitted is None or now_s - fitted[0] >= _C.RUNOFF_FIT_MIN * 60:
            fit = runoff_balance.fit(st, units, self._num(
                f"number.crop_steering_{room.prefix}runoff_attribution_min", 90))
            room._runoff_fit = fitted = (now_s, fit)
        volume, source = self._sump_volume(room, st)
        held = ["the sump pump has not run (CS-311)"] if f"sump_{room.slug}" in self._alerted else []
        today_s = self._lights_on_s(room, self._grow_day_start(room, now))
        if runoff_balance.stuck_between(st, today_s, now_s):
            held.append("the sump pump did not stop for a time today (CS-320)")
        if getattr(room, "_backed_up", None):
            held.append("a table is backing up (CS-310)")
        state, attrs = runoff_balance.estimate(
            st, units, volume=volume, volume_source=source, f=fitted[1], now_s=now_s,
            today_start_s=today_s, unresolvable="; ".join(held) or None)
        shared = sorted(r.slug for r in self.rooms if r is not room and
                        (self.sump_sensors.get(r.slug) or self.sump_sensors.get("*")) == entity)
        if shared:
            attrs["scope"] = f"per sump, shared with {', '.join(shared)}: not split by room"
        room._runoff_words = runoff_balance.words(state, attrs) if room._runoff_mode == "ai" else None
        _C.ha_set(sensor, state, {**attrs, "mode": room._runoff_mode, "units": units, "sump_sensor": entity,
                               "friendly_name": "Runoff estimate (room-wide)", "engine": _C.PRODUCT})

    @staticmethod
    def _lights_on_s(room, day):
        """The epoch seconds of grow-day `day`'s lights-on, on this machine's clock."""
        return (_C.datetime.combine(day, _C.datetime.min.time()) + timedelta(hours=float(room.lights_on_hour))).timestamp()

    def _unit_spans(self, unit, since, hvac_w, now_s):
        """When an AC or dehumidifier ran since `since`: by its power above hvac_w for a sensor, else its state."""
        domain = unit.split(".", 1)[0]
        if domain == "sensor":
            rows = self._device_history(unit, "power", since) or []
            return runoff_balance.spans([(w, _epoch(t)) for w, t in rows], lambda w: w > hvac_w, now_s)
        running = ("cool", "dry", "heat_cool", "auto") if domain == "climate" else ("on", "true", "open", "1")
        rows = _C.ha_history(unit, since) or []
        return runoff_balance.spans([(str(v).lower(), _epoch(t)) for v, t in rows], lambda v: v in running, now_s)

    def _substrate_water(self, room):
        """Litres of water in the room's substrate now: each zone's last VWC x its substrate litres; None when a
        zone has no reading."""
        total = 0.0
        for zone in room.zones:
            vwc = room.state[zone].get("last_vwc")
            if vwc is None:
                return None
            total += float(vwc) / 100.0 * self._substrate_l(room, zone)
        return total

    def _sump_volume(self, room, st):
        """(litres per sump run, where from): the room's own number (a bucket test), else pump flow x the median
        run time, else the sealed-room closure; (None, "unknown") without any."""
        litres = self._num(f"number.crop_steering_{room.prefix}sump_litres_per_run", 0)
        if litres and litres > 0:
            return litres, "sump_litres_per_run"
        flow = self._num(f"number.crop_steering_{room.prefix}sump_pump_flow_lpm", 0)
        runs = sorted(e - s for s, e in st["runs"] if e > s)
        if flow and flow > 0 and runs:
            return flow * runs[len(runs) // 2] / 60.0, "pump flow x run time"
        closure = runoff_balance.closure_volume(st)
        return (closure, "sealed-room closure") if closure else (None, "unknown")

    def _runoff_closure_alert(self, room, day):
        """CS-314: a grow-day whose sump litres miss what a sealed room must give (fed - the substrate's change).
        With the litres per run taken from the closure itself, only a day far from the median says anything."""
        volume, source = self._sump_volume(room, room._runoff)
        error = runoff_balance.closure_error_pct(day, volume)
        if error is None or abs(error) <= runoff_balance.CLOSURE_ALERT_PCT:
            return
        want = runoff_balance.balance_litres(day)
        self._alert(
            f"runoff_closure_{room.slug}",
            "CS-314",
            "the sump water balance does not close",
            f"On the grow-day {day['date'][:10]} the sump took about {day['runs'] * volume:.0f} L ({day['runs']} runs "
            f"of {volume:.1f} L, {source}). A sealed room should have sent it {want:.0f} L: {day['fed_l']:.0f} L fed "
            f"minus the change of water in the substrate. That is {error:+.0f}%. Possible causes are a leak, a sump "
            "run the power plug did not report, a stuck float, or a wrong litres per run. Watering is not changed.",
            room=room,
        )

    def _tank_level(self, room):
        """The room's tank level (tank_level.py) -> (percent or None, low or None). The percent is None when no
        distance sensor is mapped, it has no reading, or the drawdown check says it is stuck. `low` is the
        float's answer, None when no float is mapped or it is unavailable. Read once a loop (_watch_tank)."""
        tank, pct, low = room.tank, None, None
        if tank.get("distance"):
            mm = self._device(tank["distance"], "distance")[0]
            if mm is not None:
                level = tank_level.percent(mm, tank["full_mm"], tank["empty_mm"])
                drawdown = room.tank_drawdown
                was = drawdown["stuck"]
                if tank_level.observe(drawdown, level):
                    pct = level
                if drawdown["stuck"] != was:
                    _C.log(f"[{room.slug}] tank level: " + (
                        f"{tank['distance']} still reads {level:.1f} % although the shots have drawn "
                        f"{drawdown['litres']:.1f} L since it read {drawdown['base_pct']:.1f} %, about "
                        f"{drawdown['litres'] / drawdown['litres_per_pct']:.1f} % at the "
                        f"{drawdown['litres_per_pct']:.2f} L per 1 % it has shown: it looks stuck, so its level "
                        "is not trusted until it moves" if drawdown["stuck"] else
                        f"{tank['distance']} moves again ({level:.1f} %), so its level is trusted again"
                    ))
                    self._save_state()
        if tank.get("float"):
            on = self._on(tank["float"], None)
            low = None if on is None else on == (tank["float_low_state"] == "on")
        return pct, low

    def _watch_tank(self, room):
        """Read the room's tank level and publish it as sensor.crop_steering_<prefix>tank_level, with the minimum
        and overfill latches, and ask for a refill ahead of the minimum (_tank_plan). A room with no tank level
        mapped reads and publishes nothing."""
        if not room.tank:
            self._watch_tank_estimate(room)  # a tank size given instead: estimated, never holding
            return
        pct, low = room.tank_reading = self._tank_level(room)
        drawdown = room.tank_drawdown
        _C.ha_set(
            f"sensor.crop_steering_{room.prefix}tank_level",
            pct if pct is not None else "unknown",
            {
                "unit_of_measurement": "%",
                "friendly_name": "Tank level",
                "stuck": drawdown["stuck"],
                "litres_per_pct": drawdown["litres_per_pct"],
                "low": low,
                "below_minimum": drawdown["low"],
                "over_full": drawdown["over"],
                "minimum_pct": tank_level.LOW_HOLD_PCT,
                "release_pct": tank_level.LOW_RELEASE_PCT,
                "over_pct": tank_level.OVER_HOLD_PCT,
                "over_release_pct": tank_level.OVER_RELEASE_PCT,
                "engine": _C.PRODUCT,
            },
        )
        self._tank_marks(room, pct)
        self._tank_plan(room, pct)

    def _dismiss(self, key):
        """Take card f2_{key} down, when this controller raised it."""
        if key in self._alerted:
            _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}")
            self._alerted.pop(key, None)
            self._alert_codes.pop(key, None)
            self._journal(self.__dict__.get("_alert_rooms", {}).pop(key, ""), "alert.cleared", data={"key": key})

    def _tank_marks(self, room, pct):
        """Move the minimum and overfill latches (tank_level.below_minimum, over_full) by a level read now; saved
        when either moves. CS-904 goes up and comes down with the overfill latch."""
        drawdown = room.tank_drawdown
        if pct is None:
            return
        low = tank_level.below_minimum(drawdown["low"], pct)
        over = tank_level.over_full(drawdown["over"], pct)
        if over != drawdown["over"]:
            key = f"tank_over_{room.slug}"
            if over:
                self._alert(
                    key,
                    "CS-904",
                    "the tank is above its full mark, the fill stopped",
                    f"The tank reads {pct:.1f}%, at or above {tank_level.OVER_HOLD_PCT:g}% of its mapped full "
                    "distance. The controller sets the fill valve of a batch to off, and opens no fill valve, until "
                    f"the tank reads {tank_level.OVER_RELEASE_PCT:g}% or less. The shots continue. Check that the fill "
                    "valve closes. Check the full and empty distances of the tank in Rooms & setup."
                    f"\n\nSensor: {room.tank['distance']}",
                    room=room,
                    entity_id=room.tank["distance"],
                    quiet=False,
                )
            else:
                self._dismiss(key)
        if (low, over) != (drawdown["low"], drawdown["over"]):
            drawdown.update(low=low, over=over)
            self._save_state()

    def _tank_hold(self, room):
        """(why, its code) the reservoir minimum holds the room's shots (docs/USER_GUIDE.md, "Reservoir minimum"), else
        None.
        Armed only by a tank level mapped in Rooms & setup (tank_level.mapping): a batch tank's full float is not a
        level, so a room without one, as every room is until its operator maps one, is never held here. A level
        that reads nothing, or that the drawdown check says is stuck, holds (CS-902): a pump run dry is what the
        minimum is there for. At or below 8 % holds until 12 % (CS-901), and so does a low float."""
        tank = room.tank
        if not tank:
            return None
        pct, low = room.tank_reading = self._tank_level(room)
        unread = [e for e, value in ((tank.get("distance"), pct), (tank.get("float"), low)) if e and value is None]
        if unread:
            names = ", ".join(unread)
            self._alert(
                f"tank_unknown_{room.slug}",
                "CS-902",
                "the tank level is not readable, no shots",
                "The tank level of this room gives no usable reading, or its distance sensor seems stuck (the "
                "level did not decrease while the shots took water from the tank). The controller cannot know how "
                "much water remains, so no shot starts, because a pump that takes in air runs dry. The shots start "
                f"again when the level reads again. Check the sensor, its power and its position.\n\nSensor: {names}",
                room=room,
            )
            return f"tank level unknown ({names})", "CS-902"
        self._dismiss(f"tank_unknown_{room.slug}")
        self._tank_marks(room, pct)
        if (pct is not None and room.tank_drawdown["low"]) or low:
            level = f"reads {pct:.1f} %" if pct is not None and room.tank_drawdown["low"] else "float reads low"
            self._alert(
                f"tank_low_{room.slug}",
                "CS-901",
                "the tank is at its minimum, no shots",
                f"The tank of this room {level}: at or below its {tank_level.LOW_HOLD_PCT:g}% minimum, or its low "
                "float switch reads low. No shot starts, because a pump that takes in air runs dry and can lose its "
                f"prime. The shots start again when the tank reads {tank_level.LOW_RELEASE_PCT:g}% or more and its "
                "float switch, if it has one, does not read low. Refill the tank.",
                room=room,
            )
            return f"tank at its minimum ({level})", "CS-901"
        self._dismiss(f"tank_low_{room.slug}")
        return None

    def _tank_short(self, room, zone, litres):
        """A shot of `litres` waits when it would take the tank to its minimum: the level now, less what the litres
        take off it at the litres per 1 % the tank has shown (the drawdown check). Nothing waits before those are
        learned, or with no distance sensor mapped. The litres are kept for the plan-ahead refill (_tank_plan)."""
        if not room.tank.get("distance"):
            return None
        room.tank_round[zone] = litres
        pct = (getattr(room, "tank_reading", None) or (None, None))[0]
        drop = tank_level.drop(room.tank_drawdown, litres)
        if pct is None or drop is None or pct - drop > tank_level.LOW_HOLD_PCT:
            return None
        return (f"this {litres:.1f} L shot would take the tank from {pct:.1f} % to {pct - drop:.1f} %, "
                f"at or below its {tank_level.LOW_HOLD_PCT:g} % minimum")

    def _tank_plan(self, room, pct):
        """CS-903, the plan-ahead refill: one more round of shots, each zone's last, would take the tank to its
        minimum. It only tells; a shot that would cross the minimum waits (_tank_short). Its card comes down once
        a round leaves the tank at 12 % or more, after a refill."""
        need = sum(room.tank_round.values())
        drop = tank_level.drop(room.tank_drawdown, need) if need else None
        if pct is None or drop is None:
            return
        key = f"tank_refill_{room.slug}"
        if pct - drop <= tank_level.LOW_HOLD_PCT:
            self._alert(
                key,
                "CS-903",
                "refill the tank before the next set of shots",
                f"The tank reads {pct:.1f}%. One more set of shots ({need:.1f} L, the last shot of each zone) takes "
                f"it to about {pct - drop:.1f}%, at or below its {tank_level.LOW_HOLD_PCT:g}% minimum. The controller "
                f"calculates this from the {room.tank_drawdown['litres_per_pct']:.2f} L for each 1% that the tank "
                "showed. A shot that crosses the minimum waits until the tank is full again. Refill the tank now.",
                room=room,
            )
        elif pct - drop >= tank_level.LOW_RELEASE_PCT:
            self._dismiss(key)

    def _tank_over(self, room):
        """The overfill guard a batch's fill reads (dosing_runner._fill): True while the tank reads at or over
        102 %, until it reads 98 % or less. False with no distance sensor mapped, so a fill stops on its full
        float as it always did; a level that reads nothing keeps the last answer."""
        if not getattr(room, "tank", {}).get("distance"):
            return False
        self._tank_marks(room, self._tank_level(room)[0])
        return room.tank_drawdown["over"]

    def _watch_idle(self, room, now, lights_on, pub):
        """CS-209 (docs/NOTIFICATIONS.md): the room is on, its lights are on and a zone is in P1 or P2, and no zone
        has had a shot for idle_hours. The clock starts when that holds and again at every shot in the room; the
        card comes at idle_hours and again each idle_hours after while it lasts, and goes at the next shot, or
        once lights-off or P0 and P3 end it. A room that is off never reaches here (_loop_room)."""
        if not (lights_on and any(room.state[z].get("phase") in ("P1", "P2") for z in room.zones)):
            self._idle_reset(room, now)
            return
        began = getattr(room, "_idle_began", None)
        if began is None:
            began = room._idle_began = self._idle_start(room, now)
        shots = [room.state[z].get("last_shot") for z in room.zones if not room.state[z].get("last_shot_is_anchor")]
        start = max([began, *(shot for shot in shots if isinstance(shot, _C.datetime))])
        if start != getattr(room, "_idle_from", None):  # the clock started, or a shot restarted it
            room._idle_from, room._idle_raised = start, 0
            self._idle_dismiss(room)
        hours = self._notify_config()[1]
        idle = (now - start).total_seconds() / 3600.0
        due = int(idle // hours)
        if due > getattr(room, "_idle_raised", 0) and self._alert(
            f"idle_{room.slug}",
            "CS-209",
            "no shots for some hours",
            f"No zone in this room got a shot for {idle:.1f} h while its lights were on and a zone "
            f"was in P1 or P2. {self._idle_why(room, pub)} This alert comes again each "
            f"{'hour' if hours == 1 else f'{hours:g} h'} while the condition stays. It clears at the next shot.",
            room=room,
            quiet=False,
        ):
            room._idle_raised, room._idle_card = due, True

    def _idle_start(self, room, now):
        """When the room's CS-209 clock began, as far as can be told: after the last loop that saw it not running
        (lights off, no zone in P1 or P2, the room off), after today's lights-on and after the first zone now in P1
        or P2 moved there. After a restart that is what the saved state says, so a restart does not reset it; a
        zone now in P2 ramped in P1 before that, so it is never earlier than the truth."""
        lights_on = _C.datetime.combine(self._grow_day_start(room, now), _C.datetime.min.time())
        moved = [room.state[z].get("last_phase_change") for z in room.zones
                 if room.state[z].get("phase") in ("P1", "P2")]
        moved = [when for when in moved if isinstance(when, _C.datetime)]
        times = [lights_on + timedelta(hours=room.lights_on_hour), getattr(room, "_idle_off", None),
                 min(moved) if moved else None]
        return min(now, max(t for t in times if t is not None))

    def _idle_reset(self, room, now):
        """CS-209's clock is not running: it may start only after now, and its card goes."""
        room._idle_began, room._idle_from, room._idle_off = None, None, now
        self._idle_dismiss(room)

    def _idle_dismiss(self, room):
        """Take CS-209's card down when one may be up: after this controller raised it, and once after a start,
        whatever the last run left."""
        if getattr(room, "_idle_card", None) is False:
            return
        key = f"idle_{room.slug}"
        if _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}"):
            room._idle_card = False
        self._alerted.pop(key, None)
        self._alert_codes.pop(key, None)

    def _why_gates(self, room, pub):
        """What stops this room being watered, for the AI assistant's why answers (brain_bridge.why_state): its kill
        switch, each external hold (hold_entities) that reads on or cannot be read, and each zone's hold and decision
        from this pass (pub: _blocked, as the shots saw it). Read only when a question is asked; bounded in size."""
        def read(entity):
            v, attrs, _ = _C.ha_get(entity)
            state = ("unreadable" if v in (None, "unknown", "unavailable", "")
                     else "on" if str(v).lower() in _C.ON_STATES else "off")
            name = (attrs or {}).get("friendly_name") or entity.split(".")[-1].replace("_", " ")
            return {"name": str(name)[:60], "state": state}
        holds = [h for h in map(read, self.hold_entities[:10]) if h["state"] != "off"]
        zones = {z: {"block": str(d["block"])[:160] if d.get("block") else None,
                     "decision": str(d.get("reason") or "")[:120]}
                 for z, d in sorted((pub or {}).items())}
        out = {"kill_switch": read(room_gate(room)), "holds_on": holds, "zones": zones}
        if getattr(room, "_runoff_words", None):  # the runoff estimator set to ai: a room-wide hint, never a catch
            out["runoff_estimate"] = room._runoff_words
        return out

    def _idle_why(self, room, pub):
        """Why nothing has been watered, as far as this pass can tell: watering switched off, a hold (_blocked), or
        nothing called for water."""
        if not self._on(room_gate(room), False):
            return f"The kill switch of this room ({room_gate(room)}) is off."
        holds = []
        for zone in sorted(room.zones):
            if room.state[zone].get("phase") in ("P1", "P2"):
                hold = (pub.get(zone) or {}).get("block") or self._blocked(room, zone)
                if hold:
                    holds.append(f"{self._zone_title(room, zone)}: {hold}")
        if holds:
            return f"A hold stops the shots. {'; '.join(holds)}."
        return ("No zone asked for water: no zone in P1 or P2 became dry enough to reach its re-water point. If "
                "the plants drink, check the probes and the re-water point of each zone.")

    def _dosing_alert(self, room, code, title, message, event=None):
        """An alert the dosing runner raised (docs/DOSING.md) -> True once Home Assistant has it (the
        runner keeps it until then). Only these codes exist, each written out here so the error-code
        list sees it; `room` is None for a room no longer set up, or for dosing as a whole. Each
        event (a dose, a batch, a restart) has its own notification: a second one within 30 minutes
        is never swallowed by the first. The runner paces an event's repeats itself (and a repeat
        replaces its card)."""
        key = self._dosing_key(room, code, event)
        if code == "CS-801":
            return self._alert(key, "CS-801", title, message, room=room, quiet=False)
        if code == "CS-802":
            return self._alert(key, "CS-802", title, message, room=room, quiet=False)
        if code == "CS-803":
            return self._alert(key, "CS-803", title, message, room=room, quiet=False)
        if code == "CS-804":
            return self._alert(key, "CS-804", title, message, room=room, quiet=False)
        if code == "CS-805":
            return self._alert(key, "CS-805", title, message, room=room, quiet=False)
        if code == "CS-806":
            return self._alert(key, "CS-806", title, message, room=room, quiet=False)
        if code == "CS-807":
            return self._alert(key, "CS-807", title, message, room=room, quiet=False)
        if code == "CS-808":
            return self._alert(key, "CS-808", title, message, room=room, quiet=False)
        if code == "CS-809":
            return self._alert(key, "CS-809", title, message, room=room, quiet=False)
        if code == "CS-906":
            return self._alert(key, "CS-906", title, message, room=room, quiet=False)
        _C.log("dosing alert refused: not in the error-code list", code)
        return True  # never deliverable: not kept

    @staticmethod
    def _dosing_key(room, code, event=None):
        return f"dosing_{getattr(room, 'slug', 'gone')}_{code[3:]}" + (f"_{event}" if event else "")

    def _dosing_dismiss(self, room, code, event=None):
        """Take down an alert the dosing runner raised (the refill reminder, once the tank is refilled)
        -> True once Home Assistant has dismissed it."""
        key = self._dosing_key(room, code, event)
        self._alerted.pop(key, None)
        self._alert_codes.pop(key, None)
        return _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}")

    def _dosing_may_act(self, room):
        """Whether dosing may act on its own in this room (pH auto-correct): the room is on and its kill
        switch reads on. A request a person makes is not asked this."""
        return self._room_active(room) and self._on(room_gate(room), False)

    @staticmethod
    def _held_by_a_person(block):
        """A hold a person set on purpose: the kill switch, a zone switched off, a manual override."""
        text = str(block)
        return ("kill switch off" in text or "engine switch switched off" in text
                or text in ("zone disabled", "manual override"))

    def _watch_held(self, room, now, pub):
        """CS-211 (opt-in: the room's held_alert_hours, 0 = off): a zone that has asked for water and been held
        by the same kind of block, never a person's (_held_by_a_person), with no shot since, for that many hours.
        The clock starts at the first held shot and stops at the next shot the zone gets; a pass where the zone
        asks for nothing leaves it running. Held in memory: a restart starts it again. It only ever tells."""
        hours = self._num_or_none(f"number.crop_steering_{room.prefix}held_alert_hours")
        since = room.__dict__.setdefault("_held_since", {})
        raised = room.__dict__.setdefault("_held_raised", set())
        for zone in sorted(pub):
            d = pub[zone]
            block = d.get("block")
            if not d.get("fire"):
                continue
            if block and not self._held_by_a_person(block) and hours and hours > 0:
                since.setdefault(zone, (now, block))
            else:
                since.pop(zone, None)
        for zone in list(since):
            if not hours or hours <= 0 or zone not in room.zones:
                since.pop(zone, None)
        for zone in sorted(raised - set(since)):
            key = f"held_{room.slug}_z{zone}"
            if _C.ha_call("persistent_notification", "dismiss", notification_id=f"f2_{key}"):
                raised.discard(zone)
            self._alerted.pop(key, None)
            self._alert_codes.pop(key, None)
        for zone, (started, first) in sorted(since.items()):
            held_h = (now - started).total_seconds() / 3600.0
            if held_h < hours:
                continue
            now_block = (pub.get(zone) or {}).get("block") or first
            if self._alert(
                f"held_{room.slug}_z{zone}",
                "CS-211",
                "shots held for too long",
                f"This zone asked for water and got no shot for {held_h:.1f} h: a hold stops its shots. The hold "
                f"now: {now_block}. Your limit for this alert is {hours:g} h (Shots held alert). Remove the hold, "
                "or water the zone by hand. This alert comes again every 30 minutes while the hold lasts. It clears "
                "at the next shot of the zone.",
                room=room,
                zone=zone,
            ):
                raised.add(zone)

    def _dim_settings(self, room):
        return {key: dry_dim.setting(self._num_or_none(f"number.crop_steering_{room.prefix}dry_dim_{key}"), key)
                for key in dry_dim.SETTINGS}

    def _dim_alert(self, room, code, title, message, quiet=False):
        """An alert about the room's dimmed light: CS-810 for each dim, restore and hand-over, CS-811 (critical)
        for a room dimmed past its longest time or a light that does not come back."""
        key = f"dim_{room.slug}"
        if code == "CS-810":
            return self._alert(key, "CS-810", title, message, room=room, quiet=quiet)
        if code == "CS-811":
            return self._alert(key, "CS-811", title, message, room=room, quiet=quiet)
        return False

    def _light_reads(self, light, want, tries=5):
        """Read a light back until its brightness is within dry_dim.TOLERANCE of `want` -> True when it is."""
        for attempt in range(tries):
            state, attributes, _ = _C.ha_get(light)
            got = dry_dim.brightness(attributes)
            if str(state).lower() == "on" and got is not None and abs(got - want) <= dry_dim.TOLERANCE:
                return True
            if attempt < tries - 1:
                _C.time.sleep(1.0)
        return False

    def _watch_dim(self, room, now, lights_on, snaps, off_why=None):
        """Light dimming on dry substrate (dry_dim.py), once a pass. `off_why`: the room is off this pass,
        so a dim it holds is restored for that reason and nothing new is dimmed."""
        record = getattr(room, "_dim", None)
        dimmer = room.__dict__.get("_dimmer") or room.__dict__.setdefault("_dimmer", dry_dim.Dimmer())
        enabled = self._on(f"switch.crop_steering_{room.prefix}dry_dim", False)
        if record is None and (not enabled or off_why):
            dimmer.dry_since = dimmer.ok_since = None
            return
        light = (record or {}).get("light") or getattr(room, "light_entity", "")
        state, attributes, _ = _C.ha_get(light) if light else (None, {}, None)
        s = self._dim_settings(room)
        if off_why:
            action, why = "restore", off_why
        else:
            px = room.prefix
            readings = {z: snap.vwc for z, snap in (snaps or {}).items()
                        if self._on(f"switch.crop_steering_{px}zone_{z}_enabled", False)}
            action, why = dimmer.step(
                record, now=now, enabled=enabled, allowed=self._on(room_gate(room), False), lights_on=lights_on,
                to_off_min=self._hours_to(now, room.lights_off_hour) * 60.0,
                light=getattr(room, "light_entity", ""), state=None if state is None else str(state).lower(),
                attributes=attributes, readings=readings, s=s)
            if action == "dim":
                dry = ", ".join(f"{self._zone_title(room, z)} {v:g}%" for z, v in sorted(readings.items())
                                if dry_dim.DEAD_VWC <= v < s["floor_vwc"])
                return self._dim(room, now, light, attributes, why, dry, s)
        if action == "restore":
            return self._undim(room, record, why, s)
        if action == "drop":
            room._dim = None
            self._save_state()
            _C.log(f"[{room.slug}] dimming: {why}; the light is left as it is")
            self._dim_alert(room, "CS-810", "dimming handed back",
                            f"The controller had dimmed {record['light']} because the substrate was dry. Then {why}. "
                            "The controller does not fight another controller: it no longer dims or restores this "
                            f"light. It was at {round(record['was'] / 2.55)}% before the dim. Check its brightness.")

    def _dim(self, room, now, light, attributes, target, dry, s):
        was = dry_dim.brightness(attributes)
        room._dim = {"light": light, "was": was, "set": target, "since": now.isoformat()}
        self._save_state()  # before the light moves, so a restart restores it
        _C.ha_call("light", "turn_on", entity_id=light, brightness=target)
        if not self._light_reads(light, target):
            _C.ha_call("light", "turn_on", entity_id=light, brightness=was)
            back = self._light_reads(light, was)
            if back:
                room._dim = None
                self._save_state()
            elif getattr(room, "_dimmer", None) is not None:
                room._dimmer.restarted = True  # retry restoring on subsequent passes
            _C.log(f"[{room.slug}] dimming: {light} did not read {target}; set back to {was}: {back}")
            self._dim_alert(room, "CS-810", "the light did not dim",
                            f"The substrate is dry ({dry}, under {s['floor_vwc']:g}%) and the controller asked "
                            f"{light} to dim to {s['level_pct']:g}%, but it did not read that brightness. The "
                            "controller set it back to its brightness before"
                            + ("." if back else ", but it does not read that either. Check the light now."))
            return
        _C.log(f"[{room.slug}] dimming: dry substrate ({dry}): {light} {was} -> {target}")
        self._dim_alert(room, "CS-810", "lights dimmed: the substrate is dry",
                        f"The substrate is dry: {dry}, under the floor of {s['floor_vwc']:g}% for "
                        f"{s['after_min']:g} min with the lights on. The controller dimmed {light} from "
                        f"{round(was / 2.55)}% to {s['level_pct']:g}% to slow the drying. It restores the light when "
                        f"every zone reads {s['floor_vwc'] + dry_dim.RECOVER_PTS:g}% for "
                        f"{dry_dim.RECOVER_MIN:g} min, before lights-off, when you switch dimming or the kill switch "
                        f"off, and after {s['max_h']:g} h at most. Find out why the zone is dry: a hold on its shots, "
                        "an empty tank or a blocked dripper.")

    def _undim(self, room, record, why, s):
        light, was = record["light"], record["was"]
        state = str(_C.ha_get(light)[0]).lower()
        if state != "on":  # a restore never switches a light on: an off light is left to its own controller
            if state in ("none", "unknown", "unavailable", ""):
                room._dimmer.restarted = True  # can't be read now: tried again next pass
                return
            room._dim = None
            self._save_state()
            _C.log(f"[{room.slug}] dimming: {light} reads {state}, so it was not set back to {was} ({why})")
            self._dim_alert(room, "CS-810", "a dimmed light was not set back",
                            f"The controller had dimmed {light} because the substrate was dry, and wanted to set it "
                            f"back to {round(was / 2.55)}% ({why}), but the light is off. The controller never switches "
                            "a light on, so it left it. When it comes on again it may still be dimmed: check its "
                            "brightness.")
            return
        _C.ha_call("light", "turn_on", entity_id=light, brightness=was)
        if not self._light_reads(light, was):
            room._dimmer.restarted = True  # tried again every pass
            _C.log(f"[{room.slug}] dimming: {light} did not come back to {was} ({why})")
            self._dim_alert(room, "CS-811", "the light did not come back from a dim",
                            f"The controller dimmed {light} because the substrate was dry, and now asks it back to "
                            f"{round(was / 2.55)}% ({why}), but it does not read that brightness. The controller "
                            "asks again each pass. Check the light now, and set its brightness by hand.", quiet=True)
            return
        room._dim = None
        self._save_state()
        _C.log(f"[{room.slug}] dimming: {light} back to {was} ({why})")
        if why == "max":
            self._dim_alert(room, "CS-811", "lights were dimmed for too long",
                            f"The controller dimmed {light} because the substrate was dry, and it stayed dry for "
                            f"{s['max_h']:g} h, the longest the room may stay dimmed. The controller set the light "
                            f"back to {round(was / 2.55)}%. The zone is still dry: find out why now (a hold on its "
                            "shots, an empty tank, a blocked dripper) and water it by hand if needed.")
        else:
            self._dim_alert(room, "CS-810", "lights back to full",
                            f"The controller set {light} back to {round(was / 2.55)}% after a dim on dry substrate: "
                            f"{why}.")

    def _dosing_hold(self, room):
        """Why dosing holds this room's watering ("making a batch", or "dosing hardware still on: ..."
        while something a dose or batch left does not read off), else None."""
        return self.dosing.holds(room) if self.dosing is not None else None

    def _shot_running(self, slugs):
        """Whether a shot is in flight in one of these rooms, read under the lock a shot starts under,
        so a batch that has just held them never misses one starting."""
        with self._shot_lock:
            room = getattr(self, "_shot_room", None) if getattr(self, "_busy", False) else None
        return room is not None and room.slug in slugs

    def _jev_alert(self, room, zone, judge, alert):
        """An alert one of the AI assistant's judges, or the AI assistant's runtime, raised (docs/AI_ASSISTANT.md). Only these codes exist: a judge can
        never raise anything the error-code list does not explain. `zone` None is a room-wide alert."""
        key = f"jev_{judge}_{room.slug}" + ("" if zone is None else f"_z{zone}")
        code, title, message = alert.get("code"), alert.get("title", ""), alert.get("message", "")
        if code == "CS-701":
            return self._alert(key, "CS-701", title, message, room=room, zone=zone)
        elif code == "CS-702":
            return self._alert(key, "CS-702", title, message, room=room, zone=zone)
        elif code == "CS-703":
            return self._alert(key, "CS-703", title, message, room=room, zone=zone)
        elif code == "CS-705":
            return self._alert(key, "CS-705", title, message, room=room, zone=zone)
        elif code == "CS-706":
            return self._alert(key, "CS-706", title, message, room=room, zone=zone)
        elif code == "CS-707":
            return self._alert(key, "CS-707", title, message, room=room, zone=zone)
        elif code == "CS-708":
            return self._alert(key, "CS-708", title, message, room=room, zone=zone)
        elif code == "CS-709":
            return self._alert(key, "CS-709", title, message, room=room, zone=zone)
        elif code == "CS-710":
            return self._alert(key, "CS-710", title, message, room=room, zone=zone)
        elif code == "CS-711":
            return self._alert(key, "CS-711", title, message, room=room, zone=zone)
        elif code == "CS-712":
            return self._alert(key, "CS-712", title, message, room=room, zone=zone)
        elif code == "CS-713":
            return self._alert(key, "CS-713", title, message, room=room, zone=zone)
        _C.log("brain alert refused: not in the error-code list", judge, code)
        return False

    @staticmethod
    def _jev_read(entity):
        """One entity's state for the AI assistant's context (the room's flower start date)."""
        return _C.ha_get(entity)[0]

    def _watch_deadhead(self, room, now):
        """The room's pump (option pump_power_sensor) draws more than its Pump Dead-Head Power while every zone valve
        of the room reads off, for DEADHEAD_S, with no shot in flight, no hold on and no batch running. Only tells."""
        entity = self.pump_power.get(room.slug) or self.pump_power.get("*")
        if not entity or not room.hw.get("pump"):
            return
        key = f"deadhead_{room.slug}"
        busy = (getattr(room, "shot_inflight", None) or self._dosing_hold(room)
                or (self.dosing is not None and self.dosing.running())
                or any(self._on(f, False) for f in self.hold_entities))
        watts = self._device(entity, "power")[0]
        limit = self._num(f"number.crop_steering_{room.prefix}pump_deadhead_watts", _C.DEADHEAD_W)
        shut = all(_C.hw_get(v)[0] == "off" for v in room.hw.get("valves", {}).values())
        if busy or watts is None or watts <= limit or not shut:
            room._deadhead_since = None
            if not busy and watts is not None:
                self._dismiss(key)
            return
        since = room._deadhead_since = room._deadhead_since or now
        if (now - since).total_seconds() < _C.DEADHEAD_S:
            return
        self._alert(
            key,
            "CS-317",
            "the pump runs with every valve shut",
            f"The pump of this room uses {watts:.0f} W, more than its {limit:g} W dead-head power, and every zone valve "
            "reads off. No shot, hold or batch uses the pump now. A pump that runs against shut valves heats up and "
            "can be damaged. The controller does not switch it off. CAUTION: Check the pump now. Stop it, or open "
            f"the valve that it should feed.\n\nSensor: {entity}",
            room=room,
            entity_id=entity,
        )

    def _tank_estimate_filled(self, room, at=None):
        """The tank was filled (a batch that read full, or the room's Tank filled button): the count starts again."""
        at = at or _C.datetime.now(timezone.utc).isoformat()
        if safety_ops.tank_filled(room.tank_estimate, at):
            _C.log(f"[{room.slug}] estimated tank level: filled at {at[:16]}, the count starts again")
            self._save_state()

    def _watch_tank_estimate(self, room):
        """With no tank level mapped and a Tank size above 0: publish the level estimated from the litres the shots
        used since the tank was last filled, on the room's tank_level sensor (source estimate). Never holds a shot."""
        size = self._num(f"number.crop_steering_{room.prefix}tank_size_l", 0)
        if not size or size <= 0:
            return
        pressed = _C.ha_get(f"button.crop_steering_{room.prefix}tank_filled")[0]
        if pressed not in (None, "", "unknown", "unavailable"):
            self._tank_estimate_filled(room, pressed)
        estimate = room.tank_estimate
        pct, left = safety_ops.tank_percent(estimate, size)
        low = self._num(f"number.crop_steering_{room.prefix}tank_estimate_low_pct", safety_ops.TANK_LOW_DEFAULT)
        _C.ha_set(
            f"sensor.crop_steering_{room.prefix}tank_level",
            pct if pct is not None else "unknown",
            {
                "unit_of_measurement": "%",
                "friendly_name": "Tank level",
                "source": "estimate",
                "litres_left": left,
                "size_l": size,
                "used_l": round(float(estimate.get("used_l") or 0.0), 1),
                "filled_at": estimate.get("filled_at"),
                "low_alert_pct": low,
                "holds_shots": False,
                "engine": _C.PRODUCT,
            },
        )
        key = f"tank_estimate_{room.slug}"
        if pct is not None and pct <= low:
            self._alert(
                key,
                "CS-905",
                "the estimated tank level is low",
                f"From the water that the shots used since the tank was filled, the tank of this room has about "
                f"{left:.0f} L left ({pct:.0f}% of {size:g} L). This is an estimate from the dripper flow settings, "
                "not a measurement, so the shots continue. Refill the tank, then press Tank filled.",
                room=room,
            )
        else:
            self._dismiss(key)

    def _max_run_switch(self, room):
        """-> (state, resets) of the room's max-run latch switch: its state as read, None when it can't be
        read (absent, as on an integration from before the latch), and how many times its Repairs card was fixed."""
        state, attributes, _ = _C.ha_get(f"switch.crop_steering_{room.prefix}max_run_latch")
        resets = (attributes or {}).get("resets")
        return state, resets if type(resets) is int else 0

    def _count_capped(self, room, zone, capped):
        """After a shot: count it into the zone's run of shots cut to the room's maximum shot length, and latch
        the zone at MAX_RUN_IN_A_ROW while the room's max-run latch switch reads ON. The integration's CS-312
        card reports the run either way, from the heartbeat (_max_run_report)."""
        st = room.state[zone]
        st["capped_in_a_row"] = int(st.get("capped_in_a_row") or 0) + 1 if capped else 0
        if st["capped_in_a_row"] < _C.MAX_RUN_IN_A_ROW or st.get("max_run_latch"):
            return
        state, resets = self._max_run_switch(room)
        if str(state).lower() not in _C.ON_STATES:
            _C.log(f"[{room.slug}] Z{zone} {st['capped_in_a_row']} shots in a row cut to the longest allowed shot "
                "(CS-312); the max-run latch is off, so it keeps watering")
            return
        st["max_run_latch"] = {"since": _C.datetime.now().isoformat(), "resets": resets}
        self._save_state()
        _C.log(f"[{room.slug}] Z{zone} max-run latch: {st['capped_in_a_row']} shots in a row cut to the longest "
            "allowed shot; no more water until its Repairs card (CS-312) is fixed")

    def _max_run_hold(self, room, zone):
        """The hold of a latched zone, or None. Released once its Repairs card is fixed (the switch's `resets`
        moved) or the switch reads OFF; a switch that can't be read keeps it held."""
        st = room.state.get(zone) or {}
        latch = st.get("max_run_latch")
        if not latch:
            return None
        state, resets = self._max_run_switch(room)
        off = str(state).lower() == "off"
        if off or (state not in (None, "unknown", "unavailable", "") and resets != latch["resets"]):
            st["max_run_latch"], st["capped_in_a_row"] = None, 0
            self._save_state()
            _C.log(f"[{room.slug}] Z{zone} max-run latch released: " + ("switched off" if off else "reset in Repairs"))
            return None
        return (
            f"max-run latch: {_C.MAX_RUN_IN_A_ROW} shots in a row cut to the longest allowed shot; "
            "fix its Repairs card (CS-312) to water again"
        )

    def _max_run_report(self, room):
        """The heartbeat's `max_run`: each zone in a run of MAX_RUN_IN_A_ROW or more cut shots, or latched, with the
        `resets` it was latched at (the integration's card leaves a zone off once the switch has moved past it)."""
        report = {}
        for zone, st in (getattr(room, "state", None) or {}).items():
            latch, capped = st.get("max_run_latch"), int(st.get("capped_in_a_row") or 0)
            if latch:
                report[str(zone)] = {"capped": capped, "latched": True, "resets": latch["resets"]}
            elif capped >= _C.MAX_RUN_IN_A_ROW:
                report[str(zone)] = {"capped": capped, "latched": False}
        return report

    def _alert_shot_cut(self, room, zone, raw_dur, max_dur):
        """CS-306: a shot planned longer than the room's longest shot runs cut to it (guards.SIZED "max_shot")."""
        self._alert(
            f"durcap_{room.slug}_z{zone}",
            "CS-306",
            "shot cut to the safety limit",
            f"The planned shot was {int(raw_dur)} s, more than the {int(max_dur)} s limit of the "
            f"room. The shot runs for {int(max_dur)} s and gives less water than planned. Check the "
            "substrate volume and the dripper flow of this zone. If they are correct, increase the "
            "maximum shot length.",
            room=room,
            zone=zone,
        )

    def _alert_daily_cap(self, room, zone, st, blind, detail):
        """CS-205. A zone with a working probe still gets its rescue shots past its daily limit; a zone
        without one gets nothing more, because its copied and timed shots all count against it."""
        self._alert(
            f"block_{room.slug}_z{zone}",
            "CS-205",
            "daily water limit reached",
            (
                "This zone got its daily water limit. It has no usable moisture reading, so each of "
                "its shots is a copied or a timed shot, and no shot is exempt. The zone gets no more "
                "water until the next lights-on, including the rescue shot. Check its probe. The "
                "moisture alert of this zone tells what is wrong."
                if blind
                else "This zone got its daily water limit. The maintenance shots and the EC shots "
                "stop until the next lights-on. The ramp, the rescue shot, the watchdog shot and "
                "the high-EC flushes continue."
            )
            + f"\n\nDetail ({st['phase']}): {detail}",
            room=room,
            zone=zone,
        )

    def _settings_hold(self, room, zone):
        """Why the zone waits for its settings, or None. First, every shot kind: a setting this pass could not
        read, missing for fewer than SETTINGS_WAIT_PASSES passes, is still loading. Then a setting that sizes
        this zone's water (WATER_SIZING) not read once since the controller started holds this zone, its
        rescues included. Any other missing setting runs on its last value read, else its built-in value."""
        seen = self.__dict__.setdefault("_settings_seen", {})
        unread = []
        for suffix in _C.WATER_SIZING:
            if _C.parameter_override(getattr(room, "strategy_snapshot", None), zone, suffix) is not None:
                continue
            self._zone_num(room, zone, suffix, None)  # a read is remembered; a miss is noted for CS-402
            per = f"number.crop_steering_{room.prefix}zone_{zone}_{suffix}"
            glob = f"number.crop_steering_{room.prefix}{suffix}"
            if per in getattr(room, "_settings_missing", ()) and per not in seen:
                unread.append(per)  # the zone's own number reads no number: never the room's value instead
            elif per not in seen and glob not in seen:
                unread.append(glob)
        waiting = sorted(
            e for e in getattr(room, "_settings_missing", ())
            if self._defaulted.get(e, 0) < _C.SETTINGS_WAIT_PASSES
        )
        if waiting:
            more = f" and {len(waiting) - 2} more" if len(waiting) > 2 else ""
            return f"waiting for its settings to load ({', '.join(waiting[:2])}{more})"
        if unread:
            return (f"not watering: {', '.join(unread)} not read since the controller started, and it sizes "
                    "this zone's water (CS-402)")
        return None

    def _check_defaulted_setpoints(self):
        """Turn the per-loop 'setpoint entity missing' set into a rate-limited alert once an
        entity has been missing for >=3 consecutive loops (ignores one-off read blips). Clears
        automatically when the entity reappears."""
        cur = self._defaulted_this_loop
        for eid in list(self._defaulted):
            if eid not in cur:
                del self._defaulted[eid]
        for eid in cur:
            self._defaulted[eid] = self._defaulted.get(eid, 0) + 1
        persistent = sorted(e for e, n in self._defaulted.items() if n >= 3)
        self._n_defaulted = len(persistent)
        if persistent:
            # Name the ones that size how much water a zone gets, when they are among them.
            key = [what for part, what in (("substrate_volume", "the substrate volume"),
                                           ("plant_count", "the plant count"),
                                           ("drippers_per_plant", "the drippers per plant"),
                                           ("dripper_flow_rate", "the dripper flow"),
                                           ("max_daily_volume", "the daily water limit"))
                   if any(e.endswith(part) for e in persistent)]
            self._alert(
                "defaulted_setpoints",
                "CS-402",
                "settings missing, the controller uses built-in values",
                "The controller cannot read these settings in Home Assistant. It uses the last value that "
                "it read since it started, else, for a zone's own setting, the room's value, else its built-in value"
                + (f". {' and '.join(key).capitalize()} set the water of a zone. A zone that has not read "
                   "one of them since the controller started gets no shots, including rescue shots, until "
                   "the setting is back"
                   if key else ". Make sure that these values are correct for this room")
                + ". Reload the integration. If Repairs lists settings at unexpected entity IDs, do the "
                "steps of CS-605.\n\n"
                + "\n".join(persistent[:20]),
            )

    def _check_holds(self):
        """Name every hold (hold_entities) that Home Assistant answers it does not have (404), from the start,
        before anything is watered and whatever the kill switches say: each one holds every shot of every room
        (_blocked). One CS-210 card names them all. run() calls this at start and then each loop until every
        hold answered and exists, and the card is down (one a previous run left goes too); never with no hold
        set up."""
        answers = {entity: _C.ha_get_status(entity)[0] for entity in self.hold_entities}
        missing = [entity for entity, status in answers.items() if status == 404]
        if missing:
            one = len(missing) == 1
            if self._alert(
                "holds_missing",
                "CS-210",
                f"{'hold entity' if one else f'{len(missing)} hold entities'} not in Home Assistant, no shots",
                f"The app's hold entities option names {'an entity' if one else 'entities'} that Home Assistant "
                f"does not have. A hold that does not exist stops every shot in every room, as a hold that is on "
                f"does. For {'it' if one else 'each one'}: remove it from the app's hold entities, or create it "
                "in Home Assistant. This card goes once each one exists. If you remove them from the option "
                "instead, dismiss this card."
                f"\n\nNot in Home Assistant: {', '.join(missing)}",
            ):
                self._holds_card = True
        elif None not in answers.values():  # every hold answered, and each one exists
            if _C.ha_call("persistent_notification", "dismiss", notification_id="f2_holds_missing"):
                self._holds_card = False
            self._alerted.pop("holds_missing", None)
            self._alert_codes.pop("holds_missing", None)
