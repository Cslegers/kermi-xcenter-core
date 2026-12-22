"""Sensor platform — measurements, efficiency figures and run time counters.

Setpoints that can be changed live on the climate, water heater and number
entities; what remains here is read-only.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import IntEnum
from typing import Any

from kermi_xcenter_modbus import (
    EnergyMode,
    ExternalHeatGeneratorMode,
    ExternalHeatGeneratorStatus,
    HeatingCircuitStatus,
    HeatPumpStatus,
    OperatingMode,
    OperatingType,
    SeasonSelection,
)
from kermi_xcenter_modbus.web_client import (
    COOLING_CURVE_OUTDOOR,
    HEATING_CURVE_OUTDOOR,
    AlarmLevel,
    CompressorBlockState,
    HeatingMode,
    WebReading,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KermiConfigEntry, KermiCoordinator
from .entity import (
    HEATING_CIRCUIT,
    HOT_WATER,
    KermiEntity,
    KermiWebEntity,
    async_add_web_extras,
    module_serves,
)
from .web import KermiWebCoordinator

_STATE_OPTIONS = [state.name.lower() for state in HeatPumpStatus]


def _options(enum_type: type[IntEnum]) -> list[str]:
    """Return the enum sensor options for *enum_type*: its member names."""
    return [member.name.lower() for member in enum_type]


@dataclass(frozen=True, kw_only=True)
class KermiSensorDescription(SensorEntityDescription):
    """Describes a sensor reading one attribute of one sub-system."""

    module: str
    component: str
    attribute: str
    serves: str | None = None
    """Create the sensor only where its module serves this function."""
    value_serves: str | None = None
    """Report unknown where its module does not serve this function."""


def _serving(
    function: str, descriptions: tuple[KermiSensorDescription, ...]
) -> tuple[KermiSensorDescription, ...]:
    return tuple(replace(d, serves=function) for d in descriptions)


def _temperature(
    module: str,
    component: str,
    attribute: str,
    translation_key: str,
    *,
    enabled: bool = True,
    diagnostic: bool = True,
) -> KermiSensorDescription:
    return KermiSensorDescription(
        key=f"{module}_{component}_{attribute}",
        translation_key=translation_key,
        module=module,
        component=component,
        attribute=attribute,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        entity_registry_enabled_default=enabled,
    )


def _power(
    module: str,
    component: str,
    attribute: str,
    translation_key: str,
    *,
    enabled: bool = True,
) -> KermiSensorDescription:
    return KermiSensorDescription(
        key=f"{module}_{component}_{attribute}",
        translation_key=translation_key,
        module=module,
        component=component,
        attribute=attribute,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_registry_enabled_default=enabled,
    )


def _cop(
    module: str,
    component: str,
    attribute: str,
    translation_key: str,
    *,
    enabled: bool = True,
) -> KermiSensorDescription:
    """A coefficient of performance: a ratio, so no unit and no device class."""
    return KermiSensorDescription(
        key=f"{module}_{component}_{attribute}",
        translation_key=translation_key,
        module=module,
        component=component,
        attribute=attribute,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_registry_enabled_default=enabled,
    )


def _hours(
    module: str, component: str, attribute: str, translation_key: str
) -> KermiSensorDescription:
    return KermiSensorDescription(
        key=f"{module}_{component}_{attribute}",
        translation_key=translation_key,
        module=module,
        component=component,
        attribute=attribute,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
    )


HEAT_PUMP: tuple[KermiSensorDescription, ...] = (
    _temperature(
        "heat_pump",
        "energy_source",
        "outdoor_temperature",
        "outdoor_temperature",
        diagnostic=False,
    ),
    _temperature("heat_pump", "energy_source", "exit_temperature", "source_outlet"),
    _temperature("heat_pump", "energy_source", "inlet_temperature", "source_inlet"),
    _temperature(
        "heat_pump", "charging_circuit", "flow_temperature", "flow_temperature"
    ),
    _temperature(
        "heat_pump", "charging_circuit", "return_temperature", "return_temperature"
    ),
    KermiSensorDescription(
        key="heat_pump_charging_circuit_flow_rate",
        translation_key="flow_rate",
        module="heat_pump",
        component="charging_circuit",
        attribute="flow_rate",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    _cop("heat_pump", "power", "cop", "cop"),
    _cop("heat_pump", "power", "cop_heating", "cop_heating", enabled=False),
    _cop("heat_pump", "power", "cop_hot_water", "cop_hot_water", enabled=False),
    _cop("heat_pump", "power", "cop_cooling", "cop_cooling", enabled=False),
    _power("heat_pump", "power", "thermal_power", "thermal_power"),
    _power("heat_pump", "power", "electrical_power", "electrical_power"),
    _power(
        "heat_pump",
        "power",
        "thermal_power_heating",
        "thermal_power_heating",
        enabled=False,
    ),
    _power(
        "heat_pump",
        "power",
        "thermal_power_hot_water",
        "thermal_power_hot_water",
        enabled=False,
    ),
    _power(
        "heat_pump",
        "power",
        "thermal_power_cooling",
        "thermal_power_cooling",
        enabled=False,
    ),
    _power(
        "heat_pump",
        "power",
        "electrical_power_heating",
        "electrical_power_heating",
        enabled=False,
    ),
    _power(
        "heat_pump",
        "power",
        "electrical_power_hot_water",
        "electrical_power_hot_water",
        enabled=False,
    ),
    _power(
        "heat_pump",
        "power",
        "electrical_power_cooling",
        "electrical_power_cooling",
        enabled=False,
    ),
    _hours("heat_pump", "operating_hours", "compressor", "compressor_run_time"),
    _hours("heat_pump", "operating_hours", "fan", "fan_run_time"),
    _hours(
        "heat_pump",
        "operating_hours",
        "storage_loading_pump",
        "storage_pump_run_time",
    ),
    KermiSensorDescription(
        key="heat_pump_status_state",
        translation_key="heat_pump_status_state",
        module="heat_pump",
        component="status",
        attribute="state",
        device_class=SensorDeviceClass.ENUM,
        options=_STATE_OPTIONS,
    ),
)

_STORAGE_SENSORS: tuple[tuple[str, str, str], ...] = (
    ("storage", "heating_temperature", "heating_store"),
    ("storage", "heating_setpoint", "heating_store_setpoint"),
    ("sensors", "t1", "sensor_t1"),
    ("sensors", "t2", "sensor_t2"),
    ("sensors", "t3", "sensor_t3"),
    ("sensors", "t4", "sensor_t4"),
    ("sensors", "outdoor_temperature_averaged", "averaged_outdoor_temperature"),
)


def _storage_descriptions(module: str) -> tuple[KermiSensorDescription, ...]:
    """Build the sensor set for one storage module.

    A module without a heating circuit reads its averaged outdoor temperature
    as 0 °C; that sensor existed before this was known, so it stays and shows
    unknown there instead.
    """
    return (
        *(
            replace(
                _temperature(module, component, attribute, key, enabled=False),
                value_serves=HEATING_CIRCUIT
                if attribute == "outdoor_temperature_averaged"
                else None,
            )
            for component, attribute, key in _STORAGE_SENSORS
        ),
        _hours(module, "operating_hours", "circuit_pump", "circuit_pump_run_time"),
        _hours(
            module,
            "operating_hours",
            "external_heat_generator",
            "external_heat_generator_run_time",
        ),
    )


# -- Added for the analysis phase ---------------------------------------------
#
# Everything below reads fields the library already polls; none of it adds a
# read or a write. The entities are named through translation keys so they
# carry a German and an English name, and, being diagnostic, start disabled.


def _diag_temperature(
    module: str, component: str, attribute: str, translation_key: str
) -> KermiSensorDescription:
    return KermiSensorDescription(
        key=f"{module}_{component}_{attribute}",
        translation_key=translation_key,
        module=module,
        component=component,
        attribute=attribute,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    )


def _diag_enum(
    module: str,
    component: str,
    attribute: str,
    translation_key: str,
    enum_type: type[IntEnum],
) -> KermiSensorDescription:
    return KermiSensorDescription(
        key=f"{module}_{component}_{attribute}",
        translation_key=translation_key,
        module=module,
        component=component,
        attribute=attribute,
        device_class=SensorDeviceClass.ENUM,
        options=_options(enum_type),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    )


def _diag_hours(
    module: str, component: str, attribute: str, translation_key: str
) -> KermiSensorDescription:
    return KermiSensorDescription(
        key=f"{module}_{component}_{attribute}",
        translation_key=translation_key,
        module=module,
        component=component,
        attribute=attribute,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    )


def _circuit_descriptions(module: str) -> tuple[KermiSensorDescription, ...]:
    """Read-only view of one module's heating circuit.

    The climate entity carries these values too, but only as its state and
    attributes; as sensors they are recorded as their own time series.
    """
    circuit = HEATING_CIRCUIT
    return _serving(
        HEATING_CIRCUIT,
        (
            _diag_enum(
                module, circuit, "status", "circuit_status", HeatingCircuitStatus
            ),
            # The circuit's actual and target flow are what the curve produces:
            # wanted on every installation, so enabled and not diagnostic.
            replace(
                _diag_temperature(
                    module, circuit, "temperature_actual", "circuit_temperature"
                ),
                entity_category=None,
                entity_registry_enabled_default=True,
            ),
            replace(
                _diag_temperature(module, circuit, "setpoint", "circuit_setpoint"),
                entity_category=None,
                entity_registry_enabled_default=True,
            ),
            _diag_enum(
                module,
                circuit,
                "operating_mode",
                "circuit_operating_mode",
                OperatingMode,
            ),
            _diag_enum(
                module,
                circuit,
                "operating_type",
                "circuit_operating_type",
                OperatingType,
            ),
            _diag_enum(
                module, circuit, "energy_mode", "circuit_energy_mode", EnergyMode
            ),
            _diag_enum(
                module,
                circuit,
                "season_selection",
                "circuit_season_selection",
                SeasonSelection,
            ),
        ),
    )


def _circuit_settings(module: str) -> tuple[KermiSensorDescription, ...]:
    """Read-only curve offset and thresholds, for a circuit with no numbers."""
    circuit = HEATING_CIRCUIT
    return _serving(
        HEATING_CIRCUIT,
        (
            KermiSensorDescription(
                key=f"{module}_{circuit}_curve_offset",
                translation_key="circuit_curve_offset",
                module=module,
                component=circuit,
                attribute="curve_offset",
                native_unit_of_measurement=UnitOfTemperature.KELVIN,
                suggested_display_precision=1,
                entity_category=EntityCategory.DIAGNOSTIC,
                entity_registry_enabled_default=False,
            ),
            *(
                _diag_temperature(module, circuit, attribute, f"circuit_{attribute}")
                for attribute in (
                    "summer_threshold",
                    "winter_threshold",
                    "cooling_on_threshold",
                    "cooling_off_threshold",
                )
            ),
        ),
    )


def _storage_extra_descriptions(module: str) -> tuple[KermiSensorDescription, ...]:
    """Storage module fields that had no entity of their own."""
    generator = "external_heat_generator"
    return (
        _diag_temperature(module, "storage", "cooling_temperature", "cooling_store"),
        _diag_temperature(
            module, "storage", "cooling_setpoint", "cooling_store_setpoint"
        ),
        *_serving(
            HOT_WATER,
            (
                _diag_temperature(
                    module, "hot_water", "temperature_actual", "hot_water_temperature"
                ),
                _diag_temperature(
                    module, "hot_water", "setpoint", "hot_water_setpoint"
                ),
                _diag_temperature(
                    module,
                    "hot_water",
                    "constant_setpoint",
                    "hot_water_constant_setpoint",
                ),
                _diag_temperature(
                    module, "hot_water", "boost_setpoint", "hot_water_boost_setpoint"
                ),
            ),
        ),
        *_circuit_descriptions(module),
        _diag_enum(
            module,
            generator,
            "heating_status",
            "external_heat_generator_heating_status",
            ExternalHeatGeneratorStatus,
        ),
        _diag_enum(
            module,
            generator,
            "heating_mode",
            "external_heat_generator_heating_mode",
            ExternalHeatGeneratorMode,
        ),
        _diag_enum(
            module,
            generator,
            "hot_water_status",
            "external_heat_generator_hot_water_status",
            ExternalHeatGeneratorStatus,
        ),
        _diag_enum(
            module,
            generator,
            "hot_water_mode",
            "external_heat_generator_hot_water_mode",
            ExternalHeatGeneratorMode,
        ),
        # The module's own outdoor input feeds its heating circuit; a module
        # without one reads 0 °C here.
        *_serving(
            HEATING_CIRCUIT,
            (
                _diag_temperature(
                    module,
                    "sensors",
                    "outdoor_temperature",
                    "module_outdoor_temperature",
                ),
            ),
        ),
    )


# The hot water module's circuit has no number entities, so its curve offset
# and thresholds are shown read-only. The heating module's stay numbers.
HOT_WATER_CIRCUIT_SETTINGS = _circuit_settings("storage_hot_water")

UNIVERSAL: tuple[KermiSensorDescription, ...] = (
    *_circuit_descriptions("universal_module"),
    *(
        _diag_temperature(
            "universal_module", "sensors", f"t{index}", f"sensor_t{index}"
        )
        for index in range(1, 5)
    ),
    _diag_hours(
        "universal_module", "operating_hours", "circuit_pump", "circuit_pump_run_time"
    ),
)


# Reported in whole watts, unlike the heat pump's kilowatt figures.
PV_FEED: tuple[KermiSensorDescription, ...] = (
    KermiSensorDescription(
        key="heat_pump_pv_modulation_power",
        translation_key="photovoltaic_modulation_power",
        module="heat_pump",
        component="pv_modulation",
        attribute="power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KermiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors for the modules this installation has."""
    coordinator = entry.runtime_data
    descriptions = [
        *HEAT_PUMP,
        *PV_FEED,
        *_storage_descriptions("storage_heating"),
        *_storage_descriptions("storage_hot_water"),
        *_storage_extra_descriptions("storage_heating"),
        *_storage_extra_descriptions("storage_hot_water"),
        *HOT_WATER_CIRCUIT_SETTINGS,
        *UNIVERSAL,
    ]
    device = coordinator.device
    async_add_entities(
        KermiSensor(coordinator, description)
        for description in descriptions
        if getattr(device, description.module, None) is not None
        and (
            description.serves is None
            or module_serves(device, description.module, description.serves)
        )
    )
    if coordinator.web is not None:
        async_add_entities(
            KermiWebSensor(coordinator.web, description)
            for description in WEB_SENSORS
            if getattr(coordinator.device, description.module, None) is not None
        )
    async_add_web_extras(
        entry,
        async_add_entities,
        WEB_EXTRA_SENSORS,
        lambda description: description.extra,
        KermiWebSensor,
    )


