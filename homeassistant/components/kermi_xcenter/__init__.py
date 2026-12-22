"""The Kermi x-center integration.

An x-center is a Modbus device, and this integration does not own its
connection. It collects the connection details in its own config flow, then
asks the ``modbus`` integration for one ``ModbusUnit`` per device address the
installation uses. Every unit sits on the same shared connection, which
``modbus`` closes once the last config entry holding a unit on it unloads.
"""

from kermi_xcenter_modbus import KermiXCenter
from kermi_xcenter_modbus.web_client import XCenterWeb, XCenterWebClient
from modbus_connection import ModbusTcpParams

from homeassistant.components.modbus import async_get_unit
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_UNIT_ID_HEAT_PUMP,
    CONF_UNIT_ID_STORAGE_HEATING,
    CONF_UNIT_ID_STORAGE_HOT_WATER,
    CONF_WEB_CONTROLS,
    CONF_WEB_ENABLED,
    CONF_WEB_HIGH_RESOLUTION_POWER,
    CONF_WEB_PASSWORD,
    DEFAULT_UNIT_ID_HEAT_PUMP,
    DEFAULT_UNIT_ID_STORAGE_HEATING,
    DEFAULT_UNIT_ID_STORAGE_HOT_WATER,
    DOMAIN,
    ISSUE_WEB_AUTH_FAILED,
    UNIT_ID_KEYS,
)
from .coordinator import KermiConfigEntry, KermiCoordinator
from .energy import KermiEnergyImport
from .entity import heat_pump_device_info
from .web import KermiWebCoordinator

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.WATER_HEATER,
]


async def async_setup_entry(hass: HomeAssistant, entry: KermiConfigEntry) -> bool:
    """Set up a Kermi x-center from a config entry."""
    params = ModbusTcpParams(
        host=entry.data[CONF_HOST],
        port=entry.data[CONF_PORT],
    )

    # One unit per configured device address, all on the same connection.
    # Nothing is read here, so a controller that is powered down does not hold
    # up startup; the coordinator's first refresh decides what is reachable.
    unit_ids = {
        module: entry.data[key]
        for key, module in UNIT_ID_KEYS.items()
        if entry.data.get(key) is not None
    }
    units = {
        unit_id: async_get_unit(hass, entry, params, unit_id)
        for unit_id in set(unit_ids.values())
    }

    device = KermiXCenter(units, unit_ids=unit_ids)
    coordinator = KermiCoordinator(hass, entry, device)

    await coordinator.async_config_entry_first_refresh()

    # Register the heat pump first, so the module devices can name it as their
    # parent by registry id.
    coordinator.heat_pump_device_id = (
        dr.async_get(hass)
        .async_get_or_create(
            config_entry_id=entry.entry_id, **heat_pump_device_info(entry)
        )
        .id
    )
    entry.runtime_data = coordinator
    _async_setup_web(hass, entry, coordinator)

    # The borrowed units are bound to the connection modbus holds now. When it
    # drops, modbus rebuilds it; reload so we re-borrow on the fresh connection
    # rather than keeping dead units.
    for unit in units.values():
        entry.async_on_unload(
            unit.on_connection_lost(
                lambda: hass.config_entries.async_schedule_reload(entry.entry_id)
            )
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


def _async_setup_web(
    hass: HomeAssistant, entry: KermiConfigEntry, coordinator: KermiCoordinator
) -> None:
    """Start polling the web interface, if the options ask for it.

    Read-only unless the options allow the controls, and never in the way of the
    Modbus side: the first read runs in the background, so a slow or unreachable
    web server cannot delay setup, and its failures only make the web entities
    unavailable.
    """
    options = entry.options
    password = options.get(CONF_WEB_PASSWORD)
    if not options.get(CONF_WEB_ENABLED) or not password:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_WEB_AUTH_FAILED)
        return

    client = XCenterWebClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        password,
        allow_writes=bool(options.get(CONF_WEB_CONTROLS)),
    )
    web = XCenterWeb(
        client,
        heat_pump_address=entry.data.get(
            CONF_UNIT_ID_HEAT_PUMP, DEFAULT_UNIT_ID_HEAT_PUMP
        ),
        circuit_address=entry.data.get(
            CONF_UNIT_ID_STORAGE_HEATING, DEFAULT_UNIT_ID_STORAGE_HEATING
        ),
        hot_water_address=entry.data.get(
            CONF_UNIT_ID_STORAGE_HOT_WATER, DEFAULT_UNIT_ID_STORAGE_HOT_WATER
        ),
    )
    coordinator.web = KermiWebCoordinator(hass, entry, web)
    coordinator.high_resolution_power = bool(
        options.get(CONF_WEB_HIGH_RESOLUTION_POWER)
    )
    if "recorder" in hass.config.components:
        KermiEnergyImport(hass, entry, coordinator.web).async_start()
    entry.async_create_background_task(
        hass, coordinator.web.async_refresh(), "kermi_xcenter web first read"
    )


async def async_unload_entry(hass: HomeAssistant, entry: KermiConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
