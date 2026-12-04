"""The room's setpoint change log: which setting moved, from what to what, when, and who moved it.

Every write to one of this room's numbers is appended here (number.py), one Home Assistant store
per room. It is append-only: nothing edits or removes a row, and only the oldest fall off past
MAX_CHANGES. A room that has never written one (a fresh install, or one updated from a version
without the log) reads as an empty log; nothing is written until a setting moves.

Who: Home Assistant sees only the controller app's token, so the controller names the writer of
each of its writes first, with the `crop_steering_setpoint_write` event (the learner, the AI brain,
or the brain's safety put-back). A brain write also names the AI ledger row it carries out
(`ledger_id`), which its target.changed carries in correlation.ledger_id: that row's ai.outcome finds
the change by it (changes.py). A claim names one write: that write consumes it, and the controller
takes it back (`crop_steering_setpoint_claim_cancel`) when its write did not land. A write it has not
named is the operator's when a signed-in person made it, and Home Assistant's own (an automation or a
script) otherwise.

Switches and selects (toggle()): a zone's enable switch, the room's kill switch, and the growth stage,
P2 mode and watering-by selects journal target.changed with who moved them, from the state change
itself: a signed-in person is manual with their user id, the controller app (a system user) the
engine, and nothing else the system. Only the journal: the log keeps numbers. A write a caller
journals itself (`quiet`) is not journaled again.
"""

from __future__ import annotations

import asyncio
import re
import time
from copy import deepcopy

from .const import DOMAIN
from .journal_api import note
from .room import default_gate, room_gate, room_prefix

MAX_CHANGES = 2000
CLAIM_EVENT = f"{DOMAIN}_setpoint_write"
CANCEL_EVENT = f"{DOMAIN}_setpoint_claim_cancel"
# A named write lands within seconds; a claim older than this names nothing.
CLAIM_S = 120
CONTROLLER_WRITERS = ("learner", "brain", "safety")
SERVICE = "setpoint_log_get"
# The log's `who` -> the journal's source.actor.
ACTORS = {
    "operator": "manual",
    "home_assistant": "automation",
    "learner": "learner",
    "brain": "ai",
    "safety": "safety",
}
# A zone's switch or select journaled by toggle(): its name after the room prefix -> its key.
ZONE_TOGGLES = re.compile(r"zone_(\d+)_(enabled|p2_mode|irrigation_mode)")
UNREAD = ("unknown", "unavailable")


