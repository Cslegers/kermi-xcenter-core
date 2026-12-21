"""Base entity for the Kermi x-center.

The heat pump is the main device. Each other Modbus module an installation has
becomes a sub-device linked to it with ``via_device_id``, so the storage modules
and the photovoltaic feed-in register show up as their own devices rather than
crowding the heat pump.
"""

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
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
