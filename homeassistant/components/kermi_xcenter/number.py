"""Number platform — the writable setpoints, including photovoltaic surplus.

The photovoltaic feed-in entity is the one an automation writes to: point it at
whatever your inverter reports as surplus and the controller modulates the heat
pump against it. It only exists where Kermi has enabled that register.

The photovoltaic modulation power target writes heat pump register 301 directly.
It is a manual test tool, so it is disabled by default and nothing here writes
to it on its own. Its scaling is not settled: one installation mirrors the
feed-in value in whole watts, while evcc users report writing W x 10. The entity
sends the number it is given unchanged.

The settings of the web interface exist only where the options allow changing
them and the controller offers them.
"""

from dataclasses import dataclass

from kermi_xcenter_modbus.web_controls import WEB_CONTROLS

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory, UnitOfPower, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KermiConfigEntry, KermiCoordinator
from .entity import (
    HEATING_CIRCUIT,
    KermiEntity,
    KermiWebControlEntity,
    async_add_web_extras,
    module_serves,
)
from .web import KermiWebCoordinator


@dataclass(frozen=True, kw_only=True)
class KermiNumberDescription(NumberEntityDescription):
    """Describes a writable numeric setpoint."""

    module: str
    component: str | None
    attribute: str


NUMBERS: tuple[KermiNumberDescription, ...] = (
    # Kermi enables this register per installation; where it is not enabled the
    # module is absent and this entity is never created.
    KermiNumberDescription(
        key="pv_feed_surplus_power",
        translation_key="photovoltaic_surplus",
        module="pv_feed",
        component=None,
        attribute="surplus_power",
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_min_value=0,
        native_max_value=65535,
        native_step=1,
        mode=NumberMode.BOX,
    ),
    # Register 301 reports differ on scaling; see the module docstring.
    KermiNumberDescription(
        key="heat_pump_pv_modulation_power_target",
        translation_key="photovoltaic_modulation_power_target",
        module="heat_pump",
        component="pv_modulation",
        attribute="power",
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_min_value=0,
        native_max_value=65535,
        native_step=1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    ),
    KermiNumberDescription(
        key="heat_pump_pv_heating_setpoint",
        translation_key="photovoltaic_heating_setpoint",
        module="heat_pump",
        component="pv_modulation",
        attribute="heating_setpoint",
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=0,
        native_max_value=85,
        native_step=0.1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    ),
    KermiNumberDescription(
        key="heat_pump_pv_hot_water_setpoint",
        translation_key="photovoltaic_hot_water_setpoint",
        module="heat_pump",
        component="pv_modulation",
        attribute="hot_water_setpoint",
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=0,
        native_max_value=85,
        native_step=0.1,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    ),
)

_CIRCUIT_NUMBERS: tuple[tuple[str, float, float], ...] = (
    ("summer_threshold", 0, 50),
    ("winter_threshold", 0, 50),
    ("cooling_on_threshold", 0, 50),
    ("cooling_off_threshold", 0, 50),
)


def _circuit_descriptions(module: str) -> tuple[KermiNumberDescription, ...]:
    """Build the heating curve setpoints for one module's circuit."""
    return (
        *(
            KermiNumberDescription(
                key=f"{module}_heating_circuit_{attribute}",
                translation_key=attribute,
                module=module,
                component="heating_circuit",
                attribute=attribute,
                device_class=NumberDeviceClass.TEMPERATURE,
                native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                native_min_value=minimum,
                native_max_value=maximum,
                native_step=0.1,
                mode=NumberMode.BOX,
                entity_category=EntityCategory.CONFIG,
            )
            for attribute, minimum, maximum in _CIRCUIT_NUMBERS
        ),
        KermiNumberDescription(
            key=f"{module}_heating_circuit_curve_offset",
            translation_key="curve_offset",
            module=module,
            component="heating_circuit",
            attribute="curve_offset",
            native_unit_of_measurement=UnitOfTemperature.KELVIN,
            native_min_value=-5,
            native_max_value=5,
            native_step=0.1,
            mode=NumberMode.BOX,
            entity_category=EntityCategory.CONFIG,
        ),
    )


_WEB_CONTROLS = {control.key: control for control in WEB_CONTROLS}


@dataclass(frozen=True, kw_only=True)
class KermiWebNumberDescription(NumberEntityDescription):
    """Describes a numeric setting of the web interface."""

    module: str
    control: str
    """Key of the setting in the library's ``WEB_CONTROLS``."""


def _web_number(
    control: str,
    unit: str = UnitOfTemperature.CELSIUS,
    category: EntityCategory | None = EntityCategory.CONFIG,
) -> KermiWebNumberDescription:
    """Describe a setting, within the limits the library allows."""
    limits = _WEB_CONTROLS[control]
    return KermiWebNumberDescription(
        key=f"web_control_{control}",
        translation_key=control,
        module=limits.module,
        control=control,
        # An offset is a difference, which the temperature class would convert
        # like a temperature.
        device_class=NumberDeviceClass.TEMPERATURE
        if unit == UnitOfTemperature.CELSIUS
        else None,
        native_unit_of_measurement=unit,
        native_min_value=limits.minimum,
        native_max_value=limits.maximum,
        native_step=limits.step,
        mode=NumberMode.BOX,
        entity_category=category,
    )


WEB_NUMBERS: tuple[KermiWebNumberDescription, ...] = (
    _web_number("fresh_water_setpoint", category=None),
    _web_number("circulation_minimum_temperature"),
    _web_number("offset_eco", UnitOfTemperature.KELVIN),
    _web_number("offset_comfort", UnitOfTemperature.KELVIN),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KermiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the writable setpoints for the modules this installation has."""
    coordinator = entry.runtime_data
    descriptions = [
        *NUMBERS,
        *_circuit_descriptions("storage_heating"),
        *_circuit_descriptions("universal_module"),
    ]
    device = coordinator.device
    async_add_entities(
        KermiNumber(coordinator, description)
        for description in descriptions
        if getattr(device, description.module, None) is not None
        # A circuit's settings only where the module runs that circuit.
        and (
            description.component != HEATING_CIRCUIT
            or module_serves(device, description.module, HEATING_CIRCUIT)
        )
    )
    async_add_web_extras(
        entry,
        async_add_entities,
        WEB_NUMBERS,
        lambda description: description.control,
        KermiWebNumber,
        controls=True,
    )


class KermiNumber(KermiEntity, NumberEntity):
    """A writable setpoint on the x-center."""

    entity_description: KermiNumberDescription

    def __init__(
        self, coordinator: KermiCoordinator, description: KermiNumberDescription
    ) -> None:
        """Initialize the number."""
        super().__init__(
            coordinator, description, description.module, description.component
        )

    @property
    def native_value(self) -> float | None:
        """Return the current setpoint."""
        return self._value(self.entity_description.attribute)

    async def async_set_native_value(self, value: float) -> None:
        """Write a new setpoint to the controller."""
        await self._async_write(self.entity_description.attribute, value)


class KermiWebNumber(KermiWebControlEntity, NumberEntity):
    """A numeric setting of the web interface."""

    entity_description: KermiWebNumberDescription

    def __init__(
        self, coordinator: KermiWebCoordinator, description: KermiWebNumberDescription
    ) -> None:
        """Initialize the number."""
        super().__init__(
            coordinator, description, description.module, description.control
        )

    @property
    def native_value(self) -> float | None:
        """Return the current value."""
        return self._current

    async def async_set_native_value(self, value: float) -> None:
        """Change the value."""
        await self._async_set(value)
