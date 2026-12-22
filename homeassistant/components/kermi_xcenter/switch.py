"""Switch platform — on/off settings of the web interface.

Created only where the options allow changing settings and the controller offers
them; see the library's ``web_controls``.
"""

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KermiConfigEntry
from .entity import KermiWebControlEntity, async_add_web_extras
from .web import KermiWebCoordinator


@dataclass(frozen=True, kw_only=True)
class KermiSwitchDescription(SwitchEntityDescription):
    """Describes an on/off setting."""

    module: str
    control: str
    """Key of the setting in the library's ``WEB_CONTROLS``."""


SWITCHES: tuple[KermiSwitchDescription, ...] = (
    KermiSwitchDescription(
        key="web_control_present",
        translation_key="present",
        module="heat_pump",
        control="present",
    ),
    KermiSwitchDescription(
        key="web_control_whisper_mode",
        translation_key="whisper_mode",
        module="heat_pump",
        control="whisper_mode",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KermiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches the controller offers."""
    async_add_web_extras(
        entry,
        async_add_entities,
        SWITCHES,
        lambda description: description.control,
        KermiSwitch,
        controls=True,
    )


class KermiSwitch(KermiWebControlEntity, SwitchEntity):
    """An on/off setting."""

    entity_description: KermiSwitchDescription

    def __init__(
        self, coordinator: KermiWebCoordinator, description: KermiSwitchDescription
    ) -> None:
        """Initialize the switch."""
        super().__init__(
            coordinator, description, description.module, description.control
        )

    @property
    def is_on(self) -> bool | None:
        """Return whether it is on."""
        current = self._current
        return None if current is None else bool(current)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch it on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch it off."""
        await self._async_set(False)
