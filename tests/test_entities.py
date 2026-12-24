"""Room entities: values, names, unique IDs, availability. Devices: see test_devices.py."""

from __future__ import annotations

import copy
from collections.abc import Generator
from dataclasses import replace
from datetime import datetime
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from aiocontrome import (
    ContromeConnectionError,
    House,
    Output,
    OutputType,
    OutputTypeDetector,
)
from aiocontrome.parsers import parse_outs, parse_temps
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.controme_insights as integration
from custom_components.controme_insights.const import CONF_GATEWAYS, CONF_ROOMS, DOMAIN
from custom_components.controme_insights.sensor import ReturnFlowSensor

from .conftest import ENTRY_DATA, ENTRY_OPTIONS, TZ, load_fixture

POSITION = {1: OutputType.POSITION, 5: OutputType.POSITION, 6: OutputType.POSITION}

# unique ID → (entity ID, state) for temps.json and outs_pro_a.json. Unique IDs must never change.
EXPECTED = {
    "1_1_1_valve_1": ("sensor.buro_valve_output_1", "0.0"),
    "1_1_1_valve_2": ("sensor.buro_valve_output_2", "0.0"),
    "1_1_1_valve_opening": ("sensor.buro_valve_opening", "0.0"),
    "1_1_1_heating": ("binary_sensor.buro_heating", "off"),
    "1_1_1_return_28_00_00_00_00_00_02_00": ("sensor.buro_return_flow_buro", "25.69"),
    "1_1_1_return_28_00_00_00_00_00_03_00": ("sensor.buro_return_flow_buro_vorne", "27.44"),
    "1_5_14_valve_4": ("sensor.bad_valve_output_4", "0.0"),
    "1_5_14_valve_opening": ("sensor.bad_valve_opening", "0.0"),
    "1_5_14_heating": ("binary_sensor.bad_heating", "off"),
    "1_5_14_return_28_00_00_00_00_00_04_00": ("sensor.bad_return_flow_bad_rl", "26.69"),
    "1_5_16_valve_1": ("sensor.schlafzimmer_valve_output_1", "0.0"),
    "1_5_16_valve_opening": ("sensor.schlafzimmer_valve_opening", "0.0"),
    "1_5_16_heating": ("binary_sensor.schlafzimmer_heating", "off"),
    "1_5_16_return_28_00_00_00_00_00_05_00": (
        "sensor.schlafzimmer_return_flow_schlafzimmer_rl",
        "26.25",
    ),
    "1_5_17_valve_3": ("sensor.kinderzimmer_valve_output_3", "0.0"),
    "1_5_17_valve_opening": ("sensor.kinderzimmer_valve_opening", "0.0"),
    "1_5_17_heating": ("binary_sensor.kinderzimmer_heating", "off"),
    "1_5_17_return_28_00_00_00_00_00_08_00": (
        "sensor.kinderzimmer_return_flow_kinderzimmer_rl",
        "26.94",
    ),
    "1_5_18_valve_2": ("sensor.gastezimmer_valve_output_2", "12.0"),
    "1_5_18_valve_opening": ("sensor.gastezimmer_valve_opening", "12.0"),
    "1_5_18_heating": ("binary_sensor.gastezimmer_heating", "on"),
    "1_5_18_return_28_00_00_00_00_00_0b_00": (
        "sensor.gastezimmer_return_flow_gaeste_rl",
        "26.69",
    ),
    "1_6_15_valve_1": ("sensor.kuche_valve_output_1", "0.0"),
    "1_6_15_valve_opening": ("sensor.kuche_valve_opening", "0.0"),
    "1_6_15_heating": ("binary_sensor.kuche_heating", "off"),
    "1_6_15_return_28_00_00_00_00_00_01_00": ("sensor.kuche_return_flow_kueche_rl", "23.81"),
    "1_6_19_valve_2": ("sensor.wohnzimmer_valve_output_2", "0.0"),
    "1_6_19_valve_3": ("sensor.wohnzimmer_valve_output_3", "0.0"),
    "1_6_19_valve_opening": ("sensor.wohnzimmer_valve_opening", "0.0"),
    "1_6_19_heating": ("binary_sensor.wohnzimmer_heating", "off"),
    "1_6_19_return_28_00_00_00_00_00_0e_00": (
        "sensor.wohnzimmer_return_flow_wohnzimmer_rl",
        "24.44",
    ),
    "1_6_19_return_28_00_00_00_00_00_0f_00": (
        "sensor.wohnzimmer_return_flow_wohnzimmer_rl_randzone",
        "24.12",
    ),
    "1_6_20_valve_4": ("sensor.flur_valve_output_4", "0.0"),
    "1_6_20_valve_opening": ("sensor.flur_valve_opening", "0.0"),
    "1_6_20_heating": ("binary_sensor.flur_heating", "off"),
    "1_6_20_return_28_00_00_00_00_00_12_00": ("sensor.flur_return_flow_flur_rl", "24.12"),
    "1_6_23_valve_5": ("sensor.gasteklo_valve_output_5", "0.0"),
    "1_6_23_valve_opening": ("sensor.gasteklo_valve_opening", "0.0"),
    "1_6_23_heating": ("binary_sensor.gasteklo_heating", "off"),
    "1_6_23_return_28_00_00_00_00_00_15_00": (
        "sensor.gasteklo_return_flow_gaesteklo_rl",
        "24.19",
    ),
}  # Room 24 has neither outputs nor return sensors, room 26 is not selected.


