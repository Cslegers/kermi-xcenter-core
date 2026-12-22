"""Base entity for the Kermi x-center.

The heat pump is the main device. Each other Modbus module an installation has
becomes a sub-device linked to it with ``via_device_id``, so the storage modules
and the photovoltaic feed-in register show up as their own devices rather than
crowding the heat pump.
"""

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import KermiConfigEntry, KermiCoordinator
from .web import KermiWebCoordinator

#: The functions a storage or circuit module may serve.
HOT_WATER = "hot_water"
HEATING_CIRCUIT = "heating_circuit"


def module_serves(device: Any, module: str, function: str) -> bool:
    """Whether *module* actually runs *function* on this installation.

    Every storage module reports a hot water block and a heating circuit block,
    whether it uses them or not; a block it does not use reads 0 °C, which no
    real tank or flow does. An unfitted sensor reads as None: also not served.
    """
    block = getattr(getattr(device, module, None), function, None)
    temperature = getattr(block, "temperature_actual", None)
    return temperature is not None and temperature != 0


def heat_pump_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return the main device, the one every module device hangs off."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        manufacturer="Kermi",
        model="x-center",
        name="Kermi x-center",
    )


def module_device_info(entry: KermiConfigEntry, module: str) -> DeviceInfo:
    """Return the device an entity of *module* belongs to.

    Module devices point at the heat pump by its device registry id, which
    setup registers before any platform runs.
    """
    if module == "heat_pump":
        return heat_pump_device_info(entry)
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{module}")},
        manufacturer="Kermi",
        translation_key=module,
        via_device_id=entry.runtime_data.heat_pump_device_id,
    )


class KermiEntity(CoordinatorEntity[KermiCoordinator]):
    """Common identity and device info for every x-center entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: KermiCoordinator,
        description: EntityDescription,
        module: str,
        component: str | None = None,
    ) -> None:
        """Initialize the entity.

        *module* is the Modbus module it reads from, *component* the
        sub-system within it. The photovoltaic feed-in module is a single
        component, so it passes ``None``.
        """
        super().__init__(coordinator)
        self.entity_description = description
        self._module = module
        self._component = component

        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = module_device_info(entry, module)

    @property
    def _subsystem(self) -> Any | None:
        """The library object this entity reads from, or None if not fitted."""
        module = getattr(self.coordinator.device, self._module, None)
        if module is None or self._component is None:
            return module
        return getattr(module, self._component, None)

    @property
    def available(self) -> bool:
        """Whether the sub-system this entity reads from answered."""
        return super().available and self._subsystem is not None

    def _value(self, attribute: str) -> Any:
        """Read *attribute* off this entity's sub-system."""
        subsystem = self._subsystem
        return None if subsystem is None else getattr(subsystem, attribute, None)

    async def _async_write(self, attribute: str, value: Any) -> None:
        """Write *value* to *attribute*, then refresh."""
        subsystem = self._subsystem
        if subsystem is None:
            raise RuntimeError(f"{self._module} is not fitted")
        await subsystem.write(attribute, value)
        await self.coordinator.async_request_refresh()


class KermiWebEntity(CoordinatorEntity[KermiWebCoordinator]):
    """An entity fed by the web interface, on the device of its module.

    Web values belong to the same physical modules as the Modbus ones, so they
    join the existing devices rather than forming one of their own. Values of
    the controller itself sit on the main device.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: KermiWebCoordinator,
        description: EntityDescription,
        module: str,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = module_device_info(entry, module)

    @property
    def available(self) -> bool:
        """Whether the last web read succeeded and produced a reading."""
        return super().available and self.coordinator.data is not None


class KermiWebControlEntity(KermiWebEntity):
    """A setting on the web interface."""

    def __init__(
        self,
        coordinator: KermiWebCoordinator,
        description: EntityDescription,
        module: str,
        control: str,
    ) -> None:
        """Initialize the entity for the setting *control* of the library."""
        super().__init__(coordinator, description, module)
        self._control = control

    @property
    def available(self) -> bool:
        """Whether the current value is known."""
        return super().available and self._current is not None

    @property
    def _current(self) -> bool | float | None:
        """The setting's value as last read."""
        return self.coordinator.data.controls.get(self._control)

    async def _async_set(self, value: bool | float) -> None:
        """Change the setting; raises if the controller does not take it."""
        await self.coordinator.async_write_control(self._control, value)


@callback
def async_add_web_extras[DescriptionT: EntityDescription](
    entry: KermiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    descriptions: Iterable[DescriptionT],
    extra_key: Callable[[DescriptionT], str],
    create: Callable[[KermiWebCoordinator, DescriptionT], Entity],
    *,
    controls: bool = False,
) -> None:
    """Add the entities whose datapoint this controller lists, once it has.

    With *controls* the keys are those of the settings it offers, of which there
    are none unless the options allow changing them.

    The web interface is first read in the background, after the platforms are
    set up, so what it offers is not known yet when they are.
    """
    if (web := entry.runtime_data.web) is None:
        return
    waiting = {extra_key(description): description for description in descriptions}

    @callback
    def add_listed() -> None:
        if web.data is None:
            return
        offered = web.data.controls if controls else web.data.extra
        listed = [key for key in waiting if key in offered]
        if listed:
            async_add_entities([create(web, waiting.pop(key)) for key in listed])

    add_listed()
    entry.async_on_unload(web.async_add_listener(add_listed))
