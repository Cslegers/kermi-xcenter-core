"""Tests for the import of the stored energy into the statistics."""

# ruff: noqa: F811
from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from kermi_xcenter_modbus import web_client
from kermi_xcenter_modbus.web_client import WebError
from modbus_connection.mock import MockModbusConnection
import pytest

from homeassistant.components.kermi_xcenter.const import DOMAIN
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    list_statistic_ids,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant
from tests.common import MockConfigEntry
from tests.components.recorder.common import async_wait_recording_done

from .test_web import (  # noqa: F401
    HEAT_PUMP_ID,
    WEB_ON,
    FakeWebClient,
    _async_setup,
    bus,
    fake_web,
)

START = datetime(2026, 11, 5, tzinfo=UTC)
NOW = datetime(2026, 12, 22, 21, 30, tzinfo=UTC)

pytestmark = pytest.mark.usefixtures("recorder_mock")


@pytest.fixture(autouse=True)
def stored(freezer: FrozenDateTimeFactory) -> Generator[dict[str, Any]]:
    """Have the controller store 0.5 kWh per hour, and nothing for cooling."""
    freezer.move_to(NOW)
    state: dict[str, Any] = {"hours": {}, "fail": set(), "calls": 0}

    async def read(
        _self: FakeWebClient,
        device_id: str,
        config_id: str,
        start: datetime,
        end: datetime,
        period: int,
    ) -> dict[datetime, float]:
        assert device_id == HEAT_PUMP_ID
        state["calls"] += 1
        if config_id in state["fail"]:
            message = "Statistic/GetStatisticEx: timed out"
            raise WebError(message)
        cooling = config_id in (
            web_client.DP_ELECTRICAL_POWER_COOLING,
            web_client.DP_THERMAL_POWER_COOLING,
        )
        if period == 4:
            return {datetime(2026, 11, 1, tzinfo=UTC): 0.0 if cooling else 300.0}
        found = {}
        while start < end:
            if start >= START:
                found[start] = state["hours"].get(start, 0.5)
            start += timedelta(hours=1)
        return {hour: value for hour, value in found.items() if value is not None}

    with patch.object(FakeWebClient, "async_read_statistics", read, create=True):
        yield state


async def _settle(hass: HomeAssistant) -> None:
    for _ in range(3):
        await hass.async_block_till_done(wait_background_tasks=True)
        await async_wait_recording_done(hass)


async def _rows(
    hass: HomeAssistant, entry: MockConfigEntry, key: str
) -> list[dict[str, Any]]:
    statistic_id = f"{DOMAIN}:{entry.entry_id.lower()}_{key}"
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        START - timedelta(days=30),
        None,
        {statistic_id},
        "hour",
        None,
        {"state", "sum"},
    )
    return rows.get(statistic_id, [])


async def _next_hour(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hours: int = 1,
) -> None:
    freezer.tick(timedelta(hours=hours))
    await entry.runtime_data.web.async_refresh()
    await _settle(hass)


async def test_the_whole_history_is_imported(
    hass: HomeAssistant, bus: MockModbusConnection
) -> None:
    """Every full hour since the start, and not the running one."""
    entry = await _async_setup(hass, bus, WEB_ON)
    await _settle(hass)
    rows = await _rows(hass, entry, "electrical_energy")
    expected = (NOW.replace(minute=0) - START) // timedelta(hours=1)
    assert len(rows) == expected
    assert rows[0]["sum"] == 0.5
    assert rows[-1]["sum"] == expected * 0.5
    assert rows[-1]["start"] == datetime(2026, 12, 22, 20, tzinfo=UTC).timestamp()
    # Never used: no empty statistic.
    assert await _rows(hass, entry, "electrical_energy_cooling") == []
    metadata = await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)
    names = {item["name"] for item in metadata if item["source"] == DOMAIN}
    assert "Heat pump electricity" in names
    assert len(names) == 7


