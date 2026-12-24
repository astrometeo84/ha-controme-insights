"""Controme Insights: complements the official Controme integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aiocontrome import ContromeAuthError, ContromeClient, ContromeError, OutputType
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import (
    CONF_GATEWAYS,
    CONF_HOUSE_ID,
    FAST_INTERVAL,
    GATEWAY_FLOORS,
    GATEWAY_TYPE,
    GATEWAY_TYPE_AUTO,
    SLOW_INTERVAL,
)
from .coordinator import ContromeConfigEntry, ContromeCoordinator, ContromeRuntimeData
from .entity import (
    async_sync_room_devices,
    async_track_official_devices,
    async_warn_ambiguous_devices,
)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


def _output_types(options: Mapping[str, Any]) -> dict[int, OutputType]:
    """Configured output type per floor; "auto" is left to the detection of the client."""
    return {
        floor_id: OutputType(gateway[GATEWAY_TYPE])
        for gateway in options.get(CONF_GATEWAYS, ())
        if gateway[GATEWAY_TYPE] != GATEWAY_TYPE_AUTO
        for floor_id in gateway[GATEWAY_FLOORS]
    }


async def async_setup_entry(hass: HomeAssistant, entry: ContromeConfigEntry) -> bool:
    """Set up Controme Insights from a config entry."""
    # A failed attempt leaves its runtime data behind (see below), and Home Assistant removes them
    # only when a loaded entry is unloaded: never keep a client with an old address or password.
    if hasattr(entry, "runtime_data"):
        del entry.runtime_data
    client = ContromeClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        timezone=dt_util.get_default_time_zone(),
        house_id=entry.data[CONF_HOUSE_ID],
        username=entry.data[CONF_USERNAME],
        password=entry.data[CONF_PASSWORD],
        output_types=_output_types(entry.options),
    )
    try:
        info = await client.get_info()
    except ContromeAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except ContromeError as err:
        raise ConfigEntryNotReady(str(err)) from err

    data = ContromeRuntimeData(
        client=client,
        info=info,
        house=ContromeCoordinator(
            hass, entry, name="temps", interval=FAST_INTERVAL, fetch=client.get_house
        ),
        outputs=ContromeCoordinator(
            hass, entry, name="outs", interval=FAST_INTERVAL, fetch=client.get_outputs
        ),
        room_details=ContromeCoordinator(
            hass, entry, name="room_details", interval=FAST_INTERVAL, fetch=client.get_room_details
        ),
        upcoming=ContromeCoordinator(
            hass,
            entry,
            name="upcomingoffsets",
            interval=SLOW_INTERVAL,
            fetch=client.get_upcoming_offsets,
        ),
        fps=ContromeCoordinator(
            hass, entry, name="fps", interval=SLOW_INTERVAL, fetch=client.get_fps
        ),
    )
    # Before the first refresh: the diagnostics must work if a required source fails below, e.g.
    # because its answer cannot be parsed. Whether the entry is loaded tells only ``entry.state``.
    entry.runtime_data = data
    # Required sources: without them setup fails and is retried.
    await data.house.async_config_entry_first_refresh()
    await data.outputs.async_config_entry_first_refresh()
    # Optional sources: if they fail, only their entities become unavailable.
    for optional in (data.room_details, data.upcoming, data.fps):
        await optional.async_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # After the platforms: only then an own device that lost all its entities is really empty.
    async_sync_room_devices(hass, entry)
    async_warn_ambiguous_devices(hass, entry)
    async_track_official_devices(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ContromeConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
