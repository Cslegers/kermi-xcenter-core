"""Test the read-only entities added for the analysis phase.

Registers are seeded from the capture of a real x-center IFM used by the core
tests, with a few values changed so that every new entity reads something it
could not read by accident (a non-zero offset, a demanding external heat
generator). Nothing here writes.
"""

from collections.abc import Iterable
import json
from pathlib import Path
from unittest.mock import patch

from modbus_connection import ModbusProtocolError
from modbus_connection.mock import MockModbusConnection
import pytest

from homeassistant.components.kermi_xcenter import binary_sensor, number, sensor
from homeassistant.components.kermi_xcenter.binary_sensor import (
    HOT_WATER_CIRCUIT_FLAGS,
    _added_flags,
)
from homeassistant.components.kermi_xcenter.const import DEFAULT_UNIT_IDS, DOMAIN
from homeassistant.components.kermi_xcenter.sensor import (
    HOT_WATER_CIRCUIT_SETTINGS,
    UNIVERSAL,
    _storage_extra_descriptions,
)
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.typing import UNDEFINED
from tests.common import MockConfigEntry

COMPONENT = (
    Path(__file__).resolve().parents[3] / "homeassistant" / "components" / DOMAIN
)


def _translation_file(language: str) -> Path:
    """English is the component's strings.json; German sits at the repo root."""
    if language == "en":
        return COMPONENT / "strings.json"
    return COMPONENT.parents[2] / "translations" / f"{language}.json"


UNFITTED = 0xD8F1

CAPTURE: dict[int, dict[int, int]] = {
    2: {1: 0},
    40: {
        **dict.fromkeys((1, 2, 3, 50, 51, 52, 200, 250, 300, 301), 0),
        **dict.fromkeys(range(100, 112), 0),
        150: 50179,
        151: 59748,
        152: 49898,
        302: 400,
        303: 550,
    },
    50: {
        1: 360,
        2: 258,
        50: 0,
        51: 0,
        100: 0,
        101: 0,
        102: 480,
        103: 0,
        104: 500,
        150: 1,
        151: 460,
        152: 259,
        153: 1,
        154: 0,
        155: 2,
        156: 0,
        157: 1,
        158: 180,
        159: 160,
        160: 220,
        161: 200,
        162: 0,
        163: 0,
        200: 100,
        201: 2,
        202: 0,
        203: 1,
        250: 360,
        251: UNFITTED,
        252: 460,
        253: UNFITTED,
        254: 215,
        255: 180,
        300: 23339,
        301: 301,
    },
    51: {
        1: 0,
        2: 0,
        50: 0,
        51: 0,
        100: 442,
        101: 480,
        102: 480,
        103: 1,
        104: 500,
        150: 9,
        151: 0,
        152: 350,
        153: 0,
        154: 0,
        155: 2,
        156: 15,
        157: 0,
        158: 180,
        159: 160,
        160: 220,
        161: 200,
        162: 1,
        163: 0,
        200: 0,
        201: 0,
        202: 300,
        203: 3,
        250: 444,
        251: UNFITTED,
        252: UNFITTED,
        253: UNFITTED,
        254: 0,
        255: 0,
        300: 0,
        301: 577,
    },
}

UNIVERSAL_REGISTERS: dict[int, int] = {
    150: 2,
    151: 215,
    152: 220,
    153: 2,
    154: 1,
    155: 1,
    156: -10 & 0xFFFF,
    157: 2,
    158: 180,
    159: 160,
    160: 220,
    161: 200,
    162: 0,
    163: 1,
    250: 301,
    251: UNFITTED,
    252: 0,
    253: 199,
    300: 1234,
}

