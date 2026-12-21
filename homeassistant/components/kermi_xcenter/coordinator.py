"""DataUpdateCoordinator that polls the x-center."""

import logging

from kermi_xcenter_modbus import KermiXCenter
from modbus_connection import ModbusError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, SCAN_INTERVAL
from .web import KermiWebCoordinator

_LOGGER = logging.getLogger(__name__)

type KermiConfigEntry = ConfigEntry[KermiCoordinator]


class KermiCoordinator(DataUpdateCoordinator[KermiXCenter]):
    """Refreshes every module of an installation on a schedule.

    ``async_update`` fans out to each sub-system, and each reads only its own
    registers, so adding or removing entities never changes what is polled.
    One sub-system failing does not take the rest of the poll with it; the
    ``modbus`` integration owns the connection, this only reads. ``failing``
    holds the sub-systems the last answered poll could not read, so a failure
    is logged when it starts and when it ends rather than on every poll.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: KermiConfigEntry,
        device: KermiXCenter,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=SCAN_INTERVAL,
        )
        self.device = device
        self.failing: set[str] = set()
        # Device registry id of the heat pump, set at setup before the
        # platforms; the module devices link to it.
        self.heat_pump_device_id = ""
        # Set at setup when the web interface is configured; None otherwise.
        self.web: KermiWebCoordinator | None = None
        # Whether the power sensors take their value from the web interface.
        self.high_resolution_power = False

    async def _async_update_data(self) -> KermiXCenter:
        """Refresh every module, failing only if nothing answered."""
        try:
            report = await self.device.async_update()
        except ModbusError as err:
            raise UpdateFailed(f"Error communicating with the x-center: {err}") from err

        if not report.updated:
            raise UpdateFailed("The x-center did not answer any sub-system")

        failed = set(report.failed)
        for label in sorted(failed - self.failing):
            _LOGGER.warning(
                "Sub-system %s stopped answering: %s", label, report.failed[label]
            )
        for label in sorted(self.failing - failed):
            _LOGGER.info("Sub-system %s is answering again", label)
        self.failing = failed

        return self.device
