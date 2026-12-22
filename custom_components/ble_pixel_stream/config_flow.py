"""Config flow for BLE Pixel Stream: pick a discovered LED_BLE_* panel or
type its Bluetooth address (the panel only advertises while awake and while
no other client is connected). Several panels can be added.

The options flow ("Configure") holds the connection settings.
"""

import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    DEFAULT_OPTIONS,
    DOMAIN,
    OPT_IDLE_TIMEOUT,
    OPT_KEEP_CONNECTION,
    OPT_POWER_OFF_AFTER_PLAY,
)
from .helpers import normalize_address

# kept as a module-level name for older test harnesses
_normalize_address = normalize_address


class BlePixelStreamConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return BlePixelStreamOptionsFlow()

    def _panels(self) -> dict[str, str]:
        """Discovered, not yet configured LED_BLE panels: address -> label."""
        configured = {e.unique_id for e in self._async_current_entries()}
        devices = {}
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            name = info.name or ""
            if "LED_BLE" in name.upper() and info.address.upper() not in configured:
                devices[info.address.upper()] = f"{name} ({info.address.upper()})"
        return devices

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        devices = self._panels()
        errors: dict = {}
        if user_input is not None:
            raw = user_input.get("manual_address") or user_input.get("address")
            address = normalize_address(raw)
            if address is None:
                errors["manual_address"] = "invalid_address"
            else:
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured()
                name = devices.get(address, f"LED panel ({address})")
                return self.async_create_entry(title=name, data={"address": address, "name": name})

        schema = {}
        if devices:
            schema[vol.Optional("address")] = vol.In(devices)
        schema[vol.Optional("manual_address", default="")] = str
        return self.async_show_form(step_id="user", data_schema=vol.Schema(schema), errors=errors)


def async_get_options_flow(entry) -> OptionsFlow:
    """Module-level alias (kept for test harnesses); HA uses the class method."""
    return BlePixelStreamOptionsFlow()


class BlePixelStreamOptionsFlow(OptionsFlow):
    """Keep-alive, idle timeout and power behavior."""

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={
                OPT_KEEP_CONNECTION: bool(user_input[OPT_KEEP_CONNECTION]),
                OPT_POWER_OFF_AFTER_PLAY: bool(user_input[OPT_POWER_OFF_AFTER_PLAY]),
                OPT_IDLE_TIMEOUT: int(user_input[OPT_IDLE_TIMEOUT]),
            })
        opts = {**DEFAULT_OPTIONS, **(self.config_entry.options or {})}
        # plain bool / a selector: HA must be able to serialize the schema
        # for the frontend (a custom validator function cannot be)
        schema = vol.Schema({
            vol.Required(OPT_KEEP_CONNECTION, default=bool(opts[OPT_KEEP_CONNECTION])): bool,
            vol.Required(OPT_IDLE_TIMEOUT, default=int(opts[OPT_IDLE_TIMEOUT])): NumberSelector(
                NumberSelectorConfig(min=0, max=86400, step=1, mode=NumberSelectorMode.BOX,
                                     unit_of_measurement="s")),
            vol.Required(OPT_POWER_OFF_AFTER_PLAY,
                         default=bool(opts[OPT_POWER_OFF_AFTER_PLAY])): bool,
        })
        return self.async_show_form(step_id="init", data_schema=schema)