# What each new entity must read from the capture above.
EXPECTED: dict[tuple[str, str], str] = {
    # Heating storage module (unit 50).
    ("sensor", "storage_heating_storage_cooling_temperature"): "0.0",
    ("sensor", "storage_heating_storage_cooling_setpoint"): "0.0",
    ("sensor", "storage_heating_hot_water_temperature_actual"): "45.5",
    ("sensor", "storage_heating_hot_water_setpoint"): "0.0",
    ("sensor", "storage_heating_hot_water_constant_setpoint"): "48.0",
    ("sensor", "storage_heating_hot_water_boost_setpoint"): "50.0",
    ("sensor", "storage_heating_heating_circuit_status"): "heating",
    ("sensor", "storage_heating_heating_circuit_temperature_actual"): "46.0",
    ("sensor", "storage_heating_heating_circuit_setpoint"): "25.9",
    ("sensor", "storage_heating_heating_circuit_operating_mode"): "heating",
    ("sensor", "storage_heating_heating_circuit_operating_type"): "auto",
    ("sensor", "storage_heating_heating_circuit_energy_mode"): "normal",
    ("sensor", "storage_heating_heating_circuit_season_selection"): "heating",
    ("sensor", "storage_heating_external_heat_generator_heating_status"): "demand",
    ("sensor", "storage_heating_external_heat_generator_heating_mode"): "both",
    ("sensor", "storage_heating_external_heat_generator_hot_water_status"): (
        "no_demand"
    ),
    ("sensor", "storage_heating_external_heat_generator_hot_water_mode"): (
        "heat_pump_only"
    ),
    ("sensor", "storage_heating_sensors_outdoor_temperature"): "21.5",
    ("binary_sensor", "storage_heating_hot_water_boost_active"): "off",
    # Hot water storage module (unit 51).
    ("sensor", "storage_hot_water_storage_cooling_temperature"): "0.0",
    ("sensor", "storage_hot_water_storage_cooling_setpoint"): "0.0",
    ("sensor", "storage_hot_water_hot_water_temperature_actual"): "44.2",
    ("sensor", "storage_hot_water_hot_water_setpoint"): "48.0",
    ("sensor", "storage_hot_water_hot_water_constant_setpoint"): "48.0",
    ("sensor", "storage_hot_water_hot_water_boost_setpoint"): "50.0",
    ("sensor", "storage_hot_water_heating_circuit_status"): "safety_state",
    ("sensor", "storage_hot_water_heating_circuit_temperature_actual"): "30.0",
    ("sensor", "storage_hot_water_heating_circuit_setpoint"): "35.0",
    ("sensor", "storage_hot_water_heating_circuit_operating_mode"): "off",
    ("sensor", "storage_hot_water_heating_circuit_operating_type"): "auto",
    ("sensor", "storage_hot_water_heating_circuit_energy_mode"): "normal",
    ("sensor", "storage_hot_water_heating_circuit_season_selection"): "auto",
    ("sensor", "storage_hot_water_heating_circuit_curve_offset"): "1.5",
    ("sensor", "storage_hot_water_heating_circuit_summer_threshold"): "18.0",
    ("sensor", "storage_hot_water_heating_circuit_winter_threshold"): "16.0",
    ("sensor", "storage_hot_water_heating_circuit_cooling_on_threshold"): "22.0",
    ("sensor", "storage_hot_water_heating_circuit_cooling_off_threshold"): "20.0",
    ("sensor", "storage_hot_water_external_heat_generator_heating_status"): (
        "no_demand"
    ),
    ("sensor", "storage_hot_water_external_heat_generator_heating_mode"): "auto",
    ("sensor", "storage_hot_water_external_heat_generator_hot_water_status"): (
        "demand_auto_parallel"
    ),
    ("sensor", "storage_hot_water_external_heat_generator_hot_water_mode"): (
        "secondary_only"
    ),
    ("sensor", "storage_hot_water_sensors_outdoor_temperature"): "0.0",
    ("binary_sensor", "storage_hot_water_hot_water_boost_active"): "on",
    ("binary_sensor", "storage_hot_water_heating_circuit_summer_mode"): "on",
    ("binary_sensor", "storage_hot_water_heating_circuit_cooling_mode"): "off",
}

