"""Test the optional, read-only web interface part.

The web client is replaced by a fake that holds datapoint values and records
what it is asked; the real XCenterWeb sits between it and the integration, so
device resolution and decoding are exercised too. Modbus runs on the same mock
bus as the other tests. "pw-test" is not a real password.
"""

import copy
import json
import logging
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import patch

from kermi_xcenter_modbus import web_client
from kermi_xcenter_modbus.web_client import (
    FORBIDDEN_DATAPOINTS,
    HEATING_CURVE_OUTDOOR,
    NULL_DEVICE_ID,
    WebAuthError,
    WebDatapoint,
    WebError,
)
from modbus_connection import ModbusProtocolError
from modbus_connection.mock import MockModbusConnection
import pytest
import voluptuous as vol

from homeassistant.components.kermi_xcenter import diagnostics
from homeassistant.components.kermi_xcenter.const import (
    CONF_WEB_CONTROLS,
    CONF_WEB_ENABLED,
    CONF_WEB_HIGH_RESOLUTION_POWER,
    CONF_WEB_PASSWORD,
    DEFAULT_UNIT_IDS,
    DOMAIN,
    ISSUE_WEB_AUTH_FAILED,
    WEB_MIN_SCAN_INTERVAL,
    WEB_SCAN_INTERVAL,
)
from homeassistant.components.kermi_xcenter.sensor import WEB_EXTRA_SENSORS, WEB_SENSORS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from tests.common import MockConfigEntry

COMPONENT = (
    Path(__file__).resolve().parents[3] / "homeassistant" / "components" / DOMAIN
)


def _translation_file(language: str) -> Path:
    """English is the component's strings.json; German sits at the repo root."""
    if language == "en":
        return COMPONENT / "strings.json"
    return COMPONENT.parents[2] / "translations" / f"{language}.json"


PASSWORD = "pw-test"
HEAT_PUMP_ID = "id-40"
CIRCUIT_ID = "id-50"
# 1 mode + 9 curve + 4 + 4 + 5 cooling curve + 8 power + 1 COP
WEB_SENSOR_COUNT = 32
MIN_WEB_POLL_SECONDS = 10
HEATING_CURVE = (38.0, 36.0, 34.0, 32.0, 30.5, 29.0, 27.0, 25.0, 23.0)

MODBUS: dict[int, dict[int, int]] = {
    2: {1: 0},
    40: {
        **dict.fromkeys((1, 2, 3, 50, 51, 52, 200, 250, 300, 301, 302, 303), 0),
        3: 25,
        # Modbus truncates to 0.1 kW: 4.6 kW thermal, 0.9 kW electrical.
        **dict.fromkeys(range(100, 112), 0),
        104: 46,
        105: 46,
        108: 9,
        109: 9,
        150: 50179,
        151: 59748,
        152: 49898,
    },
    50: {
        **dict.fromkeys((1, 2, 50, 51, *range(100, 105), *range(200, 204)), 0),
        **dict.fromkeys(range(150, 164), 0),
        **dict.fromkeys((*range(250, 256), 300, 301), 0),
    },
}
MODBUS[51] = dict(MODBUS[50])
# Unit 50 runs the heating circuit (flow 30 °C), unit 51 the tank (48 °C).
MODBUS[50][151] = 300
MODBUS[51][100] = 480