@pytest.fixture(autouse=True)
def no_duplicates_logged(caplog: pytest.LogCaptureFixture) -> Generator[None]:
    """Home Assistant logs entities with a unique ID that is already in use."""
    yield
    for record in caplog.get_records("call"):
        assert "unique ID" not in record.getMessage()
        assert "already exists" not in record.getMessage()


def outputs(name: str, types: dict[int, OutputType] | None = None) -> tuple[Output, ...]:
    return parse_outs(load_fixture(name), OutputTypeDetector(types))


def house(change: Any = None) -> House:
    """House of temps.json; ``change`` edits the raw rooms by ID."""
    raw = copy.deepcopy(load_fixture("temps.json"))
    if change:
        change({room["id"]: room for floor in raw for room in floor["raeume"]})
    return parse_temps(raw, house_id=1, tz=TZ)


def entry_with(**changes: Any) -> MockConfigEntry:
    return MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, options={**ENTRY_OPTIONS, **changes})


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.house.async_refresh()
    await entry.runtime_data.outputs.async_refresh()
    await hass.async_block_till_done()


def state(hass: HomeAssistant, entity_id: str) -> State:
    result = hass.states.get(entity_id)
    assert result is not None, entity_id
    return result


def registered(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    return {entity.unique_id: entity.entity_id for entity in entities}


@pytest.fixture(autouse=True)
def configured_types(mock_client: MagicMock) -> None:
    mock_client.get_outputs.return_value = outputs("outs_pro_a.json", POSITION)


async def test_all_entities(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    await setup(hass, config_entry)
    entity_ids = registered(hass, config_entry)
    actual = {uid: (eid, state(hass, eid).state) for uid, eid in entity_ids.items()}
    assert actual == EXPECTED
    assert not [eid for eid in entity_ids.values() if eid.split(".")[1].startswith("controme_")]


async def test_attributes(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    await setup(hass, config_entry)

    flow = state(hass, "sensor.wohnzimmer_return_flow_wohnzimmer_rl").attributes
    assert flow["friendly_name"] == "Wohnzimmer Return flow wohnzimmer_rl"
    assert flow["sensor_id"] == "28_00_00_00_00_00_0e_00"
    assert flow["connection"] == "onewire_temperature"
    assert flow["last_transmission"] == datetime(2026, 11, 13, 11, 24, tzinfo=TZ)
    assert flow["device_class"] == "temperature"
    assert flow["unit_of_measurement"] == "°C"
    assert flow["state_class"] == "measurement"

    for name in ("valve_output_2", "valve_opening"):
        valve = state(hass, f"sensor.wohnzimmer_{name}").attributes
        assert valve["unit_of_measurement"] == "%"
        assert valve["state_class"] == "measurement"
        assert "device_class" not in valve
    assert state(hass, "binary_sensor.wohnzimmer_heating").attributes["device_class"] == "heat"


async def test_german_names(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    hass.config.language = "de"
    await setup(hass, config_entry)
    names = {
        uid: state(hass, eid).attributes["friendly_name"]
        for uid, eid in registered(hass, config_entry).items()
        if uid.startswith("1_6_20_")
    }
    assert names == {
        "1_6_20_valve_4": "Flur Ventil Ausgang 4",
        "1_6_20_valve_opening": "Flur Ventilöffnung",
        "1_6_20_heating": "Flur Heizt",
        "1_6_20_return_28_00_00_00_00_00_12_00": "Flur Rücklauf flur_rl",
    }


async def test_last_transmission_is_not_recorded(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    await setup(hass, config_entry)
    info = state(hass, "sensor.wohnzimmer_return_flow_wohnzimmer_rl").state_info
    assert info is not None
    assert "last_transmission" in info["unrecorded_attributes"]
    assert not {"sensor_id", "connection"} & info["unrecorded_attributes"]


async def test_mean_opening(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    mock_client.get_outputs.return_value = outputs("outs_pro_b.json", POSITION)
    await setup(hass, config_entry)
    assert state(hass, "sensor.buro_valve_output_1").state == "29.0"
    assert state(hass, "sensor.buro_valve_output_2").state == "0.0"
    assert state(hass, "sensor.buro_valve_opening").state == "14.5"
    assert state(hass, "binary_sensor.buro_heating").state == "on"


async def test_relay(hass: HomeAssistant, mock_client: MagicMock) -> None:
    mock_client.get_outputs.return_value = outputs(
        "synthetic_outs_relay.json", {6: OutputType.RELAY}
    )
    entry = entry_with()
    await setup(hass, entry)
    assert state(hass, "sensor.kuche_valve_output_1").state == "100.0"
    assert state(hass, "sensor.kuche_valve_output_2").state == "0.0"
    share = state(hass, "sensor.kuche_share_of_open_outputs")
    assert share.state == "50.0"
    assert share.attributes["friendly_name"] == "Küche Share of open outputs"
    assert state(hass, "binary_sensor.kuche_heating").state == "on"
    # Same key as the mean opening: changing the gateway type keeps the entity.
    assert registered(hass, entry)["1_6_15_valve_opening"] == share.entity_id


async def test_unknown_type_then_detected(hass: HomeAssistant, mock_client: MagicMock) -> None:
    detector = OutputTypeDetector()
    raw = load_fixture("synthetic_outs_relay.json")
    mock_client.get_outputs.return_value = parse_outs(raw, detector)
    entry = entry_with()
    await setup(hass, entry)
    for name in ("valve_output_1", "valve_output_2", "valve_opening"):
        assert state(hass, f"sensor.kuche_{name}").state == STATE_UNKNOWN
    assert state(hass, "binary_sensor.kuche_heating").state == "on"

    raw[0]["raeume"][0]["ausgang"]["1"] = 40
    mock_client.get_outputs.return_value = parse_outs(raw, detector)
    await refresh(hass, entry)
    assert state(hass, "sensor.kuche_valve_output_1").state == "40.0"
    assert state(hass, "sensor.kuche_valve_opening").state == "20.0"
    assert state(hass, "sensor.wohnzimmer_valve_output_3").state == "1.0"


async def test_mean_is_unknown_if_one_type_is_unknown(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    mock_client.get_outputs.return_value = (
        Output(6, 19, 2, 50, OutputType.POSITION),
        Output(6, 19, 3, 1, OutputType.UNKNOWN),
    )
    await setup(hass, config_entry)
    assert state(hass, "sensor.wohnzimmer_valve_output_2").state == "50.0"
    assert state(hass, "sensor.wohnzimmer_valve_opening").state == STATE_UNKNOWN


async def test_output_types_from_options(hass: HomeAssistant, mock_client: MagicMock) -> None:
    gateways = [
        {"name": "A", "floors": [1, 5], "type": "position"},
        {"name": "B", "floors": [6], "type": "relay"},
        {"name": "C", "floors": [7], "type": "auto"},
    ]
    await setup(hass, entry_with(**{CONF_GATEWAYS: gateways}))
    client_class = cast(MagicMock, vars(integration)["ContromeClient"])
    assert client_class.call_args.kwargs["output_types"] == {
        1: OutputType.POSITION,
        5: OutputType.POSITION,
        6: OutputType.RELAY,
    }


async def test_only_selected_rooms(hass: HomeAssistant) -> None:
    entry = entry_with(**{CONF_ROOMS: [19, 24, 26]})
    await setup(hass, entry)
    assert set(registered(hass, entry)) == {uid for uid in EXPECTED if uid.startswith("1_6_19_")}


async def test_missing_output_and_sensor(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    await setup(hass, config_entry)
    before = registered(hass, config_entry)

    def drop_sensor(rooms: dict[int, Any]) -> None:
        rooms[19]["sensoren"] = [
            s for s in rooms[19]["sensoren"] if s["beschreibung"] != "wohnzimmer_rl"
        ]

    all_outputs = mock_client.get_outputs.return_value
    mock_client.get_house.return_value = house(drop_sensor)
    mock_client.get_outputs.return_value = tuple(
        o for o in all_outputs if o.key != (6, 19, 2) and o.room_id != 20
    )
    await refresh(hass, config_entry)

    flow = state(hass, "sensor.wohnzimmer_return_flow_wohnzimmer_rl")
    assert flow.state == STATE_UNAVAILABLE
    assert state(hass, "sensor.wohnzimmer_return_flow_wohnzimmer_rl_randzone").state == "24.12"
    assert state(hass, "sensor.wohnzimmer_valve_output_2").state == STATE_UNAVAILABLE
    assert state(hass, "sensor.wohnzimmer_valve_output_3").state == "0.0"
    assert state(hass, "sensor.wohnzimmer_valve_opening").state == "0.0"  # remaining output
    for entity_id in (
        "sensor.flur_valve_output_4",
        "sensor.flur_valve_opening",
        "binary_sensor.flur_heating",
    ):
        assert state(hass, entity_id).state == STATE_UNAVAILABLE

    # Nothing is removed, not even by a reload with the incomplete answers.
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert registered(hass, config_entry) == before

    mock_client.get_house.return_value = house()
    mock_client.get_outputs.return_value = all_outputs
    await refresh(hass, config_entry)
    assert {
        uid: (eid, state(hass, eid).state) for uid, eid in registered(hass, config_entry).items()
    } == EXPECTED


async def test_sensor_without_value_and_description(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    def change(rooms: dict[int, Any]) -> None:
        rooms[20]["sensoren"][0].update(wert=None, letzte_uebertragung=None, beschreibung="")

    mock_client.get_house.return_value = house(change)
    await setup(hass, config_entry)
    flow = state(hass, registered(hass, config_entry)["1_6_20_return_28_00_00_00_00_00_12_00"])
    assert flow.state == STATE_UNKNOWN
    assert flow.attributes["last_transmission"] is None
    assert flow.attributes["friendly_name"] == "Flur Return flow 28_00_00_00_00_00_12_00"


async def test_radio_sensor_id_in_unique_id(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    def change(rooms: dict[int, Any]) -> None:
        rooms[20]["sensoren"][0]["name"] = "05:00:00:AB"

    mock_client.get_house.return_value = house(change)
    await setup(hass, config_entry)
    entity_id = registered(hass, config_entry)["1_6_20_return_05_00_00_ab"]
    assert state(hass, entity_id).attributes["sensor_id"] == "05:00:00:AB"


@pytest.mark.parametrize(
    ("method", "failing"),
    [("get_house", "return"), ("get_outputs", "valve")],
)
async def test_failure_affects_only_its_own_entities(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    method: str,
    failing: str,
) -> None:
    await setup(hass, config_entry)
    count = len(hass.states.async_all(("sensor", "binary_sensor")))
    getattr(mock_client, method).side_effect = ContromeConnectionError("Timeout")
    await refresh(hass, config_entry)
    for uid, (entity_id, value) in EXPECTED.items():
        failed = ("return" in uid) == (failing == "return")
        assert state(hass, entity_id).state == (STATE_UNAVAILABLE if failed else value)

    getattr(mock_client, method).side_effect = None
    await refresh(hass, config_entry)
    for entity_id, value in EXPECTED.values():
        assert state(hass, entity_id).state == value
    # No duplicates after the recovery.
    assert set(registered(hass, config_entry)) == set(EXPECTED)
    assert len(hass.states.async_all(("sensor", "binary_sensor"))) == count == len(EXPECTED)


async def test_new_output_and_sensor_while_running(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    before = set(registered(hass, entry))

    def add_sensors(rooms: dict[int, Any]) -> None:
        for room_id, sensor_id in (
            (20, "28_00_00_00_00_00_aa_00"),
            (19, "28_00_00_00_00_00_bb_00"),
        ):
            new = {**rooms[room_id]["sensoren"][0], "name": sensor_id, "beschreibung": "neu"}
            rooms[room_id]["sensoren"].append(new)

    mock_client.get_house.return_value = house(add_sensors)
    mock_client.get_outputs.return_value += (
        Output(6, 20, 9, 30, OutputType.POSITION),
        Output(6, 19, 8, 30, OutputType.POSITION),
    )
    await refresh(hass, entry)
    added = {"1_6_20_valve_9", "1_6_20_return_28_00_00_00_00_00_aa_00"}
    assert set(registered(hass, entry)) == before | added  # nothing for room 19 (not selected)
    assert state(hass, "sensor.flur_valve_output_9").state == "30.0"
    assert state(hass, "sensor.flur_return_flow_neu").state == "24.12"
    assert state(hass, "sensor.flur_valve_opening").state == "15.0"

    mock_client.get_outputs.side_effect = ContromeConnectionError("Timeout")
    await refresh(hass, entry)
    mock_client.get_outputs.side_effect = None
    await refresh(hass, entry)
    assert set(registered(hass, entry)) == before | added
    assert len(hass.states.async_all(("sensor", "binary_sensor"))) == len(before | added)


async def test_unload_stops_updates(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    await setup(hass, config_entry)
    data = config_entry.runtime_data
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    for entity_id, _ in EXPECTED.values():
        assert state(hass, entity_id).state == STATE_UNAVAILABLE
    # Later data no longer add entities.
    before = registered(hass, config_entry)
    new = Output(6, 20, 9, 30, OutputType.POSITION)
    data.outputs.async_set_updated_data((*data.outputs.data, new))
    await hass.async_block_till_done()
    assert registered(hass, config_entry) == before


async def test_room_moved_to_another_floor(hass: HomeAssistant, mock_client: MagicMock) -> None:
    entry = entry_with(**{CONF_ROOMS: [20]})
    await setup(hass, entry)
    old = registered(hass, entry)
    moved = house()
    flur = next(room for room in moved.rooms if room.id == 20)
    mock_client.get_house.return_value = replace(
        moved,
        floors=tuple(
            replace(
                floor,
                rooms=(*floor.rooms, replace(flur, floor_id=5))
                if floor.id == 5
                else tuple(room for room in floor.rooms if room.id != 20),
            )
            for floor in moved.floors
        ),
    )
    mock_client.get_outputs.return_value = (Output(5, 20, 4, 30, OutputType.POSITION),)
    await refresh(hass, entry)
    # The floor is part of the unique ID: new entities, and the old ones report nothing.
    current = registered(hass, entry)
    assert set(current) == set(old) | {uid.replace("1_6_", "1_5_") for uid in old}
    for uid, entity_id in current.items():
        assert (state(hass, entity_id).state == STATE_UNAVAILABLE) is (uid in old)


def test_missing_sensor_has_no_value_and_attributes(hass: HomeAssistant) -> None:
    room = next(room for room in house().rooms if room.id == 20)
    gone = replace(room.return_sensors[0], id="gone")
    coordinator = MagicMock(data=house(), hass=hass)
    entity = ReturnFlowSensor(coordinator, room, "uid", "return_gone", gone)
    assert entity.available is False
    assert entity.extra_state_attributes is None
    assert entity.native_value is None