class KermiSensor(KermiEntity, SensorEntity):
    """One reading from the x-center."""

    entity_description: KermiSensorDescription

    def __init__(
        self, coordinator: KermiCoordinator, description: KermiSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(
            coordinator, description, description.module, description.component
        )

    @property
    def _uses_web_power(self) -> bool:
        """Whether this power sensor takes its value from the web interface."""
        description = self.entity_description
        return (
            self.coordinator.high_resolution_power
            and self.coordinator.web is not None
            and description.module == "heat_pump"
            and description.component == "power"
            and description.attribute in WebReading.POWER_FIELDS
        )

    async def async_added_to_hass(self) -> None:
        """Also follow the web interface when it supplies this sensor's value."""
        await super().async_added_to_hass()
        if self._uses_web_power:
            assert self.coordinator.web is not None
            self.async_on_remove(
                self.coordinator.web.async_add_listener(self._handle_coordinator_update)
            )

    def _web_power(self) -> float | None:
        """The 0.01 kW web value, or None to fall back to Modbus."""
        web = self.coordinator.web
        if web is None or not web.last_update_success or web.data is None:
            return None
        return getattr(web.data, self.entity_description.attribute, None)

    @property
    def native_value(self) -> float | int | str | None:
        """Return the current value.

        With the high-resolution option on, the power sensors report the web
        interface's 0.01 kW figure and fall back to the truncated Modbus one
        whenever the web interface has no current value. The entity, and so
        its statistics, stay the same either way.
        """
        if self._uses_web_power and (web_value := self._web_power()) is not None:
            return web_value
        description = self.entity_description
        if description.value_serves is not None and not module_serves(
            self.coordinator.device, description.module, description.value_serves
        ):
            return None
        value = self._value(description.attribute)
        if isinstance(value, IntEnum):
            return value.name.lower()
        return value


# -- web interface (optional, read-only) -------------------------------------


@dataclass(frozen=True, kw_only=True)
class KermiWebSensorDescription(SensorEntityDescription):
    """Describes a sensor fed by the web interface."""

    module: str
    value_fn: Callable[[WebReading], Any]
    available_fn: Callable[[WebReading], bool] | None = None
    """When set, the sensor is unavailable while this returns False."""


def _web_enum(value: IntEnum | None) -> str | None:
    return None if value is None else value.name.lower()


def _curve_descriptions(
    *, cooling: bool, enabled: bool
) -> tuple[KermiWebSensorDescription, ...]:
    """One sensor per curve point, so a changed curve shows in the history."""
    kind = "cooling" if cooling else "heating"
    outdoor_points = COOLING_CURVE_OUTDOOR if cooling else HEATING_CURVE_OUTDOOR
    return tuple(
        KermiWebSensorDescription(
            key=f"web_{kind}_curve_{'minus_' if outdoor < 0 else ''}{abs(outdoor)}",
            translation_key=f"web_{kind}_curve_point",
            translation_placeholders={"index": str(index), "outdoor": str(outdoor)},
            module="storage_heating",
            value_fn=lambda reading, x=outdoor: reading.curve_point(x, cooling=cooling),
            device_class=SensorDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            suggested_display_precision=1,
            entity_category=None if enabled else EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=enabled,
        )
        for index, outdoor in enumerate(outdoor_points, start=1)
    )


def _web_temperature(
    key: str, value_fn: Callable[[WebReading], Any]
) -> KermiWebSensorDescription:
    """A web temperature of secondary interest: diagnostic, disabled."""
    return KermiWebSensorDescription(
        key=key,
        translation_key=key,
        module="storage_heating",
        value_fn=value_fn,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    )


def _web_power(attribute: str, *, enabled: bool = False) -> KermiWebSensorDescription:
    """A heat pump power figure at the web interface's 0.01 kW resolution.

    Separate entities from the Modbus power sensors, which keep their own
    (truncated) values and statistics.
    """
    return KermiWebSensorDescription(
        key=f"web_{attribute}",
        translation_key=f"web_{attribute}",
        module="heat_pump",
        value_fn=lambda reading: getattr(reading, attribute),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_category=None if enabled else EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=enabled,
    )


# The values the analysis phase is about are enabled and not diagnostic; they
# exist only once the web part is switched on, which is itself the opt-in.
WEB_SENSORS: tuple[KermiWebSensorDescription, ...] = (
    KermiWebSensorDescription(
        key="web_heating_mode",
        translation_key="web_heating_mode",
        module="storage_heating",
        value_fn=lambda reading: _web_enum(reading.heating_mode),
        device_class=SensorDeviceClass.ENUM,
        options=_options(HeatingMode),
    ),
    *_curve_descriptions(cooling=False, enabled=True),
    KermiWebSensorDescription(
        key="web_mixer_position",
        translation_key="web_mixer_position",
        module="storage_heating",
        value_fn=lambda reading: reading.mixer_position,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    KermiWebSensorDescription(
        key="web_compressor_block_state",
        translation_key="web_compressor_block_state",
        module="heat_pump",
        value_fn=lambda reading: _web_enum(reading.compressor_block_state),
        device_class=SensorDeviceClass.ENUM,
        options=_options(CompressorBlockState),
    ),
    # Reads 0 bar, shown as unknown, on controllers without the pressure
    # input, so it starts disabled.
    KermiWebSensorDescription(
        key="web_charging_circuit_pressure",
        translation_key="web_charging_circuit_pressure",
        module="heat_pump",
        value_fn=lambda reading: reading.charging_circuit_pressure,
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.BAR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    KermiWebSensorDescription(
        key="web_alarm_level",
        translation_key="web_alarm_level",
        module="heat_pump",
        value_fn=lambda reading: _web_enum(reading.alarm_level),
        device_class=SensorDeviceClass.ENUM,
        options=_options(AlarmLevel),
    ),
    _web_temperature(
        "web_fixed_setpoint_heating", lambda reading: reading.fixed_setpoint_heating
    ),
    _web_temperature(
        "web_fixed_setpoint_cooling", lambda reading: reading.fixed_setpoint_cooling
    ),
    # The long-term average the season changeover decides on (not the one the
    # heating curve follows): enabled, as it explains when heating starts.
    replace(
        _web_temperature(
            "web_season_outdoor_temperature",
            lambda reading: reading.season_outdoor_temperature,
        ),
        entity_category=None,
        entity_registry_enabled_default=True,
        suggested_display_precision=1,
    ),
    _web_temperature(
        "web_error_setpoint_heating", lambda reading: reading.error_setpoint_heating
    ),
    *_curve_descriptions(cooling=True, enabled=False),
    _web_power("electrical_power", enabled=True),
    _web_power("thermal_power", enabled=True),
    *(
        _web_power(f"{kind}_power_{mode}")
        for kind in ("electrical", "thermal")
        for mode in ("heating", "hot_water", "cooling")
    ),
    KermiWebSensorDescription(
        key="web_cop",
        translation_key="web_cop",
        module="heat_pump",
        value_fn=lambda reading: reading.cop,
        available_fn=lambda reading: reading.cop is not None,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
)


@dataclass(frozen=True, kw_only=True)
class KermiWebExtraDescription(KermiWebSensorDescription):
    """Describes a web value that exists only where the controller lists it."""

    extra: str
    """Key of the value in the library's ``WEB_EXTRAS``."""


#: What the controller makes of its two SG Ready inputs. Two other projects read
#: the numbers this way; only 2, normal operation, has been seen here.
_SMART_GRID = {0: "blocked", 1: "normal", 2: "normal", 3: "boost", 4: "max_boost"}


def _extra(
    extra: str,
    module: str = "heat_pump",
    *,
    key: str | None = None,
    enabled: bool = True,
    value_map: dict[int, str] | None = None,
    **kwargs: Any,
) -> KermiWebExtraDescription:
    """Describe one extra value; one disabled by default is a diagnostic."""

    def value(reading: WebReading) -> Any:
        current = reading.extra.get(extra)
        return current if value_map is None else value_map.get(current)

    if value_map is None and "device_class" not in kwargs:
        kwargs.setdefault("state_class", SensorStateClass.MEASUREMENT)
    return KermiWebExtraDescription(
        key=f"web_{extra}",
        translation_key=f"web_{key or extra}",
        module=module,
        extra=extra,
        value_fn=value,
        entity_category=None if enabled else EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=enabled,
        **kwargs,
    )


def _measured(
    device_class: SensorDeviceClass, unit: str, precision: int
) -> dict[str, Any]:
    return {
        "device_class": device_class,
        "native_unit_of_measurement": unit,
        "state_class": SensorStateClass.MEASUREMENT,
        "suggested_display_precision": precision,
    }


_KILOWATT = _measured(SensorDeviceClass.POWER, UnitOfPower.KILO_WATT, 2)
_WATT = _measured(SensorDeviceClass.POWER, UnitOfPower.WATT, 0)
_CELSIUS = _measured(SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, 1)
_BAR = _measured(SensorDeviceClass.PRESSURE, UnitOfPressure.BAR, 2)
_FLOW = _measured(
    SensorDeviceClass.VOLUME_FLOW_RATE, UnitOfVolumeFlowRate.LITERS_PER_MINUTE, 1
)
_HOURS = {
    "device_class": SensorDeviceClass.DURATION,
    "native_unit_of_measurement": UnitOfTime.HOURS,
    "state_class": SensorStateClass.TOTAL_INCREASING,
    "suggested_display_precision": 0,
}

WEB_EXTRA_SENSORS: tuple[KermiWebExtraDescription, ...] = (
    _extra("requested_power_heating", **_KILOWATT),
    _extra("requested_power_hot_water", **_KILOWATT),
    _extra("requested_power_cooling", enabled=False, **_KILOWATT),
    _extra("pv_power", **_KILOWATT),
    _extra("pv_power_heating", enabled=False, **_KILOWATT),
    _extra("pv_power_hot_water", enabled=False, **_KILOWATT),
    _extra("pv_power_cooling", enabled=False, **_KILOWATT),
    _extra("compressor_starts", state_class=SensorStateClass.TOTAL_INCREASING),
    _extra("compressor_starts_24h"),
    _extra("state_since", enabled=False, device_class=SensorDeviceClass.TIMESTAMP),
    # Refrigerant circuit: for finding faults, so opt-in.
    *(
        _extra(f"{name}_temperature", enabled=False, **_CELSIUS)
        for name in (
            "suction",
            "hot_gas",
            "oil",
            "subcooling",
            "after_evaporator",
            "evaporator_surface",
            "evaporation",
            "condensation",
        )
    ),
    _extra("low_pressure", enabled=False, **_BAR),
    _extra("high_pressure", enabled=False, **_BAR),
    _extra(
        "fan_speed",
        enabled=False,
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        suggested_display_precision=0,
    ),
    _extra(
        "charging_pump_output",
        enabled=False,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
    ),
    _extra("required_flow_rate", enabled=False, **_FLOW),
    # A difference in kelvin: with the temperature device class a unit
    # conversion would shift it.
    _extra(
        "temperature_spread",
        enabled=False,
        native_unit_of_measurement=UnitOfTemperature.KELVIN,
        suggested_display_precision=1,
    ),
    *(
        _extra(f"{module}_{key}", module, key=key, enabled=enabled, **_WATT)
        for module in ("storage_heating", "storage_hot_water")
        for key, enabled in (("heater_power", True), ("heater_pv_power", False))
    ),
    _extra(
        "smart_grid_state",
        value_map=_SMART_GRID,
        device_class=SensorDeviceClass.ENUM,
        options=list(dict.fromkeys(_SMART_GRID.values())),
    ),
    _extra("s0_power", enabled=False, **_WATT),
    _extra(
        "fresh_water_heat",
        "fresh_water",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
    ),
    _extra("fresh_water_power", "fresh_water", **_KILOWATT),
    _extra("fresh_water_flow_rate", "fresh_water", **_FLOW),
    _extra("fresh_water_temperature", "fresh_water", **_CELSIUS),
    _extra("fresh_water_setpoint", "fresh_water", **_CELSIUS),
    _extra("fresh_water_circulation_temperature", "fresh_water", **_CELSIUS),
    _extra(
        "fresh_water_primary_pump_output",
        "fresh_water",
        enabled=False,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
    ),
    _extra("fresh_water_primary_pump_hours", "fresh_water", enabled=False, **_HOURS),
    _extra(
        "fresh_water_circulation_pump_hours", "fresh_water", enabled=False, **_HOURS
    ),
)


class KermiWebSensor(KermiWebEntity, SensorEntity):
    """A read-only value from the web interface."""

    entity_description: KermiWebSensorDescription

    def __init__(
        self, coordinator: KermiWebCoordinator, description: KermiWebSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description, description.module)

    @property
    def available(self) -> bool:
        """Also unavailable while the description says the value means nothing.

        The COP is: below 0.2 kW electrical the ratio is noise.
        """
        available_fn = self.entity_description.available_fn
        if not super().available:
            return False
        reading = self.coordinator.data
        return available_fn is None or (reading is not None and available_fn(reading))

    @property
    def native_value(self) -> Any:
        """Return the current value."""
        reading = self.coordinator.data
        return None if reading is None else self.entity_description.value_fn(reading)
