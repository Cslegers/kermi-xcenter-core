"""Polling the x-center's web interface, and changing the few settings it offers.

The web interface is optional. It is set up only when the options carry a
password, polls on its own coordinator, and never holds up the Modbus side: a
wrong password or an unreachable web server leaves every Modbus entity working
and raises a repair issue or logs the failure instead. Settings are written only
where the options allow it, and only those the library lists.
"""

from datetime import datetime
import logging

from kermi_xcenter_modbus.web_client import (
    DiscoveredDevice,
    WebAuthError,
    WebControlError,
    WebError,
    WebReading,
    XCenterWeb,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, ISSUE_WEB_AUTH_FAILED, WEB_SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)


class KermiWebCoordinator(DataUpdateCoordinator[WebReading]):
    """Reads the web-only values on a schedule.

    A rejected password stops the polling for good, until the options are
    changed: logging in again every 30 seconds with a password known to be
    wrong helps no one, and may lock the account.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, web: XCenterWeb
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_web",
            config_entry=entry,
            update_interval=WEB_SCAN_INTERVAL,
        )
        self._web = web
        self.auth_failed = False

    async def async_discover(self) -> list[DiscoveredDevice]:
        """List every datapoint the controller offers. Raises ``WebError``."""
        if self.auth_failed:
            raise WebAuthError("the web interface rejected the password")
        return await self._web.async_discover()

    async def async_energy_since(self, config_id: str) -> datetime | None:
        """Return when the controller first stored energy for a power."""
        return await self._web.async_energy_since(config_id)

    async def async_hourly_energy(
        self, config_id: str, start: datetime, end: datetime
    ) -> dict[datetime, float]:
        """Return the energy the controller stored for each hour, in kWh."""
        return await self._web.async_hourly_energy(config_id, start, end)

    async def async_write_control(self, key: str, value: bool | float) -> None:
        """Change a setting, and read everything again whatever came of it."""
        try:
            if self.auth_failed:
                raise WebAuthError("the web interface rejected the password")
            await self._web.async_write_control(key, value)
        except WebControlError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="web_fixed_setpoint_missing",
            ) from err
        except (WebError, ValueError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="web_write_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        finally:
            await self.async_request_refresh()

    async def _async_update_data(self) -> WebReading:
        """Read the web interface once."""
        if self.auth_failed:
            raise UpdateFailed(
                "The x-center web interface rejected the password; "
                "enter it again in the integration's options"
            )
        try:
            reading = await self._web.async_update()
        except WebAuthError as err:
            self.auth_failed = True
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_WEB_AUTH_FAILED,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_WEB_AUTH_FAILED,
            )
            raise UpdateFailed(
                "The x-center web interface rejected the password; Modbus "
                "entities are unaffected"
            ) from err
        except WebError as err:
            raise UpdateFailed(
                f"Cannot read the x-center web interface, Modbus entities are "
                f"unaffected: {err}"
            ) from err
        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_WEB_AUTH_FAILED)
        return reading
