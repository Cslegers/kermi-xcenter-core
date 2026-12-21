"""Polling the x-center's web interface, read-only.

The web interface is optional. It is set up only when the options carry a
password, polls on its own coordinator, and never holds up the Modbus side: a
wrong password or an unreachable web server leaves every Modbus entity working
and raises a repair issue or logs the failure instead.
"""

import logging

from kermi_xcenter_modbus.web_client import (
    WebAuthError,
    WebError,
    WebReading,
    XCenterWeb,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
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
