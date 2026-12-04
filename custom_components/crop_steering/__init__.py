"""The Crop Steering System integration."""

from __future__ import annotations

import logging
import re

from typing import Any

try:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.const import Platform
    from homeassistant.core import HomeAssistant, callback
    from homeassistant.exceptions import ConfigEntryNotReady
    from homeassistant.helpers import config_validation as cv
except ImportError:  # pragma: no cover - enables non-HA unit tests
    ConfigEntry = Any  # type: ignore
    HomeAssistant = Any  # type: ignore
    ConfigEntryNotReady = Exception  # type: ignore
    cv = None  # type: ignore

    def callback(func):  # type: ignore
        return func

    class Platform:  # type: ignore
        SENSOR = "sensor"
        SWITCH = "switch"
        SELECT = "select"
        NUMBER = "number"
        BUTTON = "button"
        BINARY_SENSOR = "binary_sensor"


from .const import DEPRECATED, DOMAIN

# Set up from the UI only: nothing is read from configuration.yaml. Saying so is what hassfest asks
# of an integration with async_setup, and Home Assistant then tells anyone who writes a
# `crop_steering:` block that it is ignored, instead of ignoring it without a word.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN) if cv else None

try:
    from .services import async_setup_services, async_unload_services
except ImportError:  # pragma: no cover - enables non-HA unit tests

    async def async_setup_services(_hass: HomeAssistant) -> None:
        return None

    async def async_unload_services(_hass: HomeAssistant) -> None:
        return None


_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.BUTTON,
    Platform.BINARY_SENSOR,
]

