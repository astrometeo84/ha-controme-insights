"""Room devices: official device or own device, moving between them, removal of entities."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from aiocontrome import OutputType
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.controme_insights.const import CONF_ROOMS, DOMAIN

from .test_entities import entry_with, house, outputs, registered, setup

OFFICIAL = "controme"
FLUR = {
    "1_6_20_valve_4",
    "1_6_20_valve_opening",
    "1_6_20_heating",
    "1_6_20_return_28_00_00_00_00_00_12_00",
}


@pytest.fixture(autouse=True)
def no_deprecations(caplog: pytest.LogCaptureFixture) -> Generator[None]:
    yield
    for record in caplog.get_records("call"):
        assert "deprecated" not in record.getMessage()
        assert record.levelname != "ERROR", record.getMessage()


@pytest.fixture(autouse=True)
def configured_types(mock_client: MagicMock) -> None:
    mock_client.get_outputs.return_value = outputs(
        "outs_pro_a.json",
        {1: OutputType.POSITION, 5: OutputType.POSITION, 6: OutputType.POSITION},
    )


def official_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=OFFICIAL)
    entry.add_to_hass(hass)
    return entry


def official_device(
    hass: HomeAssistant, entry: MockConfigEntry, room_id: int = 20, name: str = "Flur offiziell"
) -> dr.DeviceEntry:
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(OFFICIAL, f"room_{room_id}")},
        name=name,
        manufacturer="Controme",
        model="Raum",
    )


def own_device(
    hass: HomeAssistant, entry: MockConfigEntry, room_id: int = 20
) -> dr.DeviceEntry | None:
    return dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}_room_{room_id}"), entry.entry_id
    )


def device_ids(hass: HomeAssistant, entry: MockConfigEntry) -> set[str | None]:
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    return {entity.device_id for entity in entities}


async def test_own_device(hass: HomeAssistant) -> None:
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    device = own_device(hass, entry)
    assert device is not None
    assert device.name == "Flur"
    assert device_ids(hass, entry) == {device.id}


async def test_official_device_is_used_and_unchanged(hass: HomeAssistant) -> None:
    device = official_device(hass, official_entry(hass))
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    assert device_ids(hass, entry) == {device.id}
    assert dr.async_get(hass).async_get(device.id) == device  # name, model, owner untouched
    assert dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id) == []
    assert registered(hass, entry)["1_6_20_valve_4"] == "sensor.flur_offiziell_valve_output_4"


async def test_device_of_another_integration_is_ignored(hass: HomeAssistant) -> None:
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    official_device(hass, other)
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    device = own_device(hass, entry)
    assert device is not None
    assert device_ids(hass, entry) == {device.id}


async def test_official_integration_installed_later(hass: HomeAssistant) -> None:
    entry = entry_with(**{CONF_ROOMS: [19, 20]})
    await setup(hass, entry)
    entities = er.async_get(hass)
    before = registered(hass, entry)
    own_19 = own_device(hass, entry, 19)
    disabled = before["1_6_20_heating"]
    entities.async_update_entity(disabled, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()

    device = official_device(hass, official_entry(hass))
    await hass.async_block_till_done()
    assert registered(hass, entry) == before  # no entity lost or renamed
    moved = er.async_entries_for_device(entities, device.id, include_disabled_entities=True)
    assert {entity.unique_id for entity in moved} == FLUR  # including the disabled one
    assert own_device(hass, entry, 20) is None
    assert own_device(hass, entry, 19) == own_19
    state = hass.states.get("sensor.flur_valve_output_4")
    assert state is not None
    assert state.state == "0.0"
    assert state.attributes["friendly_name"] == "Flur offiziell Valve output 4"


async def test_own_device_is_kept_while_an_entity_is_attached(hass: HomeAssistant) -> None:
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    own = own_device(hass, entry)
    assert own is not None
    # An entity of this entry that the room logic does not know.
    extra = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "1_something", config_entry=entry, device_id=own.id
    )
    device = official_device(hass, official_entry(hass))
    await hass.async_block_till_done()
    assert device_ids(hass, entry) == {device.id, own.id}
    assert own_device(hass, entry) is not None

    er.async_get(hass).async_remove(extra.entity_id)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert own_device(hass, entry) is None


async def test_official_integration_removed(hass: HomeAssistant) -> None:
    official = official_entry(hass)
    device = official_device(hass, official)
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    before = registered(hass, entry)
    dr.async_get(hass).async_remove_device(device.id)
    await hass.async_block_till_done()
    own = own_device(hass, entry)
    assert own is not None
    assert own.name == "Flur"
    assert device_ids(hass, entry) == {own.id}
    assert registered(hass, entry) == before


async def test_removed_device_of_an_unreported_room(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    device = official_device(hass, official_entry(hass))
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    before = registered(hass, entry)
    data = entry.runtime_data
    data.house.data = replace(data.house.data, floors=())
    dr.async_get(hass).async_remove_device(device.id)
    await hass.async_block_till_done()
    assert registered(hass, entry) == before  # kept without a device: its name is unknown
    assert device_ids(hass, entry) == {None}


async def test_ambiguous_official_devices(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    first = official_device(hass, official_entry(hass))
    second = official_device(hass, official_entry(hass))
    assert first.id != second.id
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    own = own_device(hass, entry)
    assert own is not None
    assert device_ids(hass, entry) == {own.id}
    assert "match the room IDs [20]" in caplog.text

    dr.async_get(hass).async_remove_device(second.id)  # no longer ambiguous
    await hass.async_block_till_done()
    assert device_ids(hass, entry) == {first.id}


async def test_listener_ends_with_unload(hass: HomeAssistant) -> None:
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    own = own_device(hass, entry)
    assert own is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    device = official_device(hass, official_entry(hass))
    await hass.async_block_till_done()
    assert device_ids(hass, entry) == {own.id}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert device_ids(hass, entry) == {device.id}
    assert own_device(hass, entry) is None


async def test_deselected_room_is_removed(hass: HomeAssistant) -> None:
    entry = entry_with(**{CONF_ROOMS: [19, 20]})
    await setup(hass, entry)
    wohnzimmer = {uid for uid in registered(hass, entry) if uid.startswith("1_6_19_")}
    entities = er.async_get(hass)

    # Same unique ID schemes, but not ours: another integration and another entry of ours.
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    second = MockConfigEntry(domain=DOMAIN)
    second.add_to_hass(hass)
    foreign = [
        entities.async_get_or_create("sensor", "other", "1_6_20_valve_4", config_entry=other),
        entities.async_get_or_create("sensor", DOMAIN, "2_6_20_valve_4", config_entry=second),
    ]
    second_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=second.entry_id,
        identifiers={(DOMAIN, f"{second.entry_id}_room_20")},
        name="Flur",
    )
    no_room = entities.async_get_or_create("sensor", DOMAIN, "1_something", config_entry=entry)

    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_ROOMS: [19]})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert set(registered(hass, entry)) == wohnzimmer | {"1_something"}
    assert own_device(hass, entry, 20) is None
    assert own_device(hass, entry, 19) is not None
    for entity in (*foreign, no_room):
        assert entities.async_get(entity.entity_id) is not None
    assert dr.async_get(hass).async_get(second_device.id) == second_device


async def test_deselected_room_keeps_the_official_device(hass: HomeAssistant) -> None:
    device = official_device(hass, official_entry(hass))
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_ROOMS: []})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert registered(hass, entry) == {}
    assert dr.async_get(hass).async_get(device.id) == device


async def test_missing_room_or_option_removes_nothing(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    before = registered(hass, entry)
    own = own_device(hass, entry)
    complete = mock_client.get_house.return_value
    mock_client.get_house.return_value = replace(complete, floors=complete.floors[:2])  # no EG
    mock_client.get_outputs.return_value = ()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert registered(hass, entry) == before
    assert own_device(hass, entry) == own

    options = {key: value for key, value in entry.options.items() if key != CONF_ROOMS}
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert registered(hass, entry) == before


@pytest.mark.parametrize("by_user", [False, True])
async def test_entity_id_never_starts_with_controme(hass: HomeAssistant, by_user: bool) -> None:
    name = "Flur" if by_user else "Controme Flur"
    device = official_device(hass, official_entry(hass), name=name)
    if by_user:
        dr.async_get(hass).async_update_device(device.id, name_by_user="Controme Flur")
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    assert registered(hass, entry) == {
        "1_6_20_valve_4": "sensor.flur_valve_4",
        "1_6_20_valve_opening": "sensor.flur_valve_opening",
        "1_6_20_heating": "binary_sensor.flur_heating",
        "1_6_20_return_28_00_00_00_00_00_12_00": "sensor.flur_return_28_00_00_00_00_00_12_00",
    }


async def test_entity_id_with_controme_area(hass: HomeAssistant) -> None:
    device = official_device(hass, official_entry(hass), name="Flur")
    area = ar.async_get(hass).async_create("Controme")
    dr.async_get(hass).async_update_device(device.id, area_id=area.id)
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    assert registered(hass, entry)["1_6_20_heating"] == "binary_sensor.flur_heating"


async def test_entity_id_with_controme_room_name(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    def rename(rooms: dict[int, dict[str, object]]) -> None:
        rooms[20]["name"] = "Controme Flur"

    mock_client.get_house.return_value = house(rename)
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    assert registered(hass, entry)["1_6_20_heating"] == "binary_sensor.room_20_heating"
