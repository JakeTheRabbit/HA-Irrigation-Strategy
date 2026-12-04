"""A "Test Shot" button for each zone.

Pressing one does nothing here. Home Assistant records when it was pressed as the button's state, and
the controller app, which reads that, acts the next time it looks: it waters that zone for 10 seconds,
to check that watering works. It is a request, not a command: the controller only acts while the
room's watering switch is on and nothing else is in the way, and says so if it cannot.
"""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_NUM_ZONES, DOMAIN, SOFTWARE_VERSION
from .room import room_prefix, zone_device_name

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    zones = hass.data[DOMAIN][entry.entry_id].get(CONF_NUM_ZONES, 1)
    async_add_entities(
        [
            *(CropSteeringTestShotButton(entry, zone) for zone in range(1, zones + 1)),
            CropSteeringRoomButton(entry, "stop_all", "Stop all", "mdi:octagon"),
            CropSteeringRoomButton(
                entry, "tank_filled", "Tank filled", "mdi:storage-tank"
            ),
        ]
    )


class CropSteeringRoomButton(ButtonEntity):
    """A room button. Stop all switches the room's kill switch off and every pump and valve of the room
    off, here in the integration, so it works with the controller app stopped (safety_ops.py). Tank
    filled records the press time, which the controller app reads to start its estimated tank level
    again (only with a tank size given and no level sensor mapped)."""

    def __init__(self, entry: ConfigEntry, key: str, name: str, icon: str) -> None:
        self._entry, self._key = entry, key
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_icon = icon
        self._attr_object_id = f"{DOMAIN}_{room_prefix(entry)}{key}"
        self.entity_id = f"button.{self._attr_object_id}"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name="Crop Steering",
            manufacturer="Home Assistant Community",
            model="Professional Irrigation Controller",
            sw_version=SOFTWARE_VERSION,
        )

    async def async_press(self) -> None:
        if self._key == "stop_all":
            from .safety_ops import async_stop_all

            await async_stop_all(self.hass, self._entry, self._context)
            return
        from .admin import async_require_entity_admin

        await async_require_entity_admin(
            self.hass, getattr(self, "_context", None), self.entity_id
        )


class CropSteeringTestShotButton(ButtonEntity):
    """A zone's Test Shot: the controller app waters the zone for 10 seconds, through every check a
    shot passes but a held grow plan's. Its water counts toward the day's; it is not a ramp shot.
    """

    _attr_icon = "mdi:water-check-outline"

    def __init__(self, entry: ConfigEntry, zone: int) -> None:
        self._entry, self._zone = entry, zone
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_zone_{zone}_test_shot"
        self._attr_name = f"Zone {zone} test shot"
        self._attr_object_id = f"{DOMAIN}_{room_prefix(entry)}zone_{zone}_test_shot"
        # An explicit entity_id is the suggestion Home Assistant uses at first registration.
        self.entity_id = f"button.{self._attr_object_id}"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry.entry_id}_zone_{self._zone}")},
            name=zone_device_name(self._entry, self._zone),
            manufacturer="Home Assistant Community",
            model="Zone Controller",
            sw_version=SOFTWARE_VERSION,
        )

    async def async_press(self) -> None:
        from .admin import async_require_entity_admin

        await async_require_entity_admin(
            self.hass, getattr(self, "_context", None), self.entity_id
        )
        _LOGGER.info(
            "Test shot requested for zone %s of %s",
            self._zone,
            room_prefix(self._entry) or "the room",
        )