def _web_values() -> dict[tuple[str, str], Any]:
    """Values as Cor's read-only probe saw them where it saw any."""
    curve = {
        "CurveValues": [
            {"XValue": x, "YValue": y}
            for x, y in zip(HEATING_CURVE_OUTDOOR, HEATING_CURVE, strict=True)
        ],
        "Info": 0,
    }
    return {
        (CIRCUIT_ID, web_client.DP_HEATING_MODE): 0,
        (CIRCUIT_ID, web_client.DP_FIXED_SETPOINT_HEATING): 0.0,
        (CIRCUIT_ID, web_client.DP_HEATING_CURVE): curve,
        (CIRCUIT_ID, web_client.DP_MIXER_POSITION): 61.0,
        (CIRCUIT_ID, web_client.DP_SEASON_OUTDOOR_TEMPERATURE): 4.716547,
        (CIRCUIT_ID, web_client.DP_ERROR_SETPOINT_HEATING): "Lesen nicht erlaubt",
        (HEAT_PUMP_ID, web_client.DP_COMPRESSOR_BLOCK_STATE): 9,
        (HEAT_PUMP_ID, web_client.DP_CHARGING_CIRCUIT_PRESSURE): 1.4,
        (HEAT_PUMP_ID, web_client.DP_THERMAL_POWER): 4.65,
        (HEAT_PUMP_ID, web_client.DP_THERMAL_POWER_HEATING): 4.65,
        (HEAT_PUMP_ID, web_client.DP_ELECTRICAL_POWER): 0.97,
        (HEAT_PUMP_ID, web_client.DP_ELECTRICAL_POWER_HEATING): 0.97,
        (HEAT_PUMP_ID, web_client.DP_ELECTRICAL_POWER_HOT_WATER): "NaN",
        (NULL_DEVICE_ID, web_client.DP_GLOBAL_ALARM): 2,
    }


CATALOGUE = {
    0: [WebDatapoint(web_client.DP_GLOBAL_ALARM, "GlobalAlarmFlag", "Alarmzustand")],
    95: [
        WebDatapoint(
            web_client.DP_ERROR_SETPOINT_HEATING,
            "BufferSystem_ErrorSetpointHeating",
            "Störsollwert Heizen",
        )
    ],
    97: [
        WebDatapoint(
            web_client.DP_THERMAL_POWER, "Rubin_CurrentOutputCapacity", "", "kW"
        ),
        WebDatapoint("dp-serial", None, "Seriennummer"),
    ],
}


class FakeWebClient:
    """Stands in for XCenterWebClient: same reads, no network."""

    instances: ClassVar[list["FakeWebClient"]] = []
    values: ClassVar[dict[tuple[str, str], Any]] = {}
    password: ClassVar[str] = PASSWORD
    unreachable: ClassVar[bool] = False
    refuse_writes: ClassVar[bool] = False
    written: ClassVar[list[tuple[str, Any]]] = []

    def __init__(
        self, _session: Any, host: str, password: str, *, allow_writes: bool = False
    ) -> None:
        """Remember the address and password like the real client."""
        self.allow_writes = allow_writes
        self.host = host
        self._password = password
        self.calls: list[str] = []
        FakeWebClient.instances.append(self)

    def _check(self) -> None:
        if FakeWebClient.unreachable:
            message = "Datapoint/ReadValues: ClientConnectorError: timed out"
            raise WebError(message)
        if self._password != FakeWebClient.password:
            message = "the web interface rejected the password"
            raise WebAuthError(message)

    async def async_get_devices(self) -> list[dict[str, Any]]:
        """Return the devices the x-center lists."""
        self.calls.append("GetAllDevices")
        self._check()
        return [
            {"DeviceId": NULL_DEVICE_ID, "Address": None},
            {"DeviceId": HEAT_PUMP_ID, "Address": 40, "DeviceType": 97},
            {"DeviceId": CIRCUIT_ID, "Address": 50, "DeviceType": 95},
            {"DeviceId": "id-51", "Address": 51, "DeviceType": 95},
        ]

    async def async_get_datapoints(self, device_type: int) -> list[WebDatapoint]:
        """Return the datapoints listed for a type of device."""
        self.calls.append("GetConfigsByDeviceType")
        self._check()
        return CATALOGUE[device_type]

    async def async_get_user_level(self) -> int:
        """Return the access level of the owner's login."""
        self._check()
        return 20

    async def async_write_control(
        self, device_id: str, control: Any, value: Any
    ) -> None:
        """Take the value, unless told to refuse."""
        assert self.allow_writes
        self._check()
        if FakeWebClient.refuse_writes:
            message = "Datapoint/WriteValues: refused"
            raise WebError(message)
        FakeWebClient.written.append((control.key, value))
        FakeWebClient.values[(device_id, control.config_id)] = value

    async def async_read_values(
        self, device_id: str, config_ids: Any
    ) -> dict[str, Any]:
        """Return the values held for these datapoints."""
        ids = list(config_ids)
        assert not FORBIDDEN_DATAPOINTS & set(ids)
        self.calls.append("ReadValues")
        self._check()
        return {
            config_id: FakeWebClient.values[(device_id, config_id)]
            for config_id in ids
            if (device_id, config_id) in FakeWebClient.values
        }