# On the capture as recorded, unit 50 runs no hot water tank (its hot water
# block reads 0 °C) and unit 51 no heating circuit (its flow reads 0 °C). These
# entities are not created there; the table above reads them from a bus where
# every module serves both, see ``_bus(serve_all=True)``.
NOT_SERVED: set[tuple[str, str]] = {
    ("sensor", "storage_heating_hot_water_temperature_actual"),
    ("sensor", "storage_heating_hot_water_setpoint"),
    ("sensor", "storage_heating_hot_water_constant_setpoint"),
    ("sensor", "storage_heating_hot_water_boost_setpoint"),
    ("binary_sensor", "storage_heating_hot_water_boost_active"),
    ("sensor", "storage_hot_water_heating_circuit_status"),
    ("sensor", "storage_hot_water_heating_circuit_temperature_actual"),
    ("sensor", "storage_hot_water_heating_circuit_setpoint"),
    ("sensor", "storage_hot_water_heating_circuit_operating_mode"),
    ("sensor", "storage_hot_water_heating_circuit_operating_type"),
    ("sensor", "storage_hot_water_heating_circuit_energy_mode"),
    ("sensor", "storage_hot_water_heating_circuit_season_selection"),
    ("sensor", "storage_hot_water_heating_circuit_curve_offset"),
    ("sensor", "storage_hot_water_heating_circuit_summer_threshold"),
    ("sensor", "storage_hot_water_heating_circuit_winter_threshold"),
    ("sensor", "storage_hot_water_heating_circuit_cooling_on_threshold"),
    ("sensor", "storage_hot_water_heating_circuit_cooling_off_threshold"),
    ("sensor", "storage_hot_water_sensors_outdoor_temperature"),
    ("binary_sensor", "storage_hot_water_heating_circuit_summer_mode"),
    ("binary_sensor", "storage_hot_water_heating_circuit_cooling_mode"),
}

# Entities that existed before and duplicated a function on the wrong module:
# the heating module's water heater and the hot water module's heating circuit.
REMOVED_DUPLICATES = {"storage_heating_hot_water", "storage_hot_water_heating_circuit"}

# New entities that start enabled: the circuit's actual and target flow.
ENABLED_BY_DEFAULT = {
    ("sensor", "storage_heating_heating_circuit_temperature_actual"),
    ("sensor", "storage_heating_heating_circuit_setpoint"),
}

EXPECTED_UNIVERSAL: dict[tuple[str, str], str] = {
    ("sensor", "universal_module_heating_circuit_status"): "cooling",
    ("sensor", "universal_module_heating_circuit_temperature_actual"): "21.5",
    ("sensor", "universal_module_heating_circuit_setpoint"): "22.0",
    ("sensor", "universal_module_heating_circuit_operating_mode"): "cooling",
    ("sensor", "universal_module_heating_circuit_operating_type"): "heating",
    ("sensor", "universal_module_heating_circuit_energy_mode"): "eco",
    ("sensor", "universal_module_heating_circuit_season_selection"): "cooling",
    ("sensor", "universal_module_sensors_t1"): "30.1",
    ("sensor", "universal_module_sensors_t2"): STATE_UNKNOWN,
    ("sensor", "universal_module_sensors_t3"): "0.0",
    ("sensor", "universal_module_sensors_t4"): "19.9",
    ("sensor", "universal_module_operating_hours_circuit_pump"): "123.4",
}

# Every entity the integration created before this change, as created on a
# fresh installation with the default device names. Captured from main; these
# are the entity IDs on the live installation too.
BASELINE: dict[str, str] = json.loads(
    (Path(__file__).parent / "baseline_entities.json").read_text()
)