class SetpointLog:
    def __init__(self, hass, entry, store=None):
        self.hass, self.entry = hass, entry
        self.prefix = room_prefix(entry)
        self.room_id = "room:" + self.prefix
        self._store = store
        self._lock = asyncio.Lock()
        # entity_id -> (value, who, monotonic seconds, expires or None, reason or None, expected or None,
        # claim_id or None: a controller from before CTL-035 sends none, ledger_id or None)
        self._claims = {}
        self._reasons = (
            {}
        )  # entity_id -> (reason, expected) the last named write gave, for record()
        # entity_id -> the AI ledger row the last named write gave, for record()
        self._ledger_ids = {}
        self.changes = []
        self.error = None
        # ids of the contexts whose writes a caller journals itself, with their readback
        # (presets.write_numbers); a write in any other context is journaled here as always
        self.quiet = set()

    async def async_init(self):
        try:
            if self._store is None:
                from homeassistant.helpers.storage import Store

                self._store = Store(
                    self.hass, 1, f"{DOMAIN}.setpoint_log.{self.entry.entry_id}"
                )
            value = await self._store.async_load()
            if value is not None:
                if not isinstance(value, dict) or not isinstance(
                    value.get("changes"), list
                ):
                    raise ValueError("Invalid stored setpoint change log")
                self.changes = [
                    row for row in value["changes"] if isinstance(row, dict)
                ]
        except Exception as error:
            self.error = f"Stored setpoint change log could not be loaded; it has not been overwritten: {error}"

    def claim(self, data):
        """The controller is about to write `entity_id` = `value`, as `who`."""
        try:
            entity_id, value, who = data["entity_id"], float(data["value"]), data["who"]
        except (KeyError, TypeError, ValueError):
            return
        if isinstance(entity_id, str) and who in CONTROLLER_WRITERS:
            # `expires`: a brain write that is an overlay going back by itself then (overlays.py).
            expires = data.get("expires")
            # `reason`: why the controller moved it, in words (an AI assistant change says why).
            # `reason` and `expected`: why the controller moved it and the result it expects, in words (an AI
            # assistant power's write names both; the next night's scorecard compares the result).
            reason, expected = (
                text[:200] if isinstance(text, str) and text else None
                for text in (data.get("reason"), data.get("expected"))
            )
            self._claims[entity_id] = (
                value,
                who,
                time.monotonic(),
                expires,
                reason,
                expected,
                data.get("claim_id"),
                str(data["ledger_id"]) if data.get("ledger_id") is not None else None,
            )

    def cancel(self, data):
        """The controller's write did not land: drop its claim, when it is still the one named."""
        try:
            claim = self._claims.get(data["entity_id"])
            same = (
                claim is not None
                and claim[6] is not None
                and claim[6] == data.get("claim_id")
                and claim[1] == data.get("who")
                and abs(claim[0] - float(data["value"])) < 1e-6
            )
        except (KeyError, TypeError, ValueError):
            return
        if same:
            del self._claims[data["entity_id"]]

    async def _who_with_meta(self, entity_id, value, context):
        """Return (who, expires, reason, expected, ledger_id) atomically without racing on instance dicts."""
        claim = self._claims.pop(entity_id, None)
        if (
            claim is not None
            and abs(claim[0] - float(value)) < 1e-6
            and time.monotonic() - claim[2] <= CLAIM_S
        ):
            return claim[1], claim[3], claim[4], claim[5], claim[7]
        user_id = getattr(context, "user_id", None)
        user = await self.hass.auth.async_get_user(user_id) if user_id else None
        return (
            (
                "operator"
                if user is not None and not user.system_generated
                else "home_assistant"
            ),
            None,
            None,
            None,
            None,
        )

    async def who(self, entity_id, value, context):
        """-> (who, the expiry the controller named with its write, or None)."""
        who, expires, reason, expected, ledger_id = await self._who_with_meta(
            entity_id, value, context
        )
        if reason or expected:
            self._reasons[entity_id] = (reason, expected)
        if ledger_id:
            self._ledger_ids[entity_id] = ledger_id
        return who, expires

    async def record(self, entity_id, field, zone, old, new, context):
        """Append one change -> (who, expires) as who(). A log that could not be loaded is never overwritten."""
        from homeassistant.util import dt as dt_util

        who, expires, reason, expected, ledger_id = await self._who_with_meta(
            entity_id, new, context
        )
        if self.error is not None or old == new:
            return who, expires
        row = {
            "at": dt_util.utcnow().isoformat(timespec="seconds"),
            "entity_id": entity_id,
            "field": field,
            "zone": zone,
            "old": old,
            "new": new,
            "who": who,
        }
        if reason:  # only a write the controller named with a reason carries one
            row["reason"] = reason
        if expected:
            row["expected"] = expected
        async with self._lock:
            self.changes.append(row)
            del self.changes[:-MAX_CHANGES]
            await self._store.async_save({"changes": self.changes})
        if getattr(context, "id", None) in self.quiet:
            return who, expires
        note(
            self.hass,
            self.room_id,
            "target.changed",
            zone=zone,
            actor=ACTORS.get(who, "system"),
            user_id=getattr(context, "user_id", None) if who == "operator" else None,
            data={
                "key": field,
                "scope": "room" if zone is None else f"zone:{zone}",
                # A brain write that runs out by itself is an AI overlay (overlays.py).
                "layer": "overlay" if who == "brain" and expires else "base",
                "old": old,
                "new": new,
                "expires": expires,
                "reason": reason,
                "expected": expected,
                "entity_id": entity_id,
            },
            **({"correlation": {"ledger_id": ledger_id}} if ledger_id else {}),
        )
        return who, expires

    def _toggle_key(self, entity_id):
        """-> (key, zone or None) of a switch or select toggle() journals, else None."""
        domain, _, name = entity_id.partition(".")
        own = f"{DOMAIN}_{self.prefix}"
        if domain in ("switch", "select") and name.startswith(own):
            rest = name[len(own) :]
            zone = ZONE_TOGGLES.fullmatch(rest)
            if zone is not None and (domain == "switch") == (zone[2] == "enabled"):
                return zone[2], int(zone[1])
            if domain == "select" and rest == "growth_stage":
                return "growth_stage", None
        if domain in ("switch", "input_boolean") and entity_id in (
            default_gate(self.prefix),
            room_gate(self.hass, self.prefix),
        ):
            return "engine_enabled", None
        return None

    def toggle(self, entity_id, old_state, new_state, context):
        """A state change of one of the room's journaled switches and selects -> what journal_toggle()
        records, or None. Synchronous, so a caller's `quiet` context is still marked."""
        if old_state is None or new_state is None or old_state.state == new_state.state:
            return None
        if new_state.state in UNREAD or getattr(context, "id", None) in self.quiet:
            return None
        found = self._toggle_key(entity_id)
        if found is None:
            return None
        # A pick from a value that read nothing has no old value to put back.
        old = None if old_state.state in UNREAD else old_state.state
        return {
            "entity_id": entity_id,
            "key": found[0],
            "zone": found[1],
            "old": old,
            "new": new_state.state,
        }

    async def journal_toggle(self, change, context):
        """target.changed for a toggle(): a signed-in person is manual, with their user id."""
        user_id = getattr(context, "user_id", None)
        user = await self.hass.auth.async_get_user(user_id) if user_id else None
        person = user is not None and not user.system_generated
        zone = change["zone"]
        note(
            self.hass,
            self.room_id,
            "target.changed",
            zone=zone,
            actor="manual" if person else "engine" if user is not None else "system",
            user_id=user_id if person else None,
            data={
                "key": change["key"],
                "scope": "room" if zone is None else f"zone:{zone}",
                "layer": "base",
                "old": change["old"],
                "new": change["new"],
                "entity_id": change["entity_id"],
            },
        )

    def response(self):
        return {
            "schema_version": 1,
            "room_id": self.room_id,
            "changes": deepcopy(self.changes),
            "error": self.error,
            "max_changes": MAX_CHANGES,
        }


