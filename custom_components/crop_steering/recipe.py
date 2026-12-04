"""Named-stage recipes for Crop Steering.

A recipe is a small data table (growth stage -> the handful of setpoints that
change by stage). Applying a stage writes that row into the EXISTING per-zone
`number.crop_steering_*` entities the engine already reads — no new per-stage
entities, no engine change. The recipe is stored server-side, per room, via the
HA Store helper, so it survives a restart and an add-on rebuild.

`build_targets` is pure (no HA) so the entity-id / value mapping is unit-tested
offline; `RecipeManager` is the thin IO shell around the Store + service calls.
"""

from __future__ import annotations

import copy
import logging

from .const import (
    DOMAIN,
    CONF_NUM_ZONES,
    RECIPE_PARAMS,
    RECIPE_STAGES,
    RECIPE_STORAGE_VERSION,
    DEFAULT_RECIPE,
)
from .room import room_prefix

try:  # pragma: no cover - guarded so build_targets imports without HA installed
    from homeassistant.helpers.storage import Store
except ImportError:  # pragma: no cover
    Store = None  # type: ignore

_LOGGER = logging.getLogger(__name__)


def validate_recipe(recipe) -> dict:
    """Validate a recipe payload strictly: only known RECIPE_STAGES, only known RECIPE_PARAMS,
    and only finite numeric values (prevents cross-room or safety-parameter overwrites).
    """
    import math

    if not isinstance(recipe, dict):
        raise ValueError("Recipe must be a JSON object")
    raw_stages = recipe.get("stages")
    if not isinstance(raw_stages, dict):
        raise ValueError("Recipe must contain a 'stages' object")
    allowed_params = set(RECIPE_PARAMS)
    clean_stages = {}
    for stage, vals in raw_stages.items():
        if stage not in RECIPE_STAGES:
            raise ValueError(f"Unknown recipe stage {stage!r}")
        if not isinstance(vals, dict):
            raise ValueError(f"Recipe stage {stage!r} must be an object")
        clean_vals = {}
        for param, val in vals.items():
            if param not in allowed_params:
                raise ValueError(
                    f"Parameter {param!r} is not an allowed recipe parameter"
                )
            if (
                isinstance(val, bool)
                or not isinstance(val, (int, float))
                or not math.isfinite(val)
            ):
                raise ValueError(
                    f"Value for {param!r} in stage {stage!r} must be a finite number"
                )
            clean_vals[param] = float(val)
        clean_stages[stage] = clean_vals
    active = recipe.get("active_stage", RECIPE_STAGES[0])
    if active not in RECIPE_STAGES:
        active = RECIPE_STAGES[0]
    cleaned = {"active_stage": active, "stages": clean_stages}
    if (
        "version" in recipe
        and isinstance(recipe["version"], int)
        and not isinstance(recipe["version"], bool)
    ):
        cleaned["version"] = recipe["version"]
    return cleaned


def build_targets(stage, recipe, num_zones, prefix=""):
    """Pure: (entity_id, value) pairs to write for `stage`.

    Each recipe param is written to its global entity AND each per-zone copy;
    the caller skips any that don't exist on this install. Engine reads per-zone
    first, global as the template default — writing both keeps them consistent.
    """
    targets = []
    allowed_params = set(RECIPE_PARAMS)
    stage_vals = (recipe.get("stages") or {}).get(stage, {})
    for param, val in stage_vals.items():
        if param not in allowed_params:
            continue
        targets.append((f"number.{DOMAIN}_{prefix}{param}", val))
        for n in range(1, int(num_zones) + 1):
            targets.append((f"number.{DOMAIN}_{prefix}zone_{n}_{param}", val))
    return targets


class RecipeManager:
    """Per-room recipe: load/seed/save via Store, apply a stage to the numbers."""

    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.recipe = copy.deepcopy(DEFAULT_RECIPE)
        self._store = (
            Store(hass, RECIPE_STORAGE_VERSION, f"{DOMAIN}_recipes_{entry.entry_id}")
            if Store is not None
            else None
        )

    async def async_init(self):
        """Load the stored recipe, or seed the default on first run."""
        if self._store is not None:
            data = await self._store.async_load()
            if data:
                self.recipe = data
            else:
                await self._store.async_save(self.recipe)
        return self

    @property
    def active_stage(self):
        stage = self.recipe.get("active_stage", RECIPE_STAGES[0])
        return stage if stage in RECIPE_STAGES else RECIPE_STAGES[0]

    async def async_save(self, recipe):
        """Replace the whole recipe table (dashboard authoring) after strict schema validation."""
        self.recipe = validate_recipe(recipe)
        if self._store is not None:
            await self._store.async_save(self.recipe)

    async def async_apply(self, stage=None):
        """Write `stage`'s setpoints into the number entities. Returns count written.

        Operator-initiated only; every value is still clamped by each number
        entity's min/max, and the kill switch independently gates actuation.
        The stage's moisture levels are judged as one set against each zone's
        ladder (ladder.py): a stage that would break the order writes nothing.
        """
        from .ladder import refusal
        from .number import async_set_numbers, read_ladder

        stage = stage or self.active_stage
        if stage not in RECIPE_STAGES:
            _LOGGER.warning("crop_steering: unknown recipe stage %s", stage)
            return 0
        num_zones = self.hass.data[DOMAIN][self.entry.entry_id].get(CONF_NUM_ZONES, 1)
        stage_vals = (self.recipe.get("stages") or {}).get(stage, {})
        for zone in (None, *range(1, int(num_zones) + 1)):
            current = read_ladder(self.hass, self.entry, zone)
            moves = {k: float(v) for k, v in stage_vals.items() if k in current}
            why = refusal(current, moves)
            if why:
                from homeassistant.exceptions import ServiceValidationError

                where = "the room" if zone is None else f"zone {zone}"
                raise ServiceValidationError(
                    f"Stage '{stage}' not applied: in {where}, {why}."
                )
        targets = build_targets(stage, self.recipe, num_zones, room_prefix(self.entry))
        applied, failed = await async_set_numbers(
            self.hass,
            [  # not every param has a per-zone copy on every install
                (eid, float(val))
                for eid, val in targets
                if self.hass.states.get(eid) is not None
            ],
        )
        for eid, err in failed:
            _LOGGER.warning("crop_steering: recipe apply failed for %s: %s", eid, err)
        if failed:
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                f"Stage '{stage}' only partly applied: {applied} setpoint(s) were "
                "written and stay as written; failed: "
                + ", ".join(f"{eid} ({err})" for eid, err in failed)
                + ". The active stage is unchanged."
            )
        self.recipe["active_stage"] = stage
        if self._store is not None:
            await self._store.async_save(self.recipe)
        _LOGGER.info(
            "crop_steering: applied recipe stage '%s' to %d entities", stage, applied
        )
        return applied


def get_manager(hass, entry):
    """Fetch the RecipeManager for this entry, if set up."""
    return hass.data.get(DOMAIN, {}).get("_recipe", {}).get(entry.entry_id)