async def test_each_new_hour_is_added_once(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    stored: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Polls within the hour ask nothing; the next hour adds one row."""
    entry = await _async_setup(hass, bus, WEB_ON)
    await _settle(hass)
    before = await _rows(hass, entry, "electrical_energy")
    calls = stored["calls"]
    await entry.runtime_data.web.async_refresh()
    await _settle(hass)
    assert stored["calls"] == calls

    await _next_hour(hass, entry, freezer)
    after = await _rows(hass, entry, "electrical_energy")
    assert len(after) == len(before) + 1
    assert after[-1]["sum"] == before[-1]["sum"] + 0.5


async def test_an_hour_is_imported_only_after_it_settled(
    hass: HomeAssistant, bus: MockModbusConnection, freezer: FrozenDateTimeFactory
) -> None:
    """At five past, the last hour may still change."""
    freezer.move_to(datetime(2026, 12, 22, 21, 5, tzinfo=UTC))
    entry = await _async_setup(hass, bus, WEB_ON)
    await _settle(hass)
    rows = await _rows(hass, entry, "electrical_energy")
    assert rows[-1]["start"] == datetime(2026, 12, 22, 19, tzinfo=UTC).timestamp()


async def test_an_outage_is_caught_up_and_late_hours_are_corrected(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    stored: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """After a restart days later no gap remains and nothing counts twice."""
    late = datetime(2026, 12, 22, 18, tzinfo=UTC)
    stored["hours"][late] = None
    entry = await _async_setup(hass, bus, WEB_ON)
    await _settle(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    stored["hours"][late] = 2.0
    freezer.tick(timedelta(days=5))
    with patch(
        "homeassistant.components.kermi_xcenter.async_get_unit",
        side_effect=lambda _hass, _entry, _params, unit_id: bus.for_unit(unit_id),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _settle(hass)
    rows = await _rows(hass, entry, "electrical_energy")
    hours = (NOW.replace(minute=0) + timedelta(days=5) - START) // timedelta(hours=1)
    assert len(rows) == hours
    assert rows[-1]["sum"] == (hours - 1) * 0.5 + 2.0
    sums = [row["sum"] for row in rows]
    assert sums == sorted(sums)


async def test_hours_the_controller_lost_stay(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    stored: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """What was imported once keeps counting."""
    entry = await _async_setup(hass, bus, WEB_ON)
    await _settle(hass)
    before = await _rows(hass, entry, "electrical_energy")
    stored["hours"] = {NOW.replace(minute=0) - timedelta(hours=3): None}
    await _next_hour(hass, entry, freezer)
    after = await _rows(hass, entry, "electrical_energy")
    assert after[-1]["sum"] == before[-1]["sum"] + 0.5


async def test_one_failing_series_does_not_hold_up_the_others(
    hass: HomeAssistant,
    bus: MockModbusConnection,
    stored: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """It is tried again, but not on every poll."""
    stored["fail"] = {web_client.DP_ELECTRICAL_POWER}
    entry = await _async_setup(hass, bus, WEB_ON)
    await _settle(hass)
    assert await _rows(hass, entry, "electrical_energy") == []
    assert await _rows(hass, entry, "thermal_energy")

    stored["fail"] = set()
    calls = stored["calls"]
    await entry.runtime_data.web.async_refresh()
    await _settle(hass)
    assert stored["calls"] == calls
    freezer.tick(timedelta(minutes=11))
    await entry.runtime_data.web.async_refresh()
    await _settle(hass)
    assert await _rows(hass, entry, "electrical_energy")


async def test_german_names(hass: HomeAssistant, bus: MockModbusConnection) -> None:
    """The statistics are named in the system language."""
    hass.config.language = "de"
    await _async_setup(hass, bus, WEB_ON)
    await _settle(hass)
    metadata = await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)
    assert "Wärmepumpe Strom" in {item["name"] for item in metadata}
