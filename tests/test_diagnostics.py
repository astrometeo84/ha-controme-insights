"""Diagnostics tests: everything secret or identifying is redacted."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import html
import json
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, call
from urllib.parse import quote, quote_plus

import pytest
from aiocontrome import (
    REDACTED,
    ContromeAuthError,
    ContromeClient,
    ContromeConnectionError,
    ContromeError,
    ContromeResponseError,
    House,
    Room,
)
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.controme_insights.const import (
    CONF_GATEWAYS,
    CONF_HOUSE_ID,
    CONF_ROOMS,
    CONF_SYSTEM_SENSORS,
    DOMAIN,
)
from custom_components.controme_insights.diagnostics import (
    _Names,
    _Scrubber,
    async_get_config_entry_diagnostics,
)

from .conftest import (
    BASE_URL,
    ENTRY_DATA,
    ENTRY_OPTIONS,
    HOST,
    RAW_FIXTURES,
    SYSTEM_SENSORS,
    TEST_PASSWORD,
    TEST_USER,
    TZ,
    assert_no_credentials,
    load_fixture,
)

SENSOR_ID = re.compile(r"[0-9a-f]{2}(?:_[0-9a-f]{2}){7}", re.IGNORECASE)
MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){3,5}", re.IGNORECASE)
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
SPECIAL_PASSWORD = "pw&test+SECRET% x"
"""Changes under HTML escaping and URL encoding; the space makes quote and quote_plus differ."""


async def _diagnostics(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return await async_get_config_entry_diagnostics(hass, entry)


def _assert_redacted(diagnostics: dict[str, Any]) -> str:
    text = json.dumps(diagnostics)  # also proves it is plain JSON
    assert_no_credentials(text)
    assert HOST not in text
    assert SENSOR_ID.search(text) is None
    assert MAC.search(text) is None
    assert IPV4.search(text) is None
    return text


async def test_diagnostics_are_redacted(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    diagnostics = await _diagnostics(hass, config_entry)
    _assert_redacted(diagnostics)

    entry = diagnostics["entry"]
    assert entry["title"] == REDACTED
    assert entry["data"] == {
        CONF_HOST: REDACTED,
        CONF_USERNAME: REDACTED,
        CONF_PASSWORD: REDACTED,
        CONF_HOUSE_ID: 1,
    }
    # Options keep their structure; only the sensor IDs become placeholders.
    options = entry["options"]
    assert options[CONF_ROOMS] == ENTRY_OPTIONS[CONF_ROOMS]
    assert options[CONF_GATEWAYS] == ENTRY_OPTIONS[CONF_GATEWAYS]
    assert len(options[CONF_SYSTEM_SENSORS]) == len(SYSTEM_SENSORS)
    assert options[CONF_SYSTEM_SENSORS] == [
        "**onewire_temperature_1**",
        "**onewire_temperature_2**",
        "**onewire_temperature_3**",
        "**virtual_1**",
    ]

    # Same placeholder for the same sensor in options and data.
    temps = json.dumps(diagnostics["data"]["temps"])
    assert all(placeholder in temps for placeholder in options[CONF_SYSTEM_SENSORS])

    assert diagnostics["info"]["branch"] == "uiv2"
    assert set(diagnostics["coordinators"]) == {
        "temps",
        "outs",
        "room_details",
        "upcomingoffsets",
        "fps",
    }
    for status in diagnostics["coordinators"].values():
        assert status["last_update_success"] is True
        assert datetime.fromisoformat(status["last_update_success_time"]).tzinfo is not None
        assert status["last_exception"] is None
    assert diagnostics["data"]["temps"]["floors"]


async def test_diagnostics_error_text_is_scrubbed(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    # Defence in depth: even if an error text carried host or credentials, they are removed.
    mock_client.get_room_details.side_effect = ContromeConnectionError(
        f"Error requesting {BASE_URL}/get/json/v1/1/room_details/: "
        f"{TEST_USER} {TEST_PASSWORD} 192.0.2.10 username"
    )
    diagnostics = await _diagnostics(hass, config_entry)
    _assert_redacted(diagnostics)
    status = diagnostics["coordinators"]["room_details"]
    assert status["last_update_success"] is False
    assert status["last_update_success_time"] is None
    assert status["last_exception"] == (
        f"UpdateFailed: Error requesting {REDACTED}/get/json/v1/1/room_details/: "
        f"{REDACTED} {REDACTED} {REDACTED} username"
    )
    assert diagnostics["data"]["room_details"] is None


async def test_diagnostics_platform_is_registered(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    # Through Home Assistant's diagnostics component, as the "Download diagnostics" button.
    assert await async_setup_component(hass, "diagnostics", {})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    _assert_redacted(diagnostics)
    assert diagnostics["entry"]["title"] == REDACTED


async def test_diagnostics_scrub_encoded_password_forms(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"Controme ({HOST})",
        data={**ENTRY_DATA, CONF_PASSWORD: SPECIAL_PASSWORD},
        options=ENTRY_OPTIONS,
        unique_id=BASE_URL,
    )
    token = base64.b64encode(f"{TEST_USER}:{SPECIAL_PASSWORD}".encode()).decode()
    forms = [
        SPECIAL_PASSWORD,
        html.escape(SPECIAL_PASSWORD),
        quote(SPECIAL_PASSWORD),
        quote_plus(SPECIAL_PASSWORD),
        f"Basic {token}",
        token,
    ]
    mock_client.get_fps.side_effect = ContromeConnectionError("echo: " + " | ".join(forms))
    diagnostics = await _diagnostics(hass, entry)
    text = _assert_redacted(diagnostics)
    for form in forms:
        assert form not in text
    assert diagnostics["coordinators"]["fps"]["last_exception"] == (
        "UpdateFailed: echo: " + " | ".join([REDACTED] * len(forms))
    )


@pytest.mark.parametrize(
    ("username", "password", "text", "expected"),
    [
        pytest.param("", "", "user-test pw-test-SECRET", "user-test pw-test-SECRET", id="empty"),
        pytest.param(
            "", "pw-test-SECRET", "pw-test-SECRET user", f"{REDACTED} user", id="no_username"
        ),
        pytest.param(
            "u:x",
            "pw-test-SECRET",
            "u:x pw-test-SECRET",
            f"{REDACTED} {REDACTED}",
            id="username_with_colon",
        ),
    ],
)
def test_scrubber_edge_cases(username: str, password: str, text: str, expected: str) -> None:
    # Empty values are skipped; a colon in the username prevents a Basic Auth token.
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "controme.test", CONF_USERNAME: username, CONF_PASSWORD: password},
    )
    assert _Scrubber(entry, "http://controme.test")(text) == expected


def _strings(data: Any) -> Iterator[str]:
    """All texts of JSON-like data, dict keys included."""
    if isinstance(data, dict):
        for key, item in data.items():
            yield key
            yield from _strings(item)
    elif isinstance(data, list):
        for item in data:
            yield from _strings(item)
    elif isinstance(data, str):
        yield data


def _words(text: str) -> str:
    """Lower case, umlauts transcribed, one space around every word.

    Deliberately not the regular expression of the implementation.
    """
    for umlaut, transcription in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.lower().replace(umlaut, transcription)
    return f" {' '.join(''.join(c if c.isalnum() else ' ' for c in text).split())} "


def _leaks(data: Any, names: set[str]) -> list[tuple[str, str]]:
    return [(n, text) for text in _strings(data) for n in names if _words(n) in _words(text)]


def _fixture_room_names() -> set[str]:
    return {room["name"] for floor in load_fixture("temps.json") for room in floor["raeume"]} | {
        room["roomName"]
        for floor in load_fixture("room_details_morning.json")
        for room in floor["rooms"]
    }


def _rename_rooms(house: House, names: dict[int, str]) -> House:
    def rename(room: Room) -> Room:
        return dataclasses.replace(room, name=names.get(room.id, room.name))

    return dataclasses.replace(
        house,
        floors=tuple(
            dataclasses.replace(floor, rooms=tuple(rename(room) for room in floor.rooms))
            for floor in house.floors
        ),
    )


def _temps_rooms(diagnostics: dict[str, Any]) -> dict[int, dict[str, Any]]:
    floors = diagnostics["data"]["temps"]["floors"]
    return {room["id"]: room for floor in floors for room in floor["rooms"]}


async def test_diagnostics_contain_no_room_names(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    names = _fixture_room_names()
    assert {"Gästeklo", "Küche", "hk_verteiler"} <= names
    # The check itself finds transcribed names inside snake_case.
    assert _leaks(["x_gaesteklo_rl"], names)

    diagnostics = await _diagnostics(hass, config_entry)
    assert _leaks(diagnostics, names) == []

    rooms = _temps_rooms(diagnostics)
    assert len(rooms) == 11
    assert all(room["name"] == f"Raum {room_id}" for room_id, room in rooms.items())
    details = diagnostics["data"]["room_details"]
    assert len(details) == 11
    assert all(room["name"] == f"Raum {room['id']}" for room in details)

    assert [s["description"] for s in rooms[14]["sensors"]] == [
        "Raum 14_rl",
        "raumcontroller_lf_Raum 14_neu",
    ]
    assert [s["description"] for s in rooms[23]["sensors"]] == ["Raum 23_rl", "Raum 23_rt"]
    fps = diagnostics["data"]["fps"]
    assert fps["66"]["name"] == "WP überheizen Raum 23"
    assert "Zieltemperatur im Raum 23 bis" in fps["66"]["description"]


async def test_diagnostics_keep_other_names_readable(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    diagnostics = await _diagnostics(hass, config_entry)
    data = diagnostics["data"]
    assert [floor["name"] for floor in data["temps"]["floors"]] == [
        "Dachgeschoss",
        "1. OG",
        "EG",
        "Keller",
    ]
    assert {"Anwesenheit 1", "Nachts"} <= {s["name"] for s in data["room_details"][0]["scenes"]}
    assert data["fps"]["57"]["name"] == "WP überheizen"
    # Known limits: a short form, and a name that no room has any more.
    assert _temps_rooms(diagnostics)[18]["sensors"][0]["description"] == "gaeste_rl"
    assert data["fps"]["67"]["name"] == "WP überheizen Hobbyraum"


async def test_diagnostics_replace_room_names_in_options_and_errors(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    gateways = [{"name": "Gateway Bad", "floors": [5], "type": "position"}]
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        options={**ENTRY_OPTIONS, CONF_GATEWAYS: gateways},
        unique_id=BASE_URL,
    )
    mock_client.get_fps.side_effect = ContromeConnectionError(
        f"{BASE_URL}: Küche, kueche_rl, BAD, Badheizung"
    )
    diagnostics = await _diagnostics(hass, entry)
    _assert_redacted(diagnostics)
    assert diagnostics["entry"]["options"][CONF_GATEWAYS] == [
        {"name": "Gateway Raum 14", "floors": [5], "type": "position"}
    ]
    assert diagnostics["coordinators"]["fps"]["last_exception"] == (
        f"UpdateFailed: {REDACTED}: Raum 15, Raum 15_rl, Raum 14, Badheizung"
    )


async def test_diagnostics_room_names_without_room_details(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    mock_client.get_room_details.side_effect = ContromeConnectionError("no answer")
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["data"]["room_details"] is None
    assert _leaks(diagnostics, _fixture_room_names()) == []


async def test_diagnostics_room_names_only_from_room_details(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    await _diagnostics(hass, config_entry)
    config_entry.runtime_data.house.data = None
    config_entry.runtime_data.outputs.data = None
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["data"]["temps"] is None
    assert diagnostics["data"]["outs"] is None
    assert diagnostics["data"]["fps"]["66"]["name"] == "WP überheizen Raum 23"
    assert _leaks(diagnostics, _fixture_room_names()) == []


async def test_diagnostics_room_name_fields_use_own_id(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    # Shared (1, 14), blank (16), looking like the label of another room (17), and a name that
    # occurs in placeholders (18).
    names = {1: "Bad", 14: "Bad", 16: " ", 17: "Raum 20", 18: "Virtual"}
    mock_client.get_house.return_value = _rename_rooms(mock_client.get_house.return_value, names)
    mock_client.get_room_details.return_value = tuple(
        dataclasses.replace(room, name=names.get(room.id, room.name))
        for room in mock_client.get_room_details.return_value
    )
    diagnostics = await _diagnostics(hass, config_entry)
    rooms = _temps_rooms(diagnostics)
    assert all(room["name"] == f"Raum {room_id}" for room_id, room in rooms.items())
    details = diagnostics["data"]["room_details"]
    assert [room["name"] for room in details] == [f"Raum {room['id']}" for room in details]
    assert {1, 14, 16, 17, 18} <= {room["id"] for room in details}
    assert rooms[14]["sensors"][0]["description"] == "Raum 1/14_rl"
    assert diagnostics["data"]["fps"]["68"]["name"] == "WP überheizen Raum 1/14"
    # The sensor placeholders are the same in options and data.
    placeholders = diagnostics["entry"]["options"][CONF_SYSTEM_SENSORS]
    assert placeholders[-1] == "**virtual_1**"
    assert [sensor["id"] for sensor in rooms[26]["sensors"]] == placeholders


@pytest.mark.parametrize(
    ("rooms", "text", "expected"),
    [
        pytest.param([(23, "Gästeklo")], "GÄSTEKLO Gaesteklo", "Raum 23 Raum 23", id="ae"),
        pytest.param([(23, "Gaesteklo")], "gästeklo_rl", "Raum 23_rl", id="ae_reverse"),
        pytest.param([(2, "Höhle")], "höhle hoehle", "Raum 2 Raum 2", id="oe"),
        pytest.param([(15, "Küche")], "küche KUECHE", "Raum 15 Raum 15", id="ue"),
        pytest.param([(3, "Außen")], "außen aussen AUẞEN", "Raum 3 Raum 3 Raum 3", id="ss"),
        pytest.param([(1, "Bad"), (2, "Bad OG")], "Bad OG, Bad", "Raum 2, Raum 1", id="longest"),
        pytest.param([(2, "Bad OG")], "bad_og_rl Bad-OG", "Raum 2_rl Raum 2", id="separators"),
        pytest.param(
            [(8, "Bad"), (1, "bad"), (8, "Bad")], "bad_rl", "Raum 1/8_rl", id="shared_name"
        ),
        pytest.param(
            [(1, "Gästeklo"), (2, "gaesteklo")], "Gästeklo", "Raum 1/2", id="shared_transcribed"
        ),
        pytest.param([(1, ""), (2, " "), (3, "_")], "a _ b", "a _ b", id="blank"),
        pytest.param([(1, "Bad")], "Badheizung Bad2 Freibad", "Badheizung Bad2 Freibad", id="part"),
        pytest.param([(1, "Bad (neu)")], "Bad (neu) x", "Raum 1) x", id="regex_characters"),
        pytest.param([(14, "Raum 3"), (3, "Bad")], "Raum 3 Bad", "Raum 14 Raum 3", id="one_pass"),
        pytest.param(
            [(1, "Virtual"), (2, "Redacted")],
            f"**virtual_1** {REDACTED} virtual_1 redacted",
            f"**virtual_1** {REDACTED} Raum 1_1 Raum 2",
            id="placeholders",
        ),
        pytest.param([(2, "Bad/WC")], "bad_wc_rl", "Raum 2_rl", id="slash"),
        pytest.param([(2, "Kind (Max)")], "kind_max_rl", "Raum 2_rl", id="parentheses"),
        pytest.param([(2, "Bad 1.OG")], "bad_1_og_rl", "Raum 2_rl", id="dot"),
        pytest.param([(1, "11")], "2026-11-13", "2026-11-13", id="number"),
        pytest.param([(1, "10/30")], "2026-10-30 10/30", "2026-10-30 10/30", id="numbers"),
        pytest.param([(1, "10/30 a")], "10-30-a", "Raum 1", id="numbers_and_letter"),
        pytest.param([(10, "Bad"), (2, "Bad")], "Bad", "Raum 2/10", id="ids_sorted_as_numbers"),
        pytest.param(
            [(14, "Raum 1")],
            "raum_1_soll raum_1_ziel raum_1_rl xraum_1_soll",
            "raum_1_soll raum_1_ziel Raum 14_rl xraum_1_soll",
            id="fps_variables",
        ),
        pytest.param([(1, "Bad")], "**Bad**", "**Raum 1**", id="asterisks_are_no_placeholder"),
    ],
)
def test_room_names_in_text(rooms: list[tuple[int, str]], text: str, expected: str) -> None:
    assert _Names(rooms).text(text) == expected


async def test_diagnostics_redact_before_replacing_room_names(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    # A room name inside the password or a sensor ID must not break their redaction.
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, CONF_PASSWORD: "Bad-1234"},
        options=ENTRY_OPTIONS,
        unique_id=BASE_URL,
    )
    mock_client.get_house.return_value = _rename_rooms(
        mock_client.get_house.return_value, {1: "00 0c"}
    )
    mock_client.get_fps.side_effect = ContromeConnectionError("echo Bad-1234 Bad")
    diagnostics = await _diagnostics(hass, entry)
    assert diagnostics["coordinators"]["fps"]["last_exception"] == (
        f"UpdateFailed: echo {REDACTED} Raum 14"
    )
    placeholders = diagnostics["entry"]["options"][CONF_SYSTEM_SENSORS]
    assert placeholders[-1] == "**virtual_1**"  # 12_00_…_00_0c
    assert [s["id"] for s in _temps_rooms(diagnostics)[26]["sensors"]] == placeholders


async def test_diagnostics_keep_fps_formulas(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    mock_client.get_house.return_value = _rename_rooms(
        mock_client.get_house.return_value, {17: "Max", 14: "Raum 23"}
    )
    original = mock_client.get_fps.return_value[66].formula
    assert original.startswith("max(") and "raum_23_soll" in original
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["data"]["fps"]["66"]["formula"] == original


@pytest.mark.parametrize(
    ("house_name", "field", "label"),
    [
        pytest.param("Müller", REDACTED, REDACTED, id="set"),
        pytest.param("", "", None, id="empty"),
        pytest.param(" ", " ", None, id="blank"),
        pytest.param("12", REDACTED, None, id="number"),
        pytest.param("bad", REDACTED, None, id="same_as_room"),
    ],
)
async def test_diagnostics_redact_house_name(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    house_name: str,
    field: str,
    label: str | None,
) -> None:
    # ``label`` replaces "Müller" in texts; None: the text stays, only "Bad" is a known name.
    mock_client.get_house.return_value = dataclasses.replace(
        mock_client.get_house.return_value, name=house_name
    )
    fps = mock_client.get_fps.return_value
    mock_client.get_fps.return_value = {
        **fps,
        66: dataclasses.replace(fps[66], name="WP Müller 12 Bad", formula="max(Müller, Bad)"),
    }
    mock_client.get_upcoming_offsets.side_effect = ContromeConnectionError(
        "MÜLLER, mueller_rl, Müllerhaus, bad_rl"
    )
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["data"]["temps"]["name"] == field
    block = diagnostics["data"]["fps"]["66"]
    assert block["name"] == f"WP {label or 'Müller'} 12 Raum 14"
    assert block["formula"] == "max(Müller, Bad)"
    assert diagnostics["coordinators"]["upcomingoffsets"]["last_exception"] == (
        f"UpdateFailed: {label or 'MÜLLER'}, {label or 'mueller'}_rl, Müllerhaus, Raum 14_rl"
    )


@pytest.mark.parametrize(
    ("house", "text", "expected"),
    [
        pytest.param("Bad", "Bad", "Raum 14", id="room_wins"),
        pytest.param("Haus Bad", "haus_bad bad", f"{REDACTED} Raum 14", id="longer_house_name"),
        pytest.param("Raum 3", "raum_3_soll Raum 3", f"raum_3_soll {REDACTED}", id="variable"),
        pytest.param("Virtual", "**virtual_1** virtual", f"**virtual_1** {REDACTED}", id="kind"),
    ],
)
def test_house_name_in_text(house: str, text: str, expected: str) -> None:
    assert _Names([(14, "Bad")], [house]).text(text) == expected


async def test_diagnostics_replace_room_names_in_info(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    mock_client.get_info.return_value = dataclasses.replace(
        mock_client.get_info.return_value, hardware="Pi im Flur"
    )
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["info"]["hardware"] == "Pi im Raum 20"


def test_room_names_change_values_but_not_keys() -> None:
    raw = {"Bad": [{"name": "bad", "id": 14, "on": True, "x": None}], "t": ("Bad", 1.5)}
    assert _Names([(14, "Bad")]).value(raw) == {
        "Bad": [{"name": "Raum 14", "id": 14, "on": True, "x": None}],
        "t": ["Raum 14", 1.5],
    }


# --- raw answers ----------------------------------------------------------------------------


def _raw_answers(mock_client: MagicMock, **answers: Any) -> None:
    """Replace single raw answers; an exception is raised, everything else returned."""

    def get_raw(endpoint: str) -> Any:
        answer = answers.get(endpoint, ...)
        if isinstance(answer, Exception):
            raise answer
        return load_fixture(RAW_FIXTURES[endpoint]) if answer is ... else answer

    mock_client.get_raw.side_effect = get_raw


async def test_raw_answers_are_requested_only_for_the_download(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    data = config_entry.runtime_data
    for coordinator in (data.house, data.outputs, data.room_details, data.upcoming, data.fps):
        await coordinator.async_refresh()
    mock_client.get_raw.assert_not_called()

    endpoints = ["info", "temps", "outs", "room_details", "upcomingoffsets", "fps"]
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert mock_client.get_raw.await_args_list == [call(name) for name in endpoints]
    assert list(diagnostics["raw"]) == endpoints
    # Nothing is cached: the next download asks again.
    await async_get_config_entry_diagnostics(hass, config_entry)
    assert mock_client.get_raw.await_count == 2 * len(endpoints)


async def test_raw_answers_are_requested_one_after_the_other(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    running: list[str] = []

    async def get_raw(endpoint: str) -> Any:
        running.append(endpoint)
        await asyncio.sleep(0)
        assert running == [endpoint]
        running.clear()
        return []

    mock_client.get_raw.side_effect = get_raw
    diagnostics = await _diagnostics(hass, config_entry)
    # A failed assertion above would be shown as an error here.
    assert diagnostics["raw"] == {name: [] for name in RAW_FIXTURES}


async def test_raw_answers_show_keys_the_parser_drops(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    temps = load_fixture("temps.json")
    temps[0]["raeume"][0]["brand_new_key"] = {"x": [1, None, True, "text"]}
    _raw_answers(mock_client, temps=temps)
    diagnostics = await _diagnostics(hass, config_entry)
    _assert_redacted(diagnostics)
    assert "brand_new_key" not in json.dumps(diagnostics["data"])
    raw = diagnostics["raw"]
    assert raw["temps"][0]["raeume"][0]["brand_new_key"] == {"x": [1, None, True, "text"]}
    assert raw["info"] == load_fixture("info.json")
    assert raw["upcomingoffsets"] == load_fixture("upcomingoffsets.json")
    assert raw["outs"][0]["raeume"][0] == {"ausgang": {"1": 0, " 2": 0}, "id": 1, "name": "Raum 1"}
    assert raw["fps"]["66"]["formula"] == load_fixture("fps.json")["66"]["formula"]


async def test_raw_name_fields_use_own_id(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    temps, outs = load_fixture("temps.json"), load_fixture("outs_pro_a.json")
    details = load_fixture("room_details_morning.json")
    temps[0]["hausname"] = "Müller"
    temps[1]["hausname"] = " "
    for floors, rooms_key, name_key in (
        (temps, "raeume", "name"),
        (outs, "raeume", "name"),
        (details, "rooms", "roomName"),
    ):
        rooms = {room["id"]: room for floor in floors for room in floor[rooms_key]}
        rooms[16][name_key] = rooms[14][name_key]  # shared
        rooms[17][name_key] = ""
        rooms[18][name_key] = "10/30"  # not replaced in texts
    _raw_answers(mock_client, temps=temps, outs=outs, room_details=details)
    diagnostics = await _diagnostics(hass, config_entry)
    raw = diagnostics["raw"]
    assert [floor["hausname"] for floor in raw["temps"]] == [REDACTED, " ", "", ""]
    for endpoint, rooms_key, name_key, count in (
        ("temps", "raeume", "name", 11),
        ("outs", "raeume", "name", 11),
        ("room_details", "rooms", "roomName", 11),
    ):
        rooms = [room for floor in raw[endpoint] for room in floor[rooms_key]]
        assert len(rooms) == count
        assert [room[name_key] for room in rooms] == [f"Raum {room['id']}" for room in rooms]


async def test_same_sensor_placeholder_in_options_data_and_raw(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    # The failed answer before temps/ mentions the last sensor: also part of the common numbering.
    _raw_answers(mock_client, info=ContromeResponseError(f"x {SYSTEM_SENSORS[2]}"))
    diagnostics = await _diagnostics(hass, config_entry)
    _assert_redacted(diagnostics)
    options = diagnostics["entry"]["options"][CONF_SYSTEM_SENSORS]
    assert len(set(options)) == len(SYSTEM_SENSORS)
    assert [s["id"] for s in _temps_rooms(diagnostics)[26]["sensors"]] == options
    fixture = [r for f in load_fixture("temps.json") for r in f["raeume"]]
    raw = [r for f in diagnostics["raw"]["temps"] for r in f["raeume"]]
    seen: dict[str, str] = {}
    for room, redacted in zip(fixture, raw, strict=True):
        for sensor, hidden in zip(room["sensoren"], redacted["sensoren"], strict=True):
            seen[sensor["name"]] = hidden["name"]
    assert [seen[sensor_id] for sensor_id in SYSTEM_SENSORS] == options
    assert diagnostics["raw"]["info"] == {"error": f"ContromeResponseError: x {options[2]}"}


async def test_no_credentials_in_raw_answers(hass: HomeAssistant, mock_client: MagicMock) -> None:
    # The password contains a room name and a sensor ID: it must be removed before both.
    password = "Bad&28_00_00_00_00_00_16_00 x"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, CONF_PASSWORD: password},
        options=ENTRY_OPTIONS,
        unique_id=BASE_URL,
    )
    token = base64.b64encode(f"{TEST_USER}:{password}".encode()).decode()
    forms = [password, html.escape(password), quote(password), quote_plus(password), token]
    text = " | ".join([*forms, TEST_USER, BASE_URL, HOST])
    clean = " | ".join([REDACTED] * (len(forms) + 3))
    _raw_answers(
        mock_client,
        info={"hw": text, "nested": [{"x": [text]}]},
        fps=ContromeConnectionError(f"{text} Küche"),
    )
    # The parsed data come from the same device.
    info = mock_client.get_info.return_value
    mock_client.get_info.return_value = dataclasses.replace(info, hardware=text)
    diagnostics = await _diagnostics(hass, entry)
    output = _assert_redacted(diagnostics)
    assert not [form for form in forms if form in output]
    assert diagnostics["raw"]["info"] == {"hw": clean, "nested": [{"x": [clean]}]}
    assert diagnostics["raw"]["fps"] == {"error": f"ContromeConnectionError: {clean} Raum 15"}
    assert diagnostics["info"]["hardware"] == clean


async def test_no_credentials_in_options_and_data(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    text = f"{TEST_USER} {TEST_PASSWORD} {HOST}"
    gateways = [{"name": text, "floors": [1], "type": "position"}]
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        options={**ENTRY_OPTIONS, CONF_GATEWAYS: gateways},
        unique_id=BASE_URL,
    )
    fps = mock_client.get_fps.return_value
    mock_client.get_fps.return_value = {
        **fps,
        64: dataclasses.replace(fps[64], name=text),
    }
    diagnostics = await _diagnostics(hass, entry)
    _assert_redacted(diagnostics)
    clean = " ".join([REDACTED] * 3)
    assert diagnostics["entry"]["options"][CONF_GATEWAYS][0]["name"] == clean
    assert diagnostics["data"]["fps"]["64"]["name"] == clean


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ContromeConnectionError("Timeout"), id="connection"),
        pytest.param(ContromeAuthError("HTTP 403", status=403), id="auth"),
        pytest.param(ValueError("no ContromeError"), id="unexpected"),
    ],
)
async def test_one_raw_answer_fails(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry, error: Exception
) -> None:
    _raw_answers(mock_client, temps=error)
    diagnostics = await _diagnostics(hass, config_entry)
    await hass.async_block_till_done()
    raw = diagnostics["raw"]
    assert raw["temps"] == {"error": f"{type(error).__name__}: {error}"}
    assert [name for name, answer in raw.items() if "error" in answer] == ["temps"]
    assert raw["fps"]["66"]["name"] == "WP überheizen Raum 23"  # after the failed one
    # No effect on the running entry: no reauth, no failed coordinator, nothing counted.
    assert hass.config_entries.flow.async_progress() == []
    assert config_entry.state is ConfigEntryState.LOADED
    for status in diagnostics["coordinators"].values():
        assert (status["last_update_success"], status["error_count"]) == (True, 0)
    assert config_entry.runtime_data.house.error_count == 0


async def test_all_raw_answers_fail(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    mock_client.get_raw.side_effect = ContromeError("no answer")
    diagnostics = await _diagnostics(hass, config_entry)
    error = {"error": "ContromeError: no answer"}
    assert diagnostics["raw"] == {name: error for name in RAW_FIXTURES}
    assert diagnostics["data"]["temps"]["floors"]


async def test_no_room_names_if_all_parsers_fail(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    error = ContromeResponseError("unexpected shape: Gästeklo")
    for method in ("get_house", "get_outputs", "get_room_details"):
        getattr(mock_client, method).side_effect = error
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["data"]["temps"] is None
    assert diagnostics["data"]["room_details"] is None
    assert len(diagnostics["raw"]["temps"]) == 4
    assert diagnostics["raw"]["fps"]["66"]["name"] == "WP überheizen Raum 23"
    assert _leaks(diagnostics, _fixture_room_names()) == []


@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param(lambda floors: {"data": floors}, id="object"),
        pytest.param(lambda floors: {"1": {"floors": floors}}, id="nested"),
        pytest.param(
            lambda floors: (
                {
                    key: [room for floor in floors for room in floor.get(key, [])]
                    for key in ("raeume", "rooms")
                }
                | {"hausname": floors[0].get("hausname")}
            ),
            id="single_floor",
        ),
        pytest.param(
            lambda floors: [
                {**f, "raeume": {str(room["id"]): room for room in f["raeume"]}}
                if "raeume" in f
                else f
                for f in floors
            ],
            id="rooms_by_id",
        ),
        pytest.param(
            lambda floors: [
                {**f, "raeume": room} for f in floors for room in f.get("raeume", f.get("rooms"))
            ],
            id="single_room",
        ),
    ],
)
async def test_no_names_from_raw_answers_of_another_shape(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    wrap: Callable[[Any], Any],
) -> None:
    for method in ("get_house", "get_outputs", "get_room_details"):
        getattr(mock_client, method).side_effect = ContromeResponseError("unexpected shape")
    answers = {name: load_fixture(RAW_FIXTURES[name]) for name in ("temps", "outs", "room_details")}
    answers["temps"][0]["hausname"] = "Müller"
    wrapped = {name: wrap(answer) for name, answer in answers.items()}
    _raw_answers(mock_client, **wrapped, info={"hw": "mueller_rl"})
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["raw"]["info"] == {"hw": f"{REDACTED}_rl"}
    # Only rooms are named after an ID, not the sensors in them.
    assert "**onewire_temperature_1**" in json.dumps(diagnostics["raw"]["temps"])
    assert _leaks(diagnostics, _fixture_room_names() | {"Müller"}) == []


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param(
            [{"raeume": {"99": {"id": 99, "name": "Sauna"}}}],
            [{"raeume": {"99": {"id": 99, "name": "Raum 99"}}}],
            id="rooms_by_id",
        ),
        pytest.param(
            [{"raeume": {"id": 99, "name": "Sauna"}}],
            [{"raeume": {"id": 99, "name": "Raum 99"}}],
            id="single_room",
        ),
        pytest.param(
            {"x": {"id": 99, "roomName": "Sauna"}},
            {"x": {"id": 99, "roomName": "Raum 99"}},
            id="room_name_anywhere",
        ),
    ],
)
async def test_unknown_room_in_raw_answer_of_another_shape(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    answer: Any,
    expected: Any,
) -> None:
    # No other source knows the room, so none can hide that this one is not searched.
    _raw_answers(mock_client, temps=answer, info={"hw": "sauna_rl"})
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["raw"]["temps"] == expected
    assert diagnostics["raw"]["info"] == {"hw": "Raum 99_rl"}


async def test_answer_that_is_no_json_is_not_quoted(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    # With the real client, to notice another wording of its error text.
    url = f"{BASE_URL}/get/json/v1/1/temps/"
    aioclient_mock.get(url, text='[{"hausname": "Müller: x",\n "raeume": [{"name": "Sauna"')
    client = ContromeClient(async_get_clientsession(hass), HOST, house_id=1, timezone=TZ)
    with pytest.raises(ContromeResponseError, match="Müller"):
        await client.get_raw("temps")
    mock_client.get_house.side_effect = client.get_house
    mock_client.get_raw.side_effect = client.get_raw
    diagnostics = await _diagnostics(hass, config_entry)
    text = f"Invalid JSON from {REDACTED}/get/json/v1/1/temps/ (answer omitted)"
    assert diagnostics["raw"]["temps"] == {"error": f"ContromeResponseError: {text}"}
    assert diagnostics["coordinators"]["temps"]["last_exception"] == f"UpdateFailed: {text}"


@pytest.mark.parametrize("source", ["temps", "outs", "room_details"])
async def test_room_names_from_each_raw_answer(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry, source: str
) -> None:
    # Only one source knows the names; the others and the parsed data are gone.
    await _diagnostics(hass, config_entry)
    config_entry.runtime_data.house.data = None
    config_entry.runtime_data.room_details.data = None
    others = {name: [] for name in ("temps", "outs", "room_details") if name != source}
    _raw_answers(mock_client, **others)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["raw"]["fps"]["66"]["name"] == "WP überheizen Raum 23"
    assert diagnostics["data"]["fps"]["66"]["name"] == "WP überheizen Raum 23"


async def test_house_name_from_raw_answer(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    temps = load_fixture("temps.json")
    temps[2]["hausname"] = "Müller"
    _raw_answers(mock_client, temps=temps, info={"hw": "Pi mueller_rl"})
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["raw"]["info"] == {"hw": f"Pi {REDACTED}_rl"}


@pytest.mark.parametrize("room_id", [None, "14", True, 14.0, ...])
async def test_raw_room_without_valid_id(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry, room_id: Any
) -> None:
    # "Bad" is known as room 14 from other sources, "Sauna" is not.
    outs = [{"raeume": [{"name": "Bad"}, {"name": "Sauna"}, {"name": " "}]}]
    if room_id is not ...:
        for room in outs[0]["raeume"]:
            room["id"] = room_id
    _raw_answers(mock_client, outs=outs, info={"hw": "bad_rl sauna_rl"})
    diagnostics = await _diagnostics(hass, config_entry)
    raw = diagnostics["raw"]
    assert raw["info"] == {"hw": f"Raum 14_rl {REDACTED}_rl"}
    names = [room["name"] for room in raw["outs"][0]["raeume"]]
    assert names == [REDACTED, REDACTED, " "]


@pytest.mark.parametrize(
    "answer",
    [None, True, 1.5, "text", {}, {"raeume": 1}, {"error": "api_disabled"}, []],
    ids=repr,
)
@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param(lambda x: x, id="answer"),
        pytest.param(lambda x: [x], id="floor"),
        pytest.param(lambda x: [{"raeume": x, "rooms": x}], id="rooms"),
        pytest.param(lambda x: [{"raeume": [x], "rooms": [x]}], id="room"),
    ],
)
async def test_unexpected_raw_structure_is_shown_as_it_is(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    answer: Any,
    wrap: Callable[[Any], Any],
) -> None:
    raw = wrap(answer)
    _raw_answers(mock_client, **dict.fromkeys(RAW_FIXTURES, raw))
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["raw"] == dict.fromkeys(RAW_FIXTURES, raw)


@pytest.mark.parametrize("name", [12, ["Sauna"], {"de": "Sauna"}])
async def test_raw_names_of_unexpected_type(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry, name: Any
) -> None:
    temps = [{"hausname": name, "raeume": [{"id": 14, "name": name}, {"name": name}]}]
    temps += [{"hausname": None, "raeume": [{"name": None}]}]
    _raw_answers(mock_client, temps=temps)
    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["raw"]["temps"] == [
        {"hausname": REDACTED, "raeume": [{"id": 14, "name": "Raum 14"}, {"name": REDACTED}]},
        {"hausname": None, "raeume": [{"name": None}]},
    ]


# --- error counters -------------------------------------------------------------------------


async def test_error_counters(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    def counters() -> tuple[int, int, str | None]:
        status = diagnostics["coordinators"]["fps"]
        return status["error_count"], status["consecutive_errors"], status["last_error_time"]

    async def refresh(time: str, error: Exception | None) -> dict[str, Any]:
        freezer.move_to(datetime.fromisoformat(time).replace(tzinfo=UTC))
        mock_client.get_fps.side_effect = error
        await config_entry.runtime_data.fps.async_refresh()
        return await async_get_config_entry_diagnostics(hass, config_entry)

    diagnostics = await _diagnostics(hass, config_entry)
    assert counters() == (0, 0, None)
    diagnostics = await refresh("2026-12-01T10:00:00", ContromeConnectionError("Timeout"))
    assert counters() == (1, 1, "2026-12-01T10:00:00+00:00")
    diagnostics = await refresh("2026-12-01T10:05:00", ContromeAuthError("HTTP 403", status=403))
    assert counters() == (2, 2, "2026-12-01T10:05:00+00:00")
    diagnostics = await refresh("2026-12-01T10:10:00", ValueError("unexpected"))
    assert counters() == (3, 3, "2026-12-01T10:10:00+00:00")
    diagnostics = await refresh("2026-12-01T10:15:00", None)
    assert counters() == (3, 0, "2026-12-01T10:10:00+00:00")
    diagnostics = await refresh("2026-12-01T10:20:00", ContromeConnectionError("Timeout"))
    assert counters() == (4, 1, "2026-12-01T10:20:00+00:00")
    # Each coordinator counts for itself.
    others = [status for name, status in diagnostics["coordinators"].items() if name != "fps"]
    assert [status["error_count"] for status in others] == [0, 0, 0, 0]


async def test_cancellation_is_passed_on_and_not_counted(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    await _diagnostics(hass, config_entry)
    fps = config_entry.runtime_data.fps
    started = asyncio.Event()

    async def hang(*_: Any) -> None:
        # Only the first request hangs: a swallowed cancellation fails the test, not blocks it.
        if not started.is_set():
            started.set()
            await asyncio.Event().wait()

    mock_client.get_fps.side_effect = hang
    mock_client.get_raw.side_effect = hang
    for work in (fps.async_refresh(), async_get_config_entry_diagnostics(hass, config_entry)):
        started.clear()
        task = asyncio.ensure_future(work)
        await started.wait()
        task.cancel()
        await asyncio.wait([task])
        assert task.cancelled()
    assert (fps.error_count, fps.consecutive_errors, fps.last_error_time) == (0, 0, None)


# --- failed setup ---------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "source"), [("get_house", "temps"), ("get_outputs", "outs")])
async def test_download_after_failed_setup_and_recovery(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    method: str,
    source: str,
) -> None:
    assert await async_setup_component(hass, "diagnostics", {})
    getattr(mock_client, method).side_effect = ContromeResponseError("unexpected shape")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    failed = config_entry.runtime_data

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    _assert_redacted(diagnostics)
    assert _leaks(diagnostics, _fixture_room_names()) == []
    assert len(diagnostics["raw"]["temps"]) == 4
    assert diagnostics["data"][source] is None
    status = diagnostics["coordinators"][source]
    assert status["last_exception"] == "UpdateFailed: unexpected shape"
    assert (status["error_count"], status["consecutive_errors"]) == (1, 1)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    # Home Assistant's own retry.
    getattr(mock_client, method).side_effect = None
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data is not failed
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["data"][source]
    assert diagnostics["coordinators"][source]["error_count"] == 0