def _bus(
    *, with_universal: bool = False, serve_all: bool = False
) -> MockModbusConnection:
    """Return a mock controller carrying the capture.

    With *serve_all*, unit 50 also runs a hot water tank and unit 51 a heating
    circuit, so every new entity exists.
    """
    connection = MockModbusConnection()
    for unit_id, registers in CAPTURE.items():
        unit = connection.for_unit(unit_id)
        for address, value in registers.items():
            unit.holding[address] = value
    if serve_all:
        connection.for_unit(50).holding[100] = 455
        connection.for_unit(51).holding[151] = 300
    universal = connection.for_unit(30)
    if with_universal:
        for address, value in UNIVERSAL_REGISTERS.items():
            universal.holding[address] = value
    else:
        # A real controller answers an absent module with a truncated frame.
        for address in (150, 250, 300):
            universal.fail_read(
                address, ModbusProtocolError("Invalid response PDU length")
            )
    return connection


async def _async_setup(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    *,
    enable: Iterable[tuple[str, str]] = (),
) -> MockConfigEntry:
    """Set the integration up against *bus*, opting in to *enable*."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "192.0.2.1", CONF_PORT: 502, **DEFAULT_UNIT_IDS},
        unique_id="192.0.2.1_502",
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for platform, key in enable:
        # A registry entry created up front keeps a disabled-by-default entity on.
        registry.async_get_or_create(
            platform,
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


def _entity_id(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str
) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{key}"
    )


# -- every new field ---------------------------------------------------------


@pytest.mark.parametrize(("platform_key", "expected"), list(EXPECTED.items()))
async def test_new_field_reads_capture(
    hass: HomeAssistant, platform_key: tuple[str, str], expected: str
) -> None:
    """Each new entity, once enabled, shows its register's decoded value."""
    entry = await _async_setup(hass, _bus(serve_all=True), enable=[platform_key])
    entity_id = _entity_id(hass, entry, *platform_key)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected


@pytest.mark.parametrize(("platform_key", "expected"), list(EXPECTED_UNIVERSAL.items()))
async def test_universal_module_field(
    hass: HomeAssistant, platform_key: tuple[str, str], expected: str
) -> None:
    """A fitted universal module gets the same circuit view and its inputs."""
    entry = await _async_setup(hass, _bus(with_universal=True), enable=[platform_key])
    entity_id = _entity_id(hass, entry, *platform_key)
    assert entity_id is not None
    assert hass.states.get(entity_id).state == expected


async def test_expected_covers_every_new_description() -> None:
    """The tables above test every entity this change adds, no more, no less."""
    storage = [
        *_storage_extra_descriptions("storage_heating"),
        *_storage_extra_descriptions("storage_hot_water"),
        *HOT_WATER_CIRCUIT_SETTINGS,
    ]
    binary = [
        *_added_flags("storage_heating"),
        *_added_flags("storage_hot_water"),
        *HOT_WATER_CIRCUIT_FLAGS,
    ]
    added = {("sensor", d.key) for d in storage} | {
        ("binary_sensor", d.key) for d in binary
    }
    assert added == set(EXPECTED)
    assert {("sensor", d.key) for d in UNIVERSAL} == set(EXPECTED_UNIVERSAL)


# -- defaults ----------------------------------------------------------------


async def test_new_entities_are_disabled_diagnostics(hass: HomeAssistant) -> None:
    """New entities start disabled and diagnostic, but for the circuit's flow."""
    entry = await _async_setup(hass, _bus())
    registry = er.async_get(hass)
    for platform, key in set(EXPECTED) - NOT_SERVED - ENABLED_BY_DEFAULT:
        entity_id = _entity_id(hass, entry, platform, key)
        assert entity_id is not None, key
        registered = registry.async_get(entity_id)
        assert registered.disabled_by is er.RegistryEntryDisabler.INTEGRATION, key
        assert registered.entity_category is EntityCategory.DIAGNOSTIC, key
        assert hass.states.get(entity_id) is None, key