@pytest.fixture(autouse=True)
def fake_web() -> type[FakeWebClient]:
    """Put the fake in place of the real client everywhere it is built."""
    FakeWebClient.instances = []
    FakeWebClient.values = _web_values()
    FakeWebClient.password = PASSWORD
    FakeWebClient.unreachable = False
    FakeWebClient.refuse_writes = False
    FakeWebClient.written = []
    with (
        patch("homeassistant.components.kermi_xcenter.XCenterWebClient", FakeWebClient),
        patch(
            "homeassistant.components.kermi_xcenter.config_flow.XCenterWebClient",
            FakeWebClient,
        ),
    ):
        yield FakeWebClient


@pytest.fixture
def bus() -> MockModbusConnection:
    """Serve the Modbus registers; unit 30 answers with malformed responses."""
    connection = MockModbusConnection()
    for unit_id, registers in MODBUS.items():
        for address, value in registers.items():
            connection.for_unit(unit_id).holding[address] = value
    for address in (150, 250, 300):
        connection.for_unit(30).fail_read(address, ModbusProtocolError("truncated"))
    return connection


async def _async_setup(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "192.0.2.1", CONF_PORT: 502, **DEFAULT_UNIT_IDS},
        options=options or {},
        unique_id="192.0.2.1_502",
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.kermi_xcenter.async_get_unit",
        side_effect=lambda _hass, _entry, _params, unit_id: bus.for_unit(unit_id),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


WEB_ON = {CONF_WEB_ENABLED: True, CONF_WEB_PASSWORD: PASSWORD}
WEB_POWER_ON = {**WEB_ON, CONF_WEB_HIGH_RESOLUTION_POWER: True}


def _state(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> str | None:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{key}"
    )
    assert entity_id is not None, key
    state = hass.states.get(entity_id)
    return None if state is None else state.state


# -- web part off ------------------------------------------------------------