def log_for(hass, entry_id):
    return hass.data.get(DOMAIN, {}).get("_setpoint_log", {}).get(entry_id)


async def async_setup_setpoint_log(hass, entry):
    import voluptuous as vol
    from homeassistant.const import EVENT_STATE_CHANGED
    from homeassistant.core import SupportsResponse, callback
    from homeassistant.exceptions import HomeAssistantError

    from .api_v2 import fields, wrap

    log = SetpointLog(hass, entry)
    await log.async_init()
    logs = hass.data.setdefault(DOMAIN, {}).setdefault("_setpoint_log", {})
    logs[entry.entry_id] = log

    @callback
    def claimed(event):
        log.claim(event.data)

    @callback
    def cancelled(event):
        log.cancel(event.data)

    entry.async_on_unload(hass.bus.async_listen(CLAIM_EVENT, claimed))
    entry.async_on_unload(hass.bus.async_listen(CANCEL_EVENT, cancelled))

    from .const import MAX_ZONES

    @callback
    def changed(event):
        data = event.data
        change = log.toggle(
            data["entity_id"],
            data.get("old_state"),
            data.get("new_state"),
            event.context,
        )
        if change is not None:
            hass.async_create_task(log.journal_toggle(change, event.context))

    try:
        from homeassistant.helpers.event import async_track_state_change_event
    except ImportError:
        async_track_state_change_event = None

    if callable(async_track_state_change_event):
        tracked = {
            f"select.{DOMAIN}_{log.prefix}growth_stage",
            default_gate(log.prefix),
            room_gate(hass, log.prefix),
        }
        if not log.prefix:
            tracked.add("input_boolean.f2_control_enabled")
        for z in range(1, MAX_ZONES + 1):
            tracked.add(f"switch.{DOMAIN}_{log.prefix}zone_{z}_enabled")
            tracked.add(f"select.{DOMAIN}_{log.prefix}zone_{z}_p2_mode")
            tracked.add(f"select.{DOMAIN}_{log.prefix}zone_{z}_irrigation_mode")
        entry.async_on_unload(
            async_track_state_change_event(hass, sorted(tracked), changed)
        )
    else:
        entry.async_on_unload(hass.bus.async_listen(EVENT_STATE_CHANGED, changed))

    async def handle(call):
        # Reading only: anyone who may look at the room may read who changed what.
        matches = [
            item for item in logs.values() if item.room_id == call.data["room_id"]
        ]
        if len(matches) != 1:
            raise HomeAssistantError("Setpoint change log room is unknown or ambiguous")
        return matches[0].response()

    has_service = getattr(hass.services, "has_service", None)
    if not (callable(has_service) and has_service(DOMAIN, SERVICE)):
        hass.services.async_register(
            DOMAIN,
            SERVICE,
            wrap(handle),
            schema=vol.Schema(fields({vol.Required("room_id"): str})),
            supports_response=SupportsResponse.ONLY,
        )


async def async_unload_setpoint_log(hass, entry):
    logs = hass.data.get(DOMAIN, {}).get("_setpoint_log", {})
    logs.pop(entry.entry_id, None)
    if not logs:
        hass.services.async_remove(DOMAIN, SERVICE)
