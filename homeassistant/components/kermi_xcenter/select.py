"""Select platform — settings of the web interface with a few options.

Created only where the options allow changing settings and the controller offers
them; see the library's ``web_controls``.
"""

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KermiConfigEntry
from .entity import KermiWebControlEntity, async_add_web_extras
from .web import KermiWebCoordinator


@dataclass(frozen=True, kw_only=True)
class KermiSelectDescription(SelectEntityDescription):
    """Describes a setting with options."""

    module: str
    control: str
    """Key of the setting in the library's ``WEB_CONTROLS``."""
    values: dict[str, int]
    """The controller's number for each option."""


SELECTS: tuple[KermiSelectDescription, ...] = (
    KermiSelectDescription(
        key="web_control_circulation_mode",
        translation_key="circulation_mode",
        module="fresh_water",
        control="circulation_mode",
        values={"on_demand": 0, "temperature": 1, "continuous": 3, "off": 4},
    ),
    # Can stop the heating altogether, so it has to be enabled by hand.
    KermiSelectDescription(
        key="web_control_heating_mode",
        translation_key="heating_mode",
        module="storage_heating",
        control="heating_mode",
        values={"curve": 0, "fixed": 1, "off": 2},
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KermiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the selects the controller offers."""
    async_add_web_extras(
        entry,
        async_add_entities,
        SELECTS,
        lambda description: description.control,
        KermiSelect,
        controls=True,
    )


class KermiSelect(KermiWebControlEntity, SelectEntity):
    """A setting with options."""

    entity_description: KermiSelectDescription

    def __init__(
        self, coordinator: KermiWebCoordinator, description: KermiSelectDescription
    ) -> None:
        """Initialize the select."""
        super().__init__(
            coordinator, description, description.module, description.control
        )
        self._attr_options = list(description.values)

    @property
    def current_option(self) -> str | None:
        """Return the option in use, or None for one not known here."""
        return next(
            (
                option
                for option, value in self.entity_description.values.items()
                if value == self._current
            ),
            None,
        )

    async def async_select_option(self, option: str) -> None:
        """Choose an option."""
        await self._async_set(self.entity_description.values[option])
