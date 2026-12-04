"""Per-pass Home Assistant state snapshot cache for f2_control.

One ``GET /api/states`` at the start of ``Controller.loop_once()`` seeds a
``StatePassCache`` for the duration of the evaluation pass, eliminating
hundreds to thousands of sequential per-entity ``GET /api/states/<entity>``
HTTP round-trips while preserving strict read-your-writes consistency:

- Every ``ha_set()`` and ``ha_call()`` immediately invalidates the affected
  entity (or entities), so post-write readbacks always hit Home Assistant live.
- Any active shot clears the cache before opening actuators so mid-shot
  kill-switch, hold, and probe checks read live state.
- Auth-recovery probes (``_GATE._probe``) always bypass the cache.
"""

from __future__ import annotations

from contextlib import contextmanager
import threading


class HAState(tuple):
    """What ha_get returns: (state, attributes, last_updated), unpacked exactly as it always was, plus
    `last_changed`: when the state VALUE last changed, as Home Assistant reports it (None if unknown).
    `last_reported`: when the entity last reported, changed or not (Home Assistant 2024.3+; None if unknown).
    `served_at` (ha_get_status only): Home Assistant's own time of the answer, from its Date header."""

    served_at = None

    def __new__(cls, state=None, attributes=None, last_updated=None, last_changed=None, last_reported=None):
        obj = super().__new__(cls, (state, {} if attributes is None else attributes, last_updated))
        obj.last_changed = last_changed
        obj.last_reported = last_reported
        return obj


def parse_ha_state(row, served_at=None):
    """Convert one Home Assistant /api/states JSON object into an HAState."""
    if not isinstance(row, dict):
        return HAState()
    found = HAState(
        row.get("state"),
        row.get("attributes") if isinstance(row.get("attributes"), dict) else {},
        row.get("last_updated"),
        row.get("last_changed"),
        row.get("last_reported"),
    )
    if served_at is not None:
        found.served_at = served_at
    return found


class StatePassCache:
    """Thread-safe snapshot of Home Assistant entity states for a single loop pass."""

    def __init__(self, raw_states, served_at=None, complete=True):
        self._lock = threading.RLock()
        self._states = {}
        self._dirty = set()
        self._suspended = False
        self.served_at = served_at
        self.complete = bool(complete)
        self.raw_states = list(raw_states) if raw_states else []
        self.hits = 0
        self.misses = 0
        self.invalidations = 0
        for row in self.raw_states:
            if not isinstance(row, dict):
                continue
            eid = row.get("entity_id")
            if isinstance(eid, str) and eid:
                self._states[eid] = parse_ha_state(row, served_at=served_at)

    def get(self, entity):
        """Return (hit, http_status, HAState).

        On cache hit: (True, 200, HAState) or (True, 404, HAState()) when the
        snapshot was complete and the entity was absent.
        On cache miss (suspended, invalidated, or incomplete snapshot): (False, None, None).
        """
        if not entity:
            return False, None, None
        with self._lock:
            if self._suspended or entity in self._dirty:
                self.misses += 1
                return False, None, None
            found = self._states.get(entity)
            if found is not None:
                self.hits += 1
                return True, 200, found
            if self.complete:
                self.hits += 1
                empty = HAState()
                empty.served_at = self.served_at
                return True, 404, empty
            self.misses += 1
            return False, None, None

    def put(self, entity, state):
        """Record a freshly fetched state unless the pass cache has been suspended or the
        entity was invalidated during this pass (keeps post-write polling reads live)."""
        if not entity:
            return
        with self._lock:
            if self._suspended or entity in self._dirty:
                return
            self._states[entity] = state

    def invalidate(self, entity_id):
        """Invalidate one entity id or an iterable of entity ids."""
        if not entity_id:
            return
        ids = [entity_id] if isinstance(entity_id, str) else list(entity_id)
        with self._lock:
            for eid in ids:
                if isinstance(eid, str) and eid:
                    self._states.pop(eid, None)
                    self._dirty.add(eid)
                    self.invalidations += 1

    def invalidate_all(self):
        """Drop all cached entries and suspend caching for the remainder of the pass
        so subsequent reads always hit Home Assistant live and never repopulate stale state."""
        with self._lock:
            self._states.clear()
            self._dirty.clear()
            self.complete = False
            self._suspended = True
            self.invalidations += 1


_LOCK = threading.RLock()
_ACTIVE = None


def get_active():
    """Return the active StatePassCache for the current pass, or None."""
    with _LOCK:
        return _ACTIVE


def invalidate(entity_id):
    """Invalidate entity_id(s) in the currently active pass cache, if any."""
    with _LOCK:
        cache = _ACTIVE
    if cache is not None:
        cache.invalidate(entity_id)


def clear_active():
    """Invalidate all cached entries in the active pass cache (e.g. before a shot)."""
    with _LOCK:
        cache = _ACTIVE
    if cache is not None:
        cache.invalidate_all()


@contextmanager
def open_pass(raw_states, served_at=None, complete=True):
    """Activate a StatePassCache for the scope of one evaluation pass."""
    global _ACTIVE
    cache = StatePassCache(raw_states, served_at=served_at, complete=complete)
    with _LOCK:
        prev = _ACTIVE
        _ACTIVE = cache
    try:
        yield cache
    finally:
        with _LOCK:
            _ACTIVE = prev