async def test_circuit_flow_is_enabled_by_default(hass: HomeAssistant) -> None:
    """The heating circuit's actual and target flow show without opting in."""
    entry = await _async_setup(hass, _bus())
    registry = er.async_get(hass)
    for platform, key in ENABLED_BY_DEFAULT:
        registered = registry.async_get(_entity_id(hass, entry, platform, key))
        assert registered.disabled_by is None, key
        assert registered.entity_category is None, key


async def test_unserved_functions_get_no_entities(hass: HomeAssistant) -> None:
    """Hot water entities only on the tank's module, circuit ones on the circuit's.

    On the live installation unit 50 reports a hot water block at 0 °C and unit
    51 a heating circuit at 0 °C; neither is used.
    """
    entry = await _async_setup(hass, _bus())
    for platform, key in NOT_SERVED:
        assert _entity_id(hass, entry, platform, key) is None, key
    for platform, key in set(EXPECTED) - NOT_SERVED:
        assert _entity_id(hass, entry, platform, key) is not None, key
    assert _entity_id(hass, entry, "water_heater", "storage_heating_hot_water") is None
    assert (
        _entity_id(hass, entry, "climate", "storage_hot_water_heating_circuit") is None
    )
    assert _entity_id(hass, entry, "water_heater", "storage_hot_water_hot_water")
    assert _entity_id(hass, entry, "climate", "storage_heating_heating_circuit")


async def test_averaged_outdoor_unknown_without_circuit(hass: HomeAssistant) -> None:
    """A module without a heating circuit reads its averaged outdoor value as 0."""
    keys = [
        ("sensor", "storage_heating_sensors_outdoor_temperature_averaged"),
        ("sensor", "storage_hot_water_sensors_outdoor_temperature_averaged"),
    ]
    entry = await _async_setup(hass, _bus(), enable=keys)
    heating, hot_water = (_entity_id(hass, entry, *key) for key in keys)
    assert hass.states.get(heating).state == "18.0"
    assert hass.states.get(hot_water).state == STATE_UNKNOWN


async def test_universal_entities_absent_without_module(hass: HomeAssistant) -> None:
    """No universal module, no universal entities."""
    entry = await _async_setup(hass, _bus())
    for platform, key in EXPECTED_UNIVERSAL:
        assert _entity_id(hass, entry, platform, key) is None


# -- existing entities -------------------------------------------------------


