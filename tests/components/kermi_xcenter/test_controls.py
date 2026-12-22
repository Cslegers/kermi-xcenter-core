# ruff: noqa: F811
"""Tests for the settings of the web interface."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from kermi_xcenter_modbus import web_client
from kermi_xcenter_modbus.web_client import NULL_DEVICE_ID, WebDatapoint
from kermi_xcenter_modbus.web_controls import WEB_CONTROLS
import pytest

from homeassistant.components.kermi_xcenter.const import CONF_WEB_CONTROLS, DOMAIN
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .test_web import (
    CATALOGUE,
    CIRCUIT_ID,
    HEAT_PUMP_ID,
    WEB_ON,
    FakeWebClient,
    _async_setup,
    bus,  # noqa: F401
    fake_web,  # noqa: F401
    rubin,  # noqa: F401
)

if TYPE_CHECKING:
    from modbus_connection.mock import MockModbusConnection

    from homeassistant.core import HomeAssistant
    from tests.common import MockConfigEntry


WEB_CONTROLS_ON = {**WEB_ON, CONF_WEB_CONTROLS: True}
VALUES = {
    "present": True,
    "whisper_mode": False,
    "fresh_water_setpoint": 45.0,
    "circulation_mode": 4,
    "circulation_minimum_temperature": 35.0,
    "heating_mode": 0,
    "offset_eco": -2.0,
    "offset_comfort": 2.0,
}
CONTROLS = {control.key: control for control in WEB_CONTROLS}
MODULES = {
    "controller": (0, NULL_DEVICE_ID),
    "heat_pump": (97, HEAT_PUMP_ID),
    "storage_heating": (95, CIRCUIT_ID),
    "fresh_water": (104, "id-1"),
}


@pytest.fixture(autouse=True)
def controllable(rubin: type[FakeWebClient]) -> Any:
    """Have the controller list every setting, on top of the other values."""
    catalogue = {kind: list(CATALOGUE.get(kind, [])) for kind, _ in MODULES.values()}
    for key, control in CONTROLS.items():
        kind, device_id = MODULES[control.module]
        catalogue[kind].append(
            WebDatapoint(control.config_id, None, key, user_level_write=10)
        )
        rubin.values[(device_id, control.config_id)] = VALUES[key]
    with (
        patch.dict(CATALOGUE, catalogue),
        patch.object(web_client, "_CONFIRM_DELAYS", (0, 0)),
    ):
        yield rubin


def _entity(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str, control: str
) -> er.RegistryEntry | None:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_web_control_{control}"
    )
    return None if entity_id is None else registry.async_get(entity_id)


async def _call(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    platform: str,
    control: str,
    service: str,
    **data: Any,
) -> str:
    entity_id = _entity(hass, entry, platform, control).entity_id
    await hass.services.async_call(
        platform, service, {"entity_id": entity_id, **data}, blocking=True
    )
    await hass.async_block_till_done()
    return hass.states.get(entity_id).state


async def test_no_settings_unless_allowed(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
) -> None:
    """With the web interface on but the option off, nothing can be changed."""
    entry = await _async_setup(hass, bus, WEB_ON)
    found = [
        item.unique_id
        for item in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if "web_control" in item.unique_id
    ]
    assert found == []
    assert not any(client.allow_writes for client in controllable.instances)
    with pytest.raises(HomeAssistantError):
        await entry.runtime_data.web.async_write_control("whisper_mode", value=True)
    assert controllable.written == []


async def test_settings_show_their_values(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
) -> None:
    """Every setting is on its device; reading writes nothing."""
    entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    expected = {
        ("switch", "present"): "on",
        ("switch", "whisper_mode"): "off",
        ("number", "fresh_water_setpoint"): "45.0",
        ("number", "circulation_minimum_temperature"): "35.0",
        ("number", "offset_eco"): "-2.0",
        ("number", "offset_comfort"): "2.0",
        ("select", "circulation_mode"): "off",
    }
    for (platform, control), state in expected.items():
        entity = _entity(hass, entry, platform, control)
        assert hass.states.get(entity.entity_id).state == state, control
    tap = _entity(hass, entry, "number", "fresh_water_setpoint")
    attributes = hass.states.get(tap.entity_id).attributes
    assert (attributes["min"], attributes["max"]) == (30, 60)
    # Can stop the heating, so it is there but has to be enabled by hand.
    mode = _entity(hass, entry, "select", "heating_mode")
    assert mode.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert controllable.written == []


@pytest.mark.parametrize(
    ("platform", "control", "service", "data", "written", "state"),
    [
        ("switch", "present", "turn_off", {}, False, "off"),
        ("switch", "whisper_mode", "turn_on", {}, True, "on"),
        ("number", "fresh_water_setpoint", "set_value", {"value": 50}, 50.0, "50.0"),
        ("number", "offset_eco", "set_value", {"value": -3}, -3.0, "-3.0"),
        (
            "select",
            "circulation_mode",
            "select_option",
            {"option": "temperature"},
            1,
            "temperature",
        ),
    ],
)
async def test_changing_a_setting(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
    platform: str,
    control: str,
    service: str,
    data: dict[str, Any],
    written: Any,
    state: str,
) -> None:
    """The value is sent once and shown at once."""
    entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    assert await _call(hass, entry, platform, control, service, **data) == state
    assert controllable.written == [(control, written)]


async def test_too_hot_is_refused(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
) -> None:
    """The controller would take 90 degrees; this does not."""
    entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass, entry, "number", "fresh_water_setpoint", "set_value", value=70
        )
    assert controllable.written == []


@pytest.mark.parametrize("failure", ["refuse_writes", "unreachable"])
async def test_a_failed_change_is_reported(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
    failure: str,
) -> None:
    """The caller gets an error, and the Modbus entities stay available."""
    entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    setattr(controllable, failure, True)
    with pytest.raises(HomeAssistantError):
        await _call(hass, entry, "switch", "whisper_mode", "turn_on")
    await hass.async_block_till_done()
    assert controllable.written == []
    assert entry.runtime_data.last_update_success


async def test_fixed_heating_mode_needs_a_setpoint(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
) -> None:
    """Fixed at 0 degrees would stop the heating."""
    entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    controllable.values[(CIRCUIT_ID, web_client.DP_FIXED_SETPOINT_HEATING)] = 0
    with pytest.raises(ServiceValidationError):
        await entry.runtime_data.web.async_write_control("heating_mode", 1)
    assert controllable.written == []


async def test_a_change_made_elsewhere_shows_up(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
) -> None:
    """A scene or the web page may change the same setting."""
    entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    control = CONTROLS["fresh_water_setpoint"]
    controllable.values[("id-1", control.config_id)] = 48
    await entry.runtime_data.web.async_refresh()
    await hass.async_block_till_done()
    entity = _entity(hass, entry, "number", "fresh_water_setpoint")
    assert hass.states.get(entity.entity_id).state == "48.0"


async def test_a_setting_the_login_may_not_change_is_left_out(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """No switch that could only ever fail."""
    whisper = CONTROLS["whisper_mode"].config_id
    listing = [
        replace(item, user_level_write=30) if item.config_id == whisper else item
        for item in CATALOGUE[97]
    ]
    with patch.dict(CATALOGUE, {97: listing}):
        entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    assert _entity(hass, entry, "switch", "whisper_mode") is None
    assert _entity(hass, entry, "switch", "present") is not None


async def test_a_rejected_password_is_not_tried_again(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    controllable: type[FakeWebClient],
) -> None:
    """Logging in with a wrong password again could lock the account."""
    entry = await _async_setup(hass, bus, WEB_CONTROLS_ON)
    controllable.password = "changed"
    await entry.runtime_data.web.async_refresh()
    calls = [list(client.calls) for client in controllable.instances]
    with pytest.raises(HomeAssistantError):
        await entry.runtime_data.web.async_write_control("whisper_mode", value=True)
    await hass.async_block_till_done()
    assert [client.calls for client in controllable.instances] == calls
    assert controllable.written == []
