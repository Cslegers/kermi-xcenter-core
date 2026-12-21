"""Diagnostics for the Kermi x-center.

The web interface's raw values are the point: when a web entity shows unknown,
they say whether the controller sent nothing, an error text or a value the
integration does not decode. The web password is redacted.
"""

from dataclasses import asdict
from typing import Any

from kermi_xcenter_modbus import web_client

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_WEB_PASSWORD
from .coordinator import KermiConfigEntry
from .entity import HEATING_CIRCUIT, HOT_WATER, module_serves

TO_REDACT = {CONF_WEB_PASSWORD}

#: Datapoint config ID → the constant's name, so the raw values are readable.
_DATAPOINT_NAMES = {
    value: name.removeprefix("DP_").lower()
    for name, value in vars(web_client).items()
    if name.startswith("DP_") and isinstance(value, str)
}

_MODULES = ("heat_pump", "storage_heating", "storage_hot_water", "universal_module")


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: KermiConfigEntry
) -> dict[str, Any]:
    """Return the entry's settings, what each module serves, and the web values."""
    coordinator = entry.runtime_data
    device = coordinator.device
    modules = {
        module: {
            "present": getattr(device, module, None) is not None,
            "serves_hot_water": module_serves(device, module, HOT_WATER),
            "serves_heating_circuit": module_serves(device, module, HEATING_CIRCUIT),
        }
        for module in _MODULES
    }
    web: dict[str, Any] | None = None
    if (web_coordinator := coordinator.web) is not None:
        reading = web_coordinator.data
        web = {
            "last_update_success": web_coordinator.last_update_success,
            "last_exception": None
            if web_coordinator.last_exception is None
            else str(web_coordinator.last_exception),
            "auth_failed": web_coordinator.auth_failed,
            "raw": None
            if reading is None
            else {
                _DATAPOINT_NAMES.get(config_id, config_id): value
                for config_id, value in reading.raw.items()
            },
            "decoded": None
            if reading is None
            else {key: value for key, value in asdict(reading).items() if key != "raw"},
        }
    return {
        "entry": {
            "data": dict(entry.data),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "modbus_failing": sorted(coordinator.failing),
        "modules": modules,
        "web": web,
    }
