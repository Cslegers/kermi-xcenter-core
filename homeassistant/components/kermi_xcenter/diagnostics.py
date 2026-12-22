"""Diagnostics for the Kermi x-center.

The web interface's raw values are the point: when a web entity shows unknown,
they say whether the controller sent nothing, an error text or a value the
integration does not decode. The catalogue lists every datapoint the controller
has, including those no entity uses yet. The web password is redacted, and
datapoints that identify the installation are listed without a value.
"""

from dataclasses import asdict
from typing import Any

from kermi_xcenter_modbus import web_client
from kermi_xcenter_modbus.web_client import DiscoveredDevice, WebError

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_WEB_PASSWORD
from .coordinator import KermiConfigEntry
from .entity import HEATING_CIRCUIT, HOT_WATER, module_serves
from .web import KermiWebCoordinator

TO_REDACT = {CONF_WEB_PASSWORD}

#: Datapoint config ID → the constant's name, so the raw values are readable.
_DATAPOINT_NAMES = {
    value: name.removeprefix("DP_").lower()
    for name, value in vars(web_client).items()
    if name.startswith("DP_") and isinstance(value, str)
}


def _catalogue_value(value: Any) -> Any:
    """Return numbers and flags as sent, and only the kind of anything else.

    Free text can hold anything the owner or installer typed in.
    """
    if value is None or value == "NaN" or isinstance(value, bool | int | float):
        return value
    return f"<{'text' if isinstance(value, str) else type(value).__name__}>"


def _catalogue_device(device: DiscoveredDevice) -> dict[str, Any]:
    """Describe one device's datapoints; ``value`` is absent if none was sent."""
    return {
        "address": device.address,
        "device_type": device.device_type,
        "name": device.name,
        "datapoints": [
            {
                "config_id": datapoint.config_id,
                "well_known_name": datapoint.well_known_name,
                "display_name": datapoint.display_name,
                "unit": datapoint.unit,
                "user_level": datapoint.user_level,
                "hidden": datapoint.hidden,
            }
            | (
                {"value": _catalogue_value(device.values[datapoint.config_id])}
                if datapoint.config_id in device.values
                else {}
            )
            for datapoint in device.datapoints
        ],
    }


async def _async_catalogue(coordinator: KermiWebCoordinator) -> dict[str, Any]:
    """Ask the controller what it offers; a failure is part of the answer."""
    try:
        devices = await coordinator.async_discover()
    except WebError as err:
        return {"error": str(err)}
    listed = {
        datapoint.config_id for device in devices for datapoint in device.datapoints
    }
    return {
        "devices": [_catalogue_device(device) for device in devices],
        # Datapoints an entity reads that this controller does not list.
        "used_but_not_listed": sorted(
            name
            for config_id, name in _DATAPOINT_NAMES.items()
            if config_id not in listed
        ),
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
            "catalogue": await _async_catalogue(web_coordinator),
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