async def test_web_off_touches_nothing(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """Without the option, no web client exists and no web entity appears."""
    entry = await _async_setup(hass, bus)
    assert entry.runtime_data.web is None
    assert fake_web.instances == []
    keys = {
        item.unique_id.removeprefix(f"{entry.entry_id}_")
        for item in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    assert not {key for key in keys if key.startswith("web_")}
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.9"


async def test_enabled_without_password_is_off(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """Switching the web part on without a password builds no client."""
    entry = await _async_setup(hass, bus, {CONF_WEB_ENABLED: True})
    assert entry.runtime_data.web is None
    assert fake_web.instances == []


# -- web part on -------------------------------------------------------------


EXPECTED_WEB = {
    "web_heating_mode": "curve",
    "web_heating_curve_minus_20": "38.0",
    "web_heating_curve_minus_10": "34.0",
    "web_heating_curve_0": "30.5",
    "web_heating_curve_20": "23.0",
    "web_mixer_position": "61.0",
    "web_compressor_block_state": "low_flow",
    "web_alarm_level": "warning",
    "web_electrical_power": "0.97",
    "web_thermal_power": "4.65",
    "web_season_outdoor_temperature": "4.716547",
}


@pytest.mark.parametrize(("key", "expected"), list(EXPECTED_WEB.items()))
async def test_web_sensor_value(
    hass: HomeAssistant, bus: MockModbusConnection, key: str, expected: str
) -> None:
    """Each web datapoint reaches its entity decoded."""
    entry = await _async_setup(hass, bus, WEB_ON)
    assert _state(hass, entry, key) == expected


async def test_web_sensor_defaults(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Tuning values are on; secondary ones are disabled diagnostics."""
    entry = await _async_setup(hass, bus, WEB_ON)
    registry = er.async_get(hass)
    for description in WEB_SENSORS:
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{description.key}"
        )
        assert entity_id is not None, description.key
        item = registry.async_get(entity_id)
        if description.entity_registry_enabled_default:
            assert item.disabled_by is None
        else:
            assert item.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            assert item.entity_category is EntityCategory.DIAGNOSTIC
    assert len(WEB_SENSORS) == WEB_SENSOR_COUNT


async def test_web_entities_join_existing_devices(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Web entities sit on the devices the Modbus entities use."""
    entry = await _async_setup(hass, bus, WEB_ON)
    registry = er.async_get(hass)

    def device_of(platform: str, key: str) -> str | None:
        entity_id = registry.async_get_entity_id(
            platform, DOMAIN, f"{entry.entry_id}_{key}"
        )
        return registry.async_get(entity_id).device_id

    assert device_of("sensor", "web_heating_mode") == device_of(
        "climate", "storage_heating_heating_circuit"
    )
    assert device_of("sensor", "web_alarm_level") == device_of(
        "sensor", "heat_pump_status_state"
    )


async def test_curve_point_names(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Curve points are named by index and outdoor temperature."""
    entry = await _async_setup(hass, bus, WEB_ON)
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_web_heating_curve_minus_20"
    )
    assert entity_id == "sensor.heating_storage_heating_curve_point_1_20_degc"
    assert (
        hass.states.get(entity_id).name
        == "Heating storage Heating curve point 1 (-20 °C)"
    )


async def test_web_poll_interval_is_not_faster_than_ten_seconds() -> None:
    """The web is never polled faster than every 10 s."""
    assert WEB_SCAN_INTERVAL >= WEB_MIN_SCAN_INTERVAL
    assert WEB_MIN_SCAN_INTERVAL.total_seconds() >= MIN_WEB_POLL_SECONDS


async def test_web_reads_three_groups_per_poll(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """One poll is three ReadValues calls and nothing else."""
    entry = await _async_setup(hass, bus, WEB_ON)
    (client,) = fake_web.instances
    assert client.host == "192.0.2.1"
    client.calls.clear()
    await entry.runtime_data.web.async_refresh()
    assert client.calls == ["ReadValues"] * 3


# -- high-resolution power ---------------------------------------------------


async def test_high_resolution_power_replaces_modbus(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """With the option on, power comes from the web."""
    entry = await _async_setup(hass, bus, WEB_POWER_ON)
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.97"
    assert _state(hass, entry, "heat_pump_power_thermal_power") == "4.65"


async def test_high_resolution_power_off_keeps_modbus(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """With the option off, power stays the Modbus value."""
    entry = await _async_setup(hass, bus, WEB_ON)
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.9"
    assert _state(hass, entry, "heat_pump_power_thermal_power") == "4.6"


async def test_high_resolution_power_falls_back_on_web_error(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """Power falls back to Modbus while the web fails, and recovers."""
    entry = await _async_setup(hass, bus, WEB_POWER_ON)
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.97"

    fake_web.unreachable = True
    await entry.runtime_data.web.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.9"

    fake_web.unreachable = False
    await entry.runtime_data.web.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.97"


async def test_high_resolution_power_falls_back_per_value(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """A value the web has no reading for ("NaN") comes from Modbus."""
    registry = er.async_get(hass)
    entry = await _async_setup(hass, bus, WEB_POWER_ON)
    key = "heat_pump_power_electrical_power_hot_water"
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{key}"
    )
    registry.async_update_entity(entity_id, disabled_by=None)
    with patch(
        "homeassistant.components.kermi_xcenter.async_get_unit",
        side_effect=lambda _hass, _entry, _params, unit_id: bus.for_unit(unit_id),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "0.0"


# -- failures ----------------------------------------------------------------


async def test_wrong_password_raises_repair_and_keeps_modbus(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    fake_web: type[FakeWebClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A wrong password raises a repair issue; Modbus keeps working."""
    caplog.set_level(logging.DEBUG)
    fake_web.password = "the-real-one"
    entry = await _async_setup(hass, bus, WEB_POWER_ON)

    assert entry.state is ConfigEntryState.LOADED
    assert _state(hass, entry, "heat_pump_energy_source_outdoor_temperature") == "2.5"
    # Falls back to Modbus.
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.9"
    assert _state(hass, entry, "web_heating_mode") == STATE_UNAVAILABLE
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_WEB_AUTH_FAILED)
    assert "rejected the password" in caplog.text
    assert PASSWORD not in caplog.text

    # No further login attempts with a password known to be wrong.
    (client,) = fake_web.instances
    calls = len(client.calls)
    await entry.runtime_data.web.async_refresh()
    assert len(client.calls) == calls


async def test_issue_cleared_once_web_reads_again(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """The repair issue goes once the web reads again."""
    fake_web.password = "the-real-one"
    entry = await _async_setup(hass, bus, WEB_ON)
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_WEB_AUTH_FAILED)

    fake_web.password = PASSWORD
    with patch(
        "homeassistant.components.kermi_xcenter.async_get_unit",
        side_effect=lambda _hass, _entry, _params, unit_id: bus.for_unit(unit_id),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_WEB_AUTH_FAILED) is None
    assert _state(hass, entry, "web_heating_mode") == "curve"


async def test_unreachable_web_logs_and_keeps_modbus(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    fake_web: type[FakeWebClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unreachable web interface is logged; Modbus keeps working."""
    fake_web.unreachable = True
    entry = await _async_setup(hass, bus, WEB_POWER_ON)

    assert entry.state is ConfigEntryState.LOADED
    assert _state(hass, entry, "heat_pump_energy_source_outdoor_temperature") == "2.5"
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.9"
    assert _state(hass, entry, "web_mixer_position") == STATE_UNAVAILABLE
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_WEB_AUTH_FAILED) is None
    assert "Cannot read the x-center web interface" in caplog.text


# -- options flow ------------------------------------------------------------


async def _async_options(
    hass: HomeAssistant, entry: MockConfigEntry, user_input: dict[str, Any]
) -> Any:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    with patch(
        "homeassistant.components.kermi_xcenter.async_get_unit",
        side_effect=lambda *_args: MockModbusConnection().for_unit(40),
    ):
        return await hass.config_entries.options.async_configure(
            result["flow_id"], user_input
        )


async def test_options_store_a_checked_password(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """A password the x-center accepts is stored."""
    entry = await _async_setup(hass, bus)
    result = await _async_options(
        hass,
        entry,
        {
            CONF_WEB_ENABLED: True,
            CONF_WEB_PASSWORD: PASSWORD,
            CONF_WEB_HIGH_RESOLUTION_POWER: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {**WEB_POWER_ON, CONF_WEB_CONTROLS: False}


@pytest.mark.parametrize(
    ("password", "unreachable", "error"),
    [
        ("wrong", False, {"base": "invalid_auth"}),
        (PASSWORD, True, {"base": "cannot_connect"}),
        ("", False, {CONF_WEB_PASSWORD: "password_required"}),
    ],
)
async def test_options_reject_what_does_not_work(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    fake_web: type[FakeWebClient],
    password: str,
    unreachable: bool,
    error: dict[str, str],
) -> None:
    """Wrong, unreachable or missing passwords are not stored."""
    entry = await _async_setup(hass, bus)
    fake_web.unreachable = unreachable
    result = await _async_options(
        hass,
        entry,
        {
            CONF_WEB_ENABLED: True,
            CONF_WEB_PASSWORD: password,
            CONF_WEB_HIGH_RESOLUTION_POWER: False,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == error
    assert entry.options == {}


async def test_options_empty_password_keeps_stored_one(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Leaving the password empty keeps the stored one."""
    entry = await _async_setup(hass, bus, WEB_ON)
    result = await _async_options(
        hass,
        entry,
        {CONF_WEB_ENABLED: True, CONF_WEB_HIGH_RESOLUTION_POWER: True},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {**WEB_POWER_ON, CONF_WEB_CONTROLS: False}


async def test_options_switching_off_forgets_password(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Switching the web part off drops the password."""
    entry = await _async_setup(hass, bus, WEB_POWER_ON)
    result = await _async_options(
        hass,
        entry,
        {CONF_WEB_ENABLED: False, CONF_WEB_HIGH_RESOLUTION_POWER: True},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_WEB_ENABLED: False}


async def test_options_form_never_shows_the_password(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """The options form never pre-fills the password."""
    entry = await _async_setup(hass, bus, WEB_ON)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    for key in result["data_schema"].schema:
        if key == CONF_WEB_PASSWORD:
            assert key.default is vol.UNDEFINED
            assert not (key.description or {}).get("suggested_value")


# -- v1.1 --------------------------------------------------------------------


async def _async_setup_enabled(
    hass: HomeAssistant, bus: MockModbusConnection, keys: list[str]
) -> MockConfigEntry:
    """Set up with the web part on and *keys* enabled from the start."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "192.0.2.1", CONF_PORT: 502, **DEFAULT_UNIT_IDS},
        options=WEB_ON,
        unique_id="192.0.2.1_502",
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for key in keys:
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_{key}",
            config_entry=entry,
            disabled_by=None,
        )
    with patch(
        "homeassistant.components.kermi_xcenter.async_get_unit",
        side_effect=lambda _hass, _entry, _params, unit_id: bus.for_unit(unit_id),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize(("raw", "expected"), [(1.4, "1.4"), (0, STATE_UNKNOWN)])
async def test_pressure_zero_is_unknown(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    fake_web: type[FakeWebClient],
    raw: float,
    expected: str,
) -> None:
    """0 bar is no reading, never a fake empty system; the sensor starts off."""
    fake_web.values[(HEAT_PUMP_ID, web_client.DP_CHARGING_CIRCUIT_PRESSURE)] = raw
    entry = await _async_setup_enabled(hass, bus, ["web_charging_circuit_pressure"])
    assert _state(hass, entry, "web_charging_circuit_pressure") == expected
    default = next(d for d in WEB_SENSORS if d.key == "web_charging_circuit_pressure")
    assert default.entity_registry_enabled_default is False


@pytest.mark.parametrize(
    ("raw", "expected"), [(0, "none"), ("0", "none"), (3, "return_high_heating")]
)
async def test_compressor_block_state(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    fake_web: type[FakeWebClient],
    raw: Any,
    expected: str,
) -> None:
    """0 is "not blocked", the idle value, not unknown."""
    fake_web.values[(HEAT_PUMP_ID, web_client.DP_COMPRESSOR_BLOCK_STATE)] = raw
    entry = await _async_setup(hass, bus, WEB_ON)
    assert _state(hass, entry, "web_compressor_block_state") == expected


def test_compressor_block_idle_is_german_nicht_blockiert() -> None:
    """The idle state reads "Nicht blockiert" on a German installation."""
    german = json.loads(_translation_file("de").read_text(encoding="utf-8"))
    states = german["entity"]["sensor"]["web_compressor_block_state"]["state"]
    assert states["none"] == "Nicht blockiert"


async def test_high_resolution_cop(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """COP from the two-decimal web values: 4.65 / 0.97."""
    entry = await _async_setup(hass, bus, WEB_ON)
    assert float(_state(hass, entry, "web_cop")) == pytest.approx(4.65 / 0.97)
    # The Modbus COP is untouched.
    assert _state(hass, entry, "heat_pump_power_cop") == "0.0"


async def test_high_resolution_cop_unavailable_at_low_power(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """Below 0.2 kW electrical the ratio means nothing."""
    fake_web.values[(HEAT_PUMP_ID, web_client.DP_ELECTRICAL_POWER)] = 0.15
    entry = await _async_setup(hass, bus, WEB_ON)
    assert _state(hass, entry, "web_cop") == STATE_UNAVAILABLE
    assert _state(hass, entry, "web_electrical_power") == "0.15"


async def test_web_power_entities_are_separate(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """The web power sensors are new entities; the Modbus ones keep their value."""
    entry = await _async_setup(hass, bus, WEB_ON)
    assert _state(hass, entry, "web_electrical_power") == "0.97"
    assert _state(hass, entry, "heat_pump_power_electrical_power") == "0.9"
    state = hass.states.get(
        er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_web_electrical_power"
        )
    )
    assert state.attributes["unit_of_measurement"] == "kW"
    assert state.attributes["device_class"] == "power"
    assert state.attributes["state_class"] == "measurement"


async def test_diagnostics_show_raw_web_values_without_password(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Raw values by datapoint name, so an unknown entity can be explained."""
    entry = await _async_setup(hass, bus, WEB_ON)
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert result["entry"]["options"][CONF_WEB_PASSWORD] == "**REDACTED**"
    assert PASSWORD not in json.dumps(result, default=str)
    raw = result["web"]["raw"]
    assert raw["compressor_block_state"] == 9
    assert raw["error_setpoint_heating"] == "Lesen nicht erlaubt"
    assert result["modules"]["storage_heating"]["serves_heating_circuit"] is True
    assert result["modules"]["storage_hot_water"]["serves_hot_water"] is True


async def test_diagnostics_list_what_the_controller_offers(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """The catalogue names every datapoint, with values that are safe to share."""
    entry = await _async_setup(hass, bus, WEB_ON)
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    catalogue = result["web"]["catalogue"]
    _, heat_pump, circuit, _ = catalogue["devices"]
    power, serial = heat_pump["datapoints"]
    assert power["well_known_name"] == "Rubin_CurrentOutputCapacity"
    assert power["value"] == FakeWebClient.values[(HEAT_PUMP_ID, power["config_id"])]
    assert "value" not in serial
    assert circuit["datapoints"][0]["value"] == "<text>"
    assert "compressor_block_state" in catalogue["used_but_not_listed"]
    assert "thermal_power" not in catalogue["used_but_not_listed"]


async def test_polling_lists_datapoints_once(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """The first read looks the datapoints up; later ones do not."""
    entry = await _async_setup(hass, bus, WEB_ON)
    calls = fake_web.instances[-1].calls
    listed = calls.count("GetConfigsByDeviceType")
    assert listed == len(CATALOGUE)
    await entry.runtime_data.web.async_refresh()
    assert calls.count("GetConfigsByDeviceType") == listed


async def test_diagnostics_survive_an_unreachable_web_interface(
    hass: HomeAssistant, bus: MockModbusConnection, fake_web: type[FakeWebClient]
) -> None:
    """The rest of the download does not depend on the catalogue."""
    entry = await _async_setup(hass, bus, WEB_ON)
    fake_web.unreachable = True
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert "timed out" in result["web"]["catalogue"]["error"]
    assert result["web"]["raw"] is not None


# -- values that exist only where the controller lists them ------------------


@pytest.fixture
def rubin(fake_web: type[FakeWebClient]) -> Any:
    """Serve some datapoints of an x-change dynamic pro and its fresh water station."""
    listing = {
        97: [
            ("Rubin_IsDefrostingState", "Abtauen", True),
            ("Rubin_RequestedPowerHeating", "Leistungsanforderung Heizen", 2.9),
            (None, "Anzahl der Verdichterstarts", 2689),
            (None, "B12 - Heißgastemperatur", 61.6),
            (None, "Blockierung nach Abtauung", True),
        ],
        0: [("DH_SmartGridState", "SmartGrid State", 2)],
        104: [(None, "Wärmemenge", 7745), (None, "Status Zirkulationspumpe", 0)],
    }
    device_ids = {97: HEAT_PUMP_ID, 0: NULL_DEVICE_ID, 104: "id-1"}
    catalogue = copy.copy(CATALOGUE)
    fake_web.values.pop((HEAT_PUMP_ID, web_client.DP_COMPRESSOR_BLOCK_STATE))
    for kind, items in listing.items():
        catalogue[kind] = [WebDatapoint(name, wkn, name) for wkn, name, _ in items]
        for _, name, value in items:
            fake_web.values[(device_ids[kind], name.lower())] = value
            fake_web.values[(device_ids[kind], name)] = value
    devices = FakeWebClient.async_get_devices

    async def with_station(self: FakeWebClient) -> list[dict[str, Any]]:
        station = {"DeviceId": "id-1", "Address": 1, "DeviceType": 104}
        return [*await devices(self), station]

    with (
        patch.dict(CATALOGUE, catalogue),
        patch.object(FakeWebClient, "async_get_devices", with_station),
    ):
        yield fake_web


@pytest.mark.usefixtures("rubin")
async def test_extra_entities_appear_after_the_first_read(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Listed values become entities, on the device they belong to."""
    entry = await _async_setup(hass, bus, WEB_ON)
    assert _state(hass, entry, "web_requested_power_heating") == "2.9"
    assert _state(hass, entry, "web_compressor_starts") == "2689.0"
    assert _state(hass, entry, "web_smart_grid_state") == "normal"
    assert _state(hass, entry, "web_compressor_block_state") == "after_defrost"
    assert _state(hass, entry, "web_fresh_water_heat") == "7745.0"

    registry = er.async_get(hass)

    def entity(platform: str, key: str) -> er.RegistryEntry | None:
        entity_id = registry.async_get_entity_id(
            platform, DOMAIN, f"{entry.entry_id}_{key}"
        )
        return None if entity_id is None else registry.async_get(entity_id)

    defrosting = entity("binary_sensor", "web_defrosting")
    assert hass.states.get(defrosting.entity_id).state == "on"
    pump = entity("binary_sensor", "web_fresh_water_circulation_pump")
    assert hass.states.get(pump.entity_id).state == "off"
    heat = entity("sensor", "web_fresh_water_heat")
    assert heat.device_id == pump.device_id != defrosting.device_id
    # Refrigerant values are opt-in; what is not listed does not exist.
    hot_gas = entity("sensor", "web_hot_gas_temperature")
    assert hot_gas.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity("sensor", "web_suction_temperature") is None


async def test_no_extra_entities_where_none_are_listed(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """A controller without these datapoints gets no dead entities."""
    entry = await _async_setup(hass, bus, WEB_ON)
    keys = {
        item.unique_id.removeprefix(f"{entry.entry_id}_")
        for item in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    assert not keys & {description.key for description in WEB_EXTRA_SENSORS}


@pytest.mark.usefixtures("rubin")
async def test_extra_entities_wait_for_an_unreachable_web_interface(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Nothing is lost when the web interface answers only later."""
    FakeWebClient.unreachable = True
    entry = await _async_setup(hass, bus, WEB_ON)
    FakeWebClient.unreachable = False
    await entry.runtime_data.web.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entry, "web_compressor_starts") == "2689.0"
