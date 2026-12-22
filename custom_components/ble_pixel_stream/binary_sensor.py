"""Per-panel binary sensors: BLE connection up, clip playing."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .connection import status
from .const import CONNECTED_ENTITY_ID, DOMAIN, PLAYING_ENTITY_ID, signal_status


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    address = entry.data["address"].upper()
    async_add_entities([
        PanelBinarySensor(entry, address, "connected",
                          BinarySensorDeviceClass.CONNECTIVITY, CONNECTED_ENTITY_ID),
        PanelBinarySensor(entry, address, "playing",
                          BinarySensorDeviceClass.RUNNING, PLAYING_ENTITY_ID),
    ])


class PanelBinarySensor(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, address: str, key: str,
                 device_class: BinarySensorDeviceClass, entity_id: str):
        self._address = address
        self._key = key
        self._attr_translation_key = key
        self._attr_device_class = device_class
        self._attr_unique_id = f"{address}_{key}"
        # suggested id only; HA appends _2, _3 ... for further panels
        self.entity_id = entity_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(dr.CONNECTION_BLUETOOTH, address)},
            name=entry.title,
        )
        self._attr_extra_state_attributes = {"address": address}

    async def async_added_to_hass(self) -> None:
        self._attr_is_on = bool(status(self.hass, self._address).get(self._key))
        self.async_on_remove(async_dispatcher_connect(
            self.hass, signal_status(self._address), self._changed))

    @callback
    def _changed(self, key: str, value: bool) -> None:
        if key == self._key:
            self._attr_is_on = bool(value)
            self.async_write_ha_state()