# Entities earlier versions created that nothing reads or sets any more, by platform and key. A key
# starting "zone_" stands for every zone's copy (zone_3_group is "zone_group"). Setup removes them
# from the entity registry; left there, each would sit in Settings as unavailable for good.
_RETIRED = {
    "button": {"zone_trigger_shot"},
    "number": {
        "steering_intent",
        "climate_grow_day_offset",
        "veg_p0_dryback_drop_pct",
        "gen_p0_dryback_drop_pct",
        "blocked_dripper_max_shots",
        "p0_minimum_wait_time",
        "p1_maximum_shot_size",
        "p3_veg_last_irrigation",
        "p3_gen_last_irrigation",
        "ec_target_flush",
        "zone_p0_minimum_wait_time",
        "zone_p1_maximum_shot_size",
        "zone_p3_veg_last_irrigation",
        "zone_p3_gen_last_irrigation",
        "zone_ec_target_flush",
        "zone_p2_ec_high_threshold",
        "zone_p2_ec_low_threshold",
        "zone_ec_target_veg_p3",
        "zone_ec_target_gen_p3",
        "zone_shot_size_multiplier",
    },
    "select": {
        "crop_type",
        "steering_mode_derived",
        "zone_group",
        "zone_priority",
        "zone_crop_profile",
        "zone_phase_override",
    },
    "sensor": {"water_usage_daily", "next_irrigation_time"},
    "switch": {
        "analytics_enabled",
        "zone_dripper_protection",
        *(
            f"intelligence_{name}_enabled"
            for name in (
                "root_zone",
                "adaptive",
                "agronomic",
                "orchestrator",
                "anomaly",
                "climate_sensing",
                "climate_timeline",
                "climate_control",
                "climate_lights",
                "climate_anomaly",
                "climate_drives_intent",
                "llm_report",
            )
        ),
    },
}


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register setup responses even before a first room has been configured."""
    from .setup_api import async_setup_setup_services

    await async_setup_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Crop Steering System from a config entry."""
    _LOGGER.info("Setting up Crop Steering System")

    # Set up the integration data
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = _entry_config(entry)
    # Before the platforms register this room's entities: a room with none was set up just now.
    fresh = _is_new_room(hass, entry)

    # Who gets which alerts: one store for the whole site, set up with the first room (docs/NOTIFICATIONS.md).
    # Before the stock tanks, so the low-stock card they may raise goes to the phones that ask for it.
    try:
        from .notify_api import async_setup_notify

        await async_setup_notify(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the notify store
        _LOGGER.warning("Notifications unavailable: %s", err)

    # The event journal (spec section 4): one per site. A journal that cannot open only logs.
    try:
        from .journal_api import async_setup_journal

        await async_setup_journal(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the journal
        _LOGGER.warning("Event journal unavailable: %s", err)

    # Load this room's named-stage recipe (server-side Store) before the platforms
    # come up, so the recipe select + sensor can read it on setup.
    try:
        from .recipe import RecipeManager

        manager = RecipeManager(hass, entry)
        await manager.async_init()
        hass.data[DOMAIN].setdefault("_recipe", {})[entry.entry_id] = manager
    except Exception as err:  # pragma: no cover - never block setup on the recipe store
        _LOGGER.warning("Recipe store unavailable: %s", err)

    # Stock tanks: stored per room and drawn down per batch; the stock sensor reads them.
    try:
        from .stock_api import async_setup_stock

        await async_setup_stock(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the stock store
        _LOGGER.warning("Stock tanks unavailable: %s", err)

    # Feed-probe calibration checks: two points each, stored per room as a history.
    try:
        from .calibration import async_setup_calibration

        await async_setup_calibration(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on this store
        _LOGGER.warning("Probe calibration history unavailable: %s", err)

    # Batch-tank dosing: each room's setup and its one request, stored; the dosing_config sensor
    # publishes them for the controller app, which does every action (docs/DOSING.md).
    try:
        from .dosing_api import async_setup_dosing

        await async_setup_dosing(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the dosing store
        _LOGGER.warning("Dosing unavailable: %s", err)

    # What the dashboard shows in the room (Settings > Display): every option off until turned on.
    try:
        from .display import async_setup_display

        await async_setup_display(hass, entry)
    except (
        Exception
    ) as err:  # pragma: no cover - never block setup on the display options
        _LOGGER.warning("Display options unavailable: %s", err)

    # The site store (pumps, exclusive groups, meters): one per site, set up with the first room.
    try:
        from .site_api import async_setup_site

        await async_setup_site(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the site store
        _LOGGER.warning("Site settings unavailable: %s", err)

    # Wall, tablet and dosing dashboards from templates (G11): one store per site.
    try:
        from .dashboards import async_setup_dashboards

        await async_setup_dashboards(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the dashboards
        _LOGGER.warning("Dashboard templates unavailable: %s", err)

    # Timer programs (G7): the room's watering timers, published for the controller app.
    try:
        from .timers_api import async_setup_timers

        await async_setup_timers(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the timer store
        _LOGGER.warning("Timer programs unavailable: %s", err)

    # Tests from the dashboard: a zone's test shot.
    from .selftest import async_setup_selftest

    await async_setup_selftest(hass)

    # Ask why: the room's questions to the AI assistant, stored; the controller app answers them.
    try:
        from .brain_api import async_setup_brain

        await async_setup_brain(hass, entry)
        from .brain_prompt_api import async_setup_brain_prompt

        await async_setup_brain_prompt(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the questions
        _LOGGER.warning("Ask why unavailable: %s", err)

    _remove_retired_entities(hass, entry)
    _hide_retired_entities(hass, entry)

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _link_zone_devices(hass, entry)
    # Every number has restored its value by now: give a new zone's daily water limit its start,
    # then name each number held above its zone's limit.
    from .bounds import check_held_values, start_new_daily_limits

    # A number platform that failed to set up leaves nothing to check, never a failed room.
    numbers = hass.data[DOMAIN].get("_numbers", {}).get(entry.entry_id, {})
    start_new_daily_limits(numbers.values())
    check_held_values(hass, entry, numbers.values())
    # Once Home Assistant has started: name each deprecated entity an automation or script uses.
    from .deprecation import async_setup_deprecation

    async_setup_deprecation(hass, entry)

    # Set up services
    await async_setup_services(hass)
    from .setup_api import async_setup_setup_services
    from .strategy import async_setup_strategy
    from .setup_panel import async_setup_panel

    await async_setup_setup_services(hass)
    await async_setup_strategy(hass, entry)
    from .run_api import async_setup_runs

    await async_setup_runs(hass, entry)
    from .grow_day_store import async_setup_grow_days

    await async_setup_grow_days(hass, entry)
    from .long_history import async_setup_long_history

    await async_setup_long_history(hass, entry)
    from .setpoint_log import async_setup_setpoint_log

    await async_setup_setpoint_log(hass, entry)
    from .harvest_store import async_setup_harvests

    await async_setup_harvests(hass, entry)
    from .overlays import async_setup_overlays

    await async_setup_overlays(hass, entry)
    # The journal's history from the stores that now exist (once per room; in the background, setup never
    # waits on it).
    try:
        from .journal_api import async_backfill_room
        from .migration import note_history

        async def _backfill():
            added = await async_backfill_room(hass, entry)
            # The Upgrade report says how much history came across.
            if added and not fresh:
                await note_history(hass, entry, added)

        hass.async_create_task(_backfill())
    except Exception as err:  # pragma: no cover - never block setup on the journal
        _LOGGER.warning("Journal backfill unavailable: %s", err)
    # The upgrade to 3.18 (migration.py): the room's settings carried into the new features, and its
    # Upgrade report. Never stops the room loading.
    from .migration import async_migrate_room

    await async_migrate_room(hass, entry, fresh)
    await async_setup_panel(hass)
    # What's new: the release highlights the dashboard shows once after an update.
    try:
        from .whats_new import async_setup_whats_new

        await async_setup_whats_new(hass, entry, fresh)
    except Exception as err:  # pragma: no cover - never block setup on the highlights
        _LOGGER.warning("What's new unavailable: %s", err)

    # System status (G17): one system_health sensor for the site and system_status_get.
    try:
        from .system_status import async_setup_system_status

        async_setup_system_status(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the status
        _LOGGER.warning("System status unavailable: %s", err)

    # The second guard of a shot: OFF only, and only past the controller's own deadline.
    try:
        from .shot_backstop import async_setup_backstop

        async_setup_backstop(hass, entry)
    except Exception as err:  # pragma: no cover - never block setup on the guard
        _LOGGER.warning("Shot guard unavailable: %s", err)

    # Setup health checks -> Home Assistant Repairs (read-only diagnostics)
    from datetime import timedelta

    from homeassistant.helpers.event import async_call_later, async_track_time_interval

    from .health import run_health_check
    from .system_status import tick as system_status_tick

    @callback
    def _hc(_now=None):
        run_health_check(hass, entry)
        system_status_tick(hass, entry)

    hass.data[DOMAIN].setdefault("_hc_unsubs", {})[entry.entry_id] = [
        async_call_later(hass, 60, _hc),  # first check once the add-on has booted
        async_track_time_interval(hass, _hc, timedelta(minutes=5)),  # then periodically
    ]

    # Reload the entry when its data/options change (e.g. via the options flow) so
    # entities pick up the new config without an HA restart.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    _LOGGER.info("Crop Steering System setup complete")

    return True


def _is_new_room(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """No registered entity yet: the room was set up just now, not on an earlier start."""
    from homeassistant.helpers import entity_registry as er

    return not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)


def _link_zone_devices(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Show each zone's device under its room's device, as Home Assistant's device pages list it.

    The zones' DeviceInfo used to name the room with `via_device`, which Home Assistant 2026.9
    deprecates (it stops working in 2027.8.0). The device registry's `via_device_id` gives the same
    link on every supported Home Assistant. The devices themselves are kept, ids and all, and a zone
    already under its room is left alone.
    """
    from homeassistant.helpers import device_registry as dr

    registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(registry, entry.entry_id)
    room = next((d for d in devices if (DOMAIN, entry.entry_id) in d.identifiers), None)
    if room is None:
        return
    zone = f"{entry.entry_id}_zone_"
    for device in devices:
        if device.via_device_id != room.id and any(
            domain == DOMAIN and str(key).startswith(zone)
            for domain, key in device.identifiers
        ):
            registry.async_update_device(device.id, via_device_id=room.id)


def _remove_retired_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop this room's registry entries for the entities in _RETIRED."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    head = f"{DOMAIN}_{entry.entry_id}_"
    removed = 0
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not str(item.unique_id).startswith(head):
            continue
        key = re.sub(r"^zone_\d+_", "zone_", item.unique_id[len(head) :])
        if key in _RETIRED.get(item.domain, ()):
            registry.async_remove(item.entity_id)
            removed += 1
    if removed:
        _LOGGER.info("Removed %d retired entities from the registry", removed)


# Hidden, not removed: switches kept only for controllers from 2.24.0 or before (see switch.py), and
# the entities kept only for an old install's automations and scripts (deprecation.py).
_HIDDEN_RETIRED = {
    "switch": {"system_enabled", "auto_irrigation_enabled"},
    **DEPRECATED,
}


def _hide_retired_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Hide this room's existing registry entries for _HIDDEN_RETIRED. A new install creates them
    hidden (entity_registry_visible_default); an older one registered them visible."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    head = f"{DOMAIN}_{entry.entry_id}_"
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        key = str(item.unique_id).removeprefix(head)
        if key in _HIDDEN_RETIRED.get(item.domain, ()) and item.hidden_by is None:
            registry.async_update_entity(
                item.entity_id, hidden_by=er.RegistryEntryHider.INTEGRATION
            )


def _entry_config(entry: ConfigEntry) -> dict[str, Any]:
    """Return the active config entry payload with options overriding base data."""
    return {
        **(getattr(entry, "data", None) or {}),
        **(getattr(entry, "options", None) or {}),
    }


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its config is updated (options flow, reconfigure)."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        # Platforms refused to unload â€” the entry stays loaded, so leave the
        # health checks, recipe manager and services in place.
        return False

    # Stop the health-check timers and clear any Repairs issues we raised.
    for unsub in (
        hass.data.get(DOMAIN, {}).get("_hc_unsubs", {}).pop(entry.entry_id, [])
    ):
        unsub()
    try:
        from .health import clear_all

        clear_all(hass, entry.data.get("room_slug", "default"))
    except Exception:  # pragma: no cover - defensive
        pass

    hass.data.get(DOMAIN, {}).get("_recipe", {}).pop(entry.entry_id, None)
    hass.data.get(DOMAIN, {}).get("_numbers", {}).pop(entry.entry_id, None)
    from .strategy import async_unload_strategy

    await async_unload_strategy(hass, entry)
    from .run_api import async_unload_runs

    await async_unload_runs(hass, entry)
    from .grow_day_store import async_unload_grow_days

    await async_unload_grow_days(hass, entry)
    from .long_history import async_unload_long_history

    await async_unload_long_history(hass, entry)
    from .setpoint_log import async_unload_setpoint_log

    await async_unload_setpoint_log(hass, entry)
    from .harvest_store import async_unload_harvests

    await async_unload_harvests(hass, entry)
    from .overlays import async_unload_overlays

    await async_unload_overlays(hass, entry)
    from .stock_api import async_unload_stock

    await async_unload_stock(hass, entry)
    from .calibration import async_unload_calibration

    await async_unload_calibration(hass, entry)
    from .dosing_api import async_unload_dosing

    await async_unload_dosing(hass, entry)
    from .display import async_unload_display

    await async_unload_display(hass, entry)
    from .site_api import async_unload_site

    await async_unload_site(hass, entry)
    from .journal_api import async_leave_journal

    async_leave_journal(hass, entry)
    from .system_status import async_unload_system_status

    async_unload_system_status(hass, entry)
    from .dashboards import async_unload_dashboards

    await async_unload_dashboards(hass, entry)
    from .timers_api import async_unload_timers

    await async_unload_timers(hass, entry)
    from .brain_api import async_unload_brain

    await async_unload_brain(hass, entry)
    from .brain_prompt_api import async_unload_brain_prompt

    await async_unload_brain_prompt(hass, entry)
    from .notify_api import async_unload_notify

    await async_unload_notify(hass, entry)
    from .whats_new import async_unload_whats_new

    await async_unload_whats_new(hass, entry)
    hass.data[DOMAIN].pop(entry.entry_id, None)

    # Unload services only when the last loaded room goes away â€” other loaded
    # entries (multi-room installs) still rely on the shared domain services.
    loaded_fn = getattr(hass.config_entries, "async_loaded_entries", None)
    all_entries = (
        loaded_fn(DOMAIN)
        if callable(loaded_fn)
        else [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if getattr(e, "state", None) is None
            or str(getattr(e, "state", "")).endswith("LOADED")
        ]
    )
    others_loaded = [e for e in all_entries if e.entry_id != entry.entry_id]
    if not others_loaded:
        from .journal_api import async_unload_journal
        from .migration import async_unload_migration

        await async_unload_journal(hass)
        await async_unload_migration(hass)
        await async_unload_services(hass)
        from .selftest import async_unload_selftest

        await async_unload_selftest(hass)
        from .setup_panel import async_unload_panel

        async_unload_panel(hass)

    return True
