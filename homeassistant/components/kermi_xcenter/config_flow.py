"""Config flow for the Kermi x-center integration."""

from typing import Any

from kermi_xcenter_modbus import async_module_present
from kermi_xcenter_modbus.web_client import WebAuthError, WebError, XCenterWebClient
from modbus_connection import ModbusError, ModbusTcpParams
import voluptuous as vol

from homeassistant.components.modbus import async_get_temporary_unit
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_UNIT_ID_HEAT_PUMP,
    CONF_WEB_CONTROLS,
    CONF_WEB_ENABLED,
    CONF_WEB_HIGH_RESOLUTION_POWER,
    CONF_WEB_PASSWORD,
    DEFAULT_UNIT_IDS,
    DOMAIN,
    UNIT_ID_KEYS,
)

DEFAULT_PORT = 502


def _unit_id_selector() -> NumberSelector:
    """Return a selector for a Modbus device address."""
    return NumberSelector(
        NumberSelectorConfig(min=1, max=247, step=1, mode=NumberSelectorMode.BOX)
    )


STEP_USER = vol.Schema(
    {
        vol.Required(CONF_HOST): TextSelector(),
        vol.Required(CONF_PORT, default=DEFAULT_PORT): NumberSelector(
            NumberSelectorConfig(min=1, max=65535, step=1, mode=NumberSelectorMode.BOX)
        ),
        **{
            vol.Required(key, default=default): _unit_id_selector()
            for key, default in DEFAULT_UNIT_IDS.items()
        },
    }
)


class KermiOptionsFlow(OptionsFlowWithReload):
    """Switch the web interface part, and the controls in it, on or off.

    The password is checked by logging in and listing the devices, both read
    only, before it is stored. Leaving the password empty keeps the one already
    stored; switching the web part off forgets it.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and validate the web interface options."""
        options = self.config_entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input[CONF_WEB_ENABLED]:
                return self.async_create_entry(data={CONF_WEB_ENABLED: False})
            password = user_input.get(CONF_WEB_PASSWORD) or options.get(
                CONF_WEB_PASSWORD
            )
            if not password:
                errors[CONF_WEB_PASSWORD] = "password_required"
            else:
                errors = await self._async_check_password(password)
            if not errors:
                return self.async_create_entry(
                    data={
                        CONF_WEB_ENABLED: True,
                        CONF_WEB_PASSWORD: password,
                        CONF_WEB_HIGH_RESOLUTION_POWER: user_input[
                            CONF_WEB_HIGH_RESOLUTION_POWER
                        ],
                        CONF_WEB_CONTROLS: user_input[CONF_WEB_CONTROLS],
                    }
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_WEB_ENABLED, default=options.get(CONF_WEB_ENABLED, False)
                ): BooleanSelector(),
                # Never echoed back into the form.
                vol.Optional(CONF_WEB_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Required(
                    CONF_WEB_HIGH_RESOLUTION_POWER,
                    default=options.get(CONF_WEB_HIGH_RESOLUTION_POWER, False),
                ): BooleanSelector(),
                vol.Required(
                    CONF_WEB_CONTROLS, default=options.get(CONF_WEB_CONTROLS, False)
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)

    async def _async_check_password(self, password: str) -> dict[str, str]:
        """Log in to the web interface and list its devices, reading only."""
        client = XCenterWebClient(
            async_get_clientsession(self.hass),
            self.config_entry.data[CONF_HOST],
            password,
        )
        try:
            await client.async_get_devices()
        except WebAuthError:
            return {"base": "invalid_auth"}
        except WebError:
            return {"base": "cannot_connect"}
        return {}


class KermiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for the Kermi x-center."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> KermiOptionsFlow:
        """Return the options flow for the optional web interface."""
        return KermiOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect the connection details and check the heat pump answers."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_HOST: user_input[CONF_HOST],
                CONF_PORT: int(user_input[CONF_PORT]),
                **{key: int(user_input[key]) for key in UNIT_ID_KEYS},
            }
            await self.async_set_unique_id(f"{data[CONF_HOST]}_{data[CONF_PORT]}")
            self._abort_if_unique_id_configured()

            if await self._async_heat_pump_answers(data):
                return self.async_create_entry(title="Kermi x-center", data=data)
            errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER, errors=errors
        )

    async def _async_heat_pump_answers(self, data: dict[str, Any]) -> bool:
        """Return whether the heat pump responds on the given connection.

        Only the heat pump is required. The storage, universal and
        photovoltaic feed-in modules vary per installation and are probed at
        setup, so their absence must not block configuration.
        """
        params = ModbusTcpParams(host=data[CONF_HOST], port=data[CONF_PORT])
        try:
            async with async_get_temporary_unit(
                self.hass, params, data[CONF_UNIT_ID_HEAT_PUMP]
            ) as unit:
                # Register 3 is the outdoor temperature sensor: present on
                # every heat pump, and reading it is free of side effects.
                return await async_module_present(unit, 3)
        except (HomeAssistantError, ModbusError, OSError, ValueError):
            return False
