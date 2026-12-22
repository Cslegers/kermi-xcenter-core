"""The energy the x-center has stored, as long-term statistics.

The controller keeps the energy per hour since it was commissioned, which no
Modbus register offers. A sensor cannot take in past hours, so these go straight
into the recorder as external statistics: the whole history at first, then each
hour once it is complete. They can be picked in the energy dashboard.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging

from kermi_xcenter_modbus.web_client import (
    DP_ELECTRICAL_POWER,
    DP_ELECTRICAL_POWER_COOLING,
    DP_ELECTRICAL_POWER_HEATING,
    DP_ELECTRICAL_POWER_HOT_WATER,
    DP_ELECTRICAL_POWER_PV,
    DP_THERMAL_POWER,
    DP_THERMAL_POWER_COOLING,
    DP_THERMAL_POWER_HEATING,
    DP_THERMAL_POWER_HOT_WATER,
    WebError,
)

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN
from .web import KermiWebCoordinator

_LOGGER = logging.getLogger(__name__)

#: How long after the hour its value is taken to be final.
_SETTLE = timedelta(minutes=10)
#: Wait this long before trying again after a failure.
_RETRY = timedelta(minutes=10)
#: Hours read again each time, in case the controller filled them in late.
_OVERLAP = 24


@dataclass(frozen=True)
class EnergySeries:
    """One energy figure the controller stores."""

    key: str
    config_id: str
    english: str
    german: str


#: Statistics carry one fixed name, so it is chosen by the system language.
ENERGY_SERIES: tuple[EnergySeries, ...] = (
    EnergySeries(
        "electrical_energy",
        DP_ELECTRICAL_POWER,
        "Heat pump electricity",
        "Wärmepumpe Strom",
    ),
    EnergySeries(
        "electrical_energy_heating",
        DP_ELECTRICAL_POWER_HEATING,
        "Heat pump electricity heating",
        "Wärmepumpe Strom Heizen",
    ),
    EnergySeries(
        "electrical_energy_hot_water",
        DP_ELECTRICAL_POWER_HOT_WATER,
        "Heat pump electricity hot water",
        "Wärmepumpe Strom Warmwasser",
    ),
    EnergySeries(
        "electrical_energy_cooling",
        DP_ELECTRICAL_POWER_COOLING,
        "Heat pump electricity cooling",
        "Wärmepumpe Strom Kühlen",
    ),
    EnergySeries(
        "electrical_energy_pv",
        DP_ELECTRICAL_POWER_PV,
        "Heat pump electricity from photovoltaics",
        "Wärmepumpe Strom PV",
    ),
    EnergySeries(
        "thermal_energy", DP_THERMAL_POWER, "Heat pump heat", "Wärmepumpe Wärme"
    ),
    EnergySeries(
        "thermal_energy_heating",
        DP_THERMAL_POWER_HEATING,
        "Heat pump heat heating",
        "Wärmepumpe Wärme Heizen",
    ),
    EnergySeries(
        "thermal_energy_hot_water",
        DP_THERMAL_POWER_HOT_WATER,
        "Heat pump heat hot water",
        "Wärmepumpe Wärme Warmwasser",
    ),
    EnergySeries(
        "thermal_energy_cooling",
        DP_THERMAL_POWER_COOLING,
        "Heat pump cooling energy",
        "Wärmepumpe Kälte",
    ),
)


class KermiEnergyImport:
    """Copies the stored energy into the statistics, hour by hour.

    Driven by the web coordinator's polls, so it stops with them when the
    password is rejected. Where it left off is read back from the recorder, so
    restarts and long outages leave no gap and count nothing twice.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, web: KermiWebCoordinator
    ) -> None:
        """Initialize the import."""
        self._hass = hass
        self._entry = entry
        self._web = web
        self._done_until: datetime | None = None
        self._retry_at: datetime | None = None
        self._running = False

    @callback
    def async_start(self) -> None:
        """Import whenever another hour is complete."""
        self._entry.async_on_unload(self._web.async_add_listener(self._async_check))
        self._async_check()

    def statistic_id(self, series: EnergySeries) -> str:
        """Return the ID under which the recorder keeps *series*."""
        return f"{DOMAIN}:{self._entry.entry_id.lower()}_{series.key}"

    @callback
    def _async_check(self) -> None:
        """Start an import if an hour is complete that was not imported yet."""
        now = dt_util.utcnow()
        until = (now - _SETTLE).replace(minute=0, second=0, microsecond=0)
        if (
            self._running
            or self._web.data is None
            or not self._web.last_update_success
            or self._done_until == until
            or (self._retry_at is not None and now < self._retry_at)
        ):
            return
        self._running = True
        self._entry.async_create_background_task(
            self._hass, self._async_run(until), "kermi_xcenter energy import"
        )

    async def _async_run(self, until: datetime) -> None:
        """Import every series; if one fails, all are gone over again later."""
        complete = False
        try:
            results = [
                await self._async_try_import(series, until) for series in ENERGY_SERIES
            ]
            complete = all(results)
        finally:
            self._running = False
            if complete:
                self._done_until = until
                self._retry_at = None
            else:
                self._retry_at = dt_util.utcnow() + _RETRY

    async def _async_try_import(self, series: EnergySeries, until: datetime) -> bool:
        """Import one series; return whether that worked."""
        if self._web.auth_failed:
            return False
        try:
            await self._async_import(series, until)
        except WebError as err:
            _LOGGER.debug("Cannot import %s: %s", series.key, err)
            return False
        return True

    async def _async_import(self, series: EnergySeries, until: datetime) -> None:
        """Bring one series up to date."""
        statistic_id = self.statistic_id(series)
        last = await get_instance(self._hass).async_add_executor_job(
            get_last_statistics,
            self._hass,
            _OVERLAP + 1,
            statistic_id,
            False,
            {"state", "sum"},
        )
        stored = sorted(last.get(statistic_id, []), key=lambda row: row["start"])
        total = 0.0
        start: datetime | None
        if len(stored) > _OVERLAP:
            # Continue from the oldest of them, and go over the others again.
            base = stored.pop(0)
            total = base.get("sum") or 0.0
            start = datetime.fromtimestamp(base["start"], UTC) + timedelta(hours=1)
        elif stored:
            start = datetime.fromtimestamp(stored[0]["start"], UTC)
        else:
            start = await self._web.async_energy_since(series.config_id)
        if start is None:
            return  # never used, such as cooling

        hours = {
            datetime.fromtimestamp(row["start"], UTC): row.get("state") or 0.0
            for row in stored
        }
        read = await self._web.async_hourly_energy(series.config_id, start, until)
        # The recorder takes full hours only.
        hours |= {hour: kwh for hour, kwh in read.items() if hour.minute == 0}

        statistics: list[StatisticData] = []
        for hour, energy in sorted(hours.items()):
            total += energy
            statistics.append(StatisticData(start=hour, state=energy, sum=total))
        if not statistics:
            return
        german = self._hass.config.language.startswith("de")
        async_add_external_statistics(
            self._hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=series.german if german else series.english,
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            ),
            statistics,
        )