async def test_existing_entities_unchanged(hass: HomeAssistant) -> None:
    """Every entity that existed keeps its unique ID and its entity ID."""
    entry = await _async_setup(hass, _bus())
    registry = er.async_get(hass)
    created = {
        item.unique_id.removeprefix(f"{entry.entry_id}_"): item.entity_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    kept = {
        key: value for key, value in BASELINE.items() if key not in REMOVED_DUPLICATES
    }
    assert {key: created.get(key) for key in kept} == kept
    assert not REMOVED_DUPLICATES & set(created)
    # Every other entity is one added since.
    assert set(created) - set(BASELINE) == {
        key for _, key in set(EXPECTED) - NOT_SERVED
    }


async def test_module_devices_hang_off_the_heat_pump(hass: HomeAssistant) -> None:
    """Module devices link to the heat pump by its device registry id."""
    entry = await _async_setup(hass, _bus())
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    (hub,) = [d for d in devices if (DOMAIN, entry.entry_id) in d.identifiers]
    modules = [d for d in devices if d is not hub]
    assert hub.via_device_id is None
    assert modules
    assert {d.via_device_id for d in modules} == {hub.id}


# -- the unfitted-sensor sentinel --------------------------------------------


@pytest.mark.parametrize(
    "platform_key",
    [
        # An input that already had an entity.
        ("sensor", "storage_heating_sensors_t2"),
        # A field that is new with this change.
        ("sensor", "storage_heating_storage_cooling_temperature"),
    ],
)
async def test_unfitted_sensor_is_unknown(
    hass: HomeAssistant, platform_key: tuple[str, str]
) -> None:
    """0xD8F1 (-999.9 °C) becomes unknown, never a temperature."""
    bus = _bus()
    bus.for_unit(50).holding[50] = UNFITTED
    entry = await _async_setup(hass, bus, enable=[platform_key])
    state = hass.states.get(_entity_id(hass, entry, *platform_key))
    assert state.state == STATE_UNKNOWN


# -- names -------------------------------------------------------------------


async def _async_setup_named(
    hass: HomeAssistant, enable: Iterable[tuple[str, str]]
) -> MockConfigEntry:
    """Set up, then enable *enable* and reload.

    Enabling after the first setup lets the entities register under the name
    Home Assistant gives them, as they would on a real installation.
    """
    bus = _bus()
    entry = await _async_setup(hass, bus)
    registry = er.async_get(hass)
    for platform, key in enable:
        registry.async_update_entity(
            _entity_id(hass, entry, platform, key), disabled_by=None
        )
    with patch(
        "homeassistant.components.kermi_xcenter.async_get_unit",
        side_effect=lambda _hass, _entry, _params, unit_id: bus.for_unit(unit_id),
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_new_entities_are_named_in_english(hass: HomeAssistant) -> None:
    """An English installation shows the English names."""
    entry = await _async_setup_named(
        hass, [("sensor", "storage_heating_heating_circuit_setpoint")]
    )
    setpoint = _entity_id(
        hass, entry, "sensor", "storage_heating_heating_circuit_setpoint"
    )
    assert setpoint == "sensor.heating_storage_heating_circuit_setpoint"
    assert hass.states.get(setpoint).name == "Heating storage Heating circuit setpoint"


def _keys(tree: dict, prefix: str = "") -> set[str]:
    keys = set()
    for key, value in tree.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            keys |= _keys(value, f"{path}.")
        else:
            keys.add(path)
    return keys


def _all_descriptions() -> dict[str, list]:
    """Every entity description of every platform, for any installation."""
    storage = ("storage_heating", "storage_hot_water")
    return {
        "sensor": [
            *sensor.HEAT_PUMP,
            *sensor.PV_FEED,
            *(d for m in storage for d in sensor._storage_descriptions(m)),  # noqa: SLF001
            *(d for m in storage for d in sensor._storage_extra_descriptions(m)),  # noqa: SLF001
            *sensor.HOT_WATER_CIRCUIT_SETTINGS,
            *sensor.UNIVERSAL,
            *sensor.WEB_SENSORS,
            *sensor.WEB_EXTRA_SENSORS,
        ],
        "binary_sensor": [
            *binary_sensor.BINARY_SENSORS,
            binary_sensor.PV_FEED_MISMATCH,
            *binary_sensor._circuit_flags("storage_heating"),  # noqa: SLF001
            *(d for m in storage for d in binary_sensor._added_flags(m)),  # noqa: SLF001
            *binary_sensor.HOT_WATER_CIRCUIT_FLAGS,
            *binary_sensor.WEB_EXTRA_FLAGS,
        ],
        "number": [*number.NUMBERS, *number._circuit_descriptions("storage_heating")],  # noqa: SLF001
    }


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_entity_is_named_by_translation(language: str) -> None:
    """No entity carries a fixed English name; each key resolves in both languages."""
    strings = json.loads(_translation_file(language).read_text())
    for platform, items in _all_descriptions().items():
        for description in items:
            assert description.name in (None, UNDEFINED), description.key
            entry = strings["entity"][platform][description.translation_key]
            assert entry["name"], (language, description.translation_key)
            for option in description.__dict__.get("options") or ():
                assert entry["state"][option], (language, option)
    for platform, key in (
        ("climate", "heating_circuit"),
        ("water_heater", "hot_water"),
    ):
        assert strings["entity"][platform][key]["name"]
    for module in (
        "storage_heating",
        "storage_hot_water",
        "universal_module",
        "pv_feed",
        "fresh_water",
    ):
        assert strings["device"][module]["name"]
