"""Diagnostics download: entry, system info, coordinator status, data and raw answers, redacted.

The raw answers are requested only for the download, one after the other and read-only; they show
keys the parsers drop and answers they reject. ``vtr/`` and ``wetter_pro/`` are missing: their
shape with data is unknown, so nobody knows what would have to be redacted.

Host, username and password are removed from the entry and from all text values; sensor IDs, MACs
and IP addresses are replaced by ``aiocontrome.redact`` in one call over options, info, data and
raw answers, so the same sensor gets the same placeholder in all of them. The error texts of the
coordinators are redacted one by one, their placeholders are numbered separately.

Room names are replaced by ``Raum <ID>`` and the house name by ``REDACTED`` in all text values
except FPS formulas, dict keys stay. All other names and texts stay readable apart from these
names in them: floor, scene, gateway and FPS names, sensor descriptions, FPS texts. Known limits,
these stay readable too: compounds ("Badheizung" for the room "Bad"), short forms ("gaeste_rl" for
"Gästezimmer"), names of digits and separators only ("10/30"), names no room has any more (e.g. in
the name of an FPS block), encoded or cut names in error texts (``K\\u00fcche``, ``Schlafz…``), and
names no source knows (in raw answers of unknown shape, e.g. ``regelungs``, or in HTTP errors).
"""

from __future__ import annotations

import dataclasses
import html
import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import quote, quote_plus

from aiocontrome import REDACTED, ContromeClient, House, SensorConnection, redact
from aiocontrome.client import basic_auth_header
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .coordinator import ContromeConfigEntry, ContromeCoordinator, ContromeRuntimeData

TO_REDACT = {CONF_HOST, CONF_USERNAME, CONF_PASSWORD}
RAW_ENDPOINTS = ("info", "temps", "outs", "room_details", "upcomingoffsets", "fps")
_INVALID_JSON = re.compile(r"(Invalid JSON from \S+): .*", re.DOTALL)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ContromeConfigEntry
) -> dict[str, Any]:
    """Return the redacted diagnostics of a config entry."""
    data = entry.runtime_data
    # First, as it takes time: everything below then shows the same moment.
    raw = await _fetch_raw(data.client)
    coordinators: dict[str, ContromeCoordinator[Any]] = {
        "temps": data.house,
        "outs": data.outputs,
        "room_details": data.room_details,
        "upcomingoffsets": data.upcoming,
        "fps": data.fps,
    }
    scrub = _Scrubber(entry, data.client.base_url)
    house = data.house.data
    names = _Names(
        [*_known_rooms(data), *_raw_room_names(raw)],
        [*(() if house is None else (house.name,)), *_raw_other_names(raw)],
    )
    payload = {
        "options": dict(entry.options),
        "info": _plain(data.info),
        "data": {name: _plain(c.data) for name, c in coordinators.items()},
        "raw": raw,
    }
    # Credentials first and names last: each step could otherwise hide a part of what the next
    # one has to find (a room name inside the password or a sensor ID).
    redacted = names.value(redact(scrub.value(payload)))
    _set_name_fields(redacted["data"], house)
    _set_raw_name_fields(redacted["raw"])
    return {
        "entry": {
            "title": REDACTED,
            "version": entry.version,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": redacted["options"],
        },
        "info": redacted["info"],
        "coordinators": {
            name: _status(coordinator, scrub, names) for name, coordinator in coordinators.items()
        },
        "data": redacted["data"],
        "raw": redacted["raw"],
    }


async def _fetch_raw(client: ContromeClient) -> dict[str, Any]:
    """Raw answers of the read endpoints; a failed one becomes ``{"error": "<type>: <text>"}``.

    Any exception is caught (invalid UTF-8, for example, is no ``ContromeError``): the other
    answers must stay available. The type tells it from an error object sent by the server.
    """
    raw: dict[str, Any] = {}
    for endpoint in RAW_ENDPOINTS:
        try:
            raw[endpoint] = await client.get_raw(endpoint)
        except Exception as err:
            raw[endpoint] = {"error": _error_text(err)}
    return raw


class _Scrubber:
    """Removes host and credentials of the entry from texts.

    Base URL, host and the password in the forms ``aiocontrome`` redacts (raw, HTML-escaped,
    URL-encoded, Basic Auth token with and without ``Basic ``) are replaced anywhere, longest
    first; the username only as a whole word, so a short name does not destroy the text. Empty
    values are skipped.
    """

    def __init__(self, entry: ContromeConfigEntry, base_url: str) -> None:
        host = str(entry.data.get(CONF_HOST) or "")
        username = str(entry.data.get(CONF_USERNAME) or "")
        password = str(entry.data.get(CONF_PASSWORD) or "")
        values = {base_url, host}
        if password:
            values |= {password, html.escape(password), quote(password), quote_plus(password)}
            if ":" not in username:
                header = basic_auth_header(username, password)
                values |= {header, header.removeprefix("Basic ")}
        self._literals = sorted((v for v in values if v), key=len, reverse=True)
        self._username = re.compile(rf"(?<!\w){re.escape(username)}(?!\w)") if username else None

    def __call__(self, text: str) -> str:
        """Clean a single text, sensor IDs, MACs and IP addresses included."""
        cleaned: str = redact(self._text(text))
        return cleaned

    def value(self, data: Any) -> Any:
        """Return a copy of JSON-like data without host and credentials in its text values.

        Sensor IDs stay: ``redact`` must see all data at once to give them common placeholders.
        """
        if isinstance(data, Mapping):
            return {key: self.value(item) for key, item in data.items()}
        if isinstance(data, list | tuple):
            return [self.value(item) for item in data]
        return self._text(data) if isinstance(data, str) else data

    def _text(self, text: str) -> str:
        for literal in self._literals:
            text = text.replace(literal, REDACTED)
        if self._username is not None:
            text = self._username.sub(REDACTED, text)
        return text


class _Names:
    """Replaces room names in texts by ``Raum <ID>``, or ``Raum <ID>/<ID>`` if rooms share a name.

    Takes ``(room ID, name)`` pairs and other names (houses, rooms without a valid ID), which
    become ``REDACTED`` unless a room with an ID has the same name.
    Names match as whole words, ignoring case; every character except letters and digits separates
    words, also ``_`` (``bad_rl``). Umlauts and ß match their transcriptions and vice versa, and
    the separators inside a name match any others (``bad_wc_rl`` for "Bad/WC"). Longer names win.
    Blank names are skipped, and so are names of digits and separators only ("11", "10/30"), which
    would hit timestamps. Never changed: placeholders of ``redact``, FPS variables with a room ID
    (``raum_23_soll``) and FPS formulas (a room "Max" would break ``max(...)``).
    """

    _TRANSCRIPTIONS: ClassVar[dict[str, str]] = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}
    _KINDS = "|".join(SensorConnection)
    _PROTECTED = (
        rf"{re.escape(REDACTED)}|\*\*(?:{_KINDS})_\d+\*\*"
        r"|(?<![^\W_])raum_\d+_(?:soll|ziel)(?![^\W_])"
    )
    _UNCHANGED_KEYS = frozenset({"formula"})

    def __init__(self, rooms: Iterable[tuple[int, str]], others: Iterable[str] = ()) -> None:
        ids: dict[str, set[int]] = {}
        for room_id, name in rooms:
            ids.setdefault(self._normalize(name), set()).add(room_id)
        labels = {self._normalize(name): REDACTED for name in others} | {
            key: f"Raum {'/'.join(map(str, sorted(room_ids)))}" for key, room_ids in ids.items()
        }
        usable = (key for key in labels if key and not key.replace(" ", "").isdigit())
        keys = sorted(usable, key=len, reverse=True)
        self._labels = [labels[key] for key in keys]
        # One capture group per name: its number leads to the label.
        groups = "".join(rf"|(?<![^\W_])({self._name_pattern(key)})(?![^\W_])" for key in keys)
        self._pattern = re.compile(self._PROTECTED + groups, re.IGNORECASE)

    def text(self, text: str) -> str:
        """Replace the room names in one text, in a single pass."""
        return self._pattern.sub(
            lambda m: m.group() if m.lastindex is None else self._labels[m.lastindex - 1], text
        )

    def value(self, data: Any) -> Any:
        """Return a copy of JSON-like data with the names replaced in all text values."""
        if isinstance(data, Mapping):
            return {
                key: item if key in self._UNCHANGED_KEYS else self.value(item)
                for key, item in data.items()
            }
        if isinstance(data, list | tuple):
            return [self.value(item) for item in data]
        return self.text(data) if isinstance(data, str) else data

    @classmethod
    def _normalize(cls, name: str) -> str:
        """Lower case, umlauts transcribed, words separated by single spaces."""
        key = name.lower()
        for umlaut, transcription in cls._TRANSCRIPTIONS.items():
            key = key.replace(umlaut, transcription)
        return re.sub(r"[\W_]+", " ", key).strip()

    @classmethod
    def _name_pattern(cls, key: str) -> str:
        pattern = key.replace(" ", r"[\W_]+")
        for umlaut, transcription in cls._TRANSCRIPTIONS.items():
            pattern = pattern.replace(transcription, f"(?:{umlaut}|{transcription})")
        return pattern


def _known_rooms(data: ContromeRuntimeData) -> Iterator[tuple[int, str]]:
    """Room IDs and names of all sources that have data (the ``outs/`` model has no names)."""
    if data.house.data is not None:
        yield from ((room.id, room.name) for room in data.house.data.rooms)
    if data.room_details.data is not None:
        yield from ((room.id, room.name) for room in data.room_details.data)


def _raw_rooms(node: Any) -> Iterator[tuple[dict[str, Any], str]]:
    """Rooms with a name field anywhere in raw answers, and the key of that field.

    Searched at any depth, as an answer the parsers reject may have an unexpected shape:
    ``roomName`` always names a room, ``name`` only directly in ``raeume`` (a list, a dict by ID
    or a single room).
    """
    if isinstance(node, list):
        for item in node:
            yield from _raw_rooms(item)
    elif isinstance(node, dict):
        if "roomName" in node:
            yield node, "roomName"
        rooms = node.get("raeume")
        if isinstance(rooms, dict):
            rooms = [rooms] if "name" in rooms else list(rooms.values())
        if isinstance(rooms, list):
            yield from (
                (room, "name") for room in rooms if isinstance(room, dict) and "name" in room
            )
        for item in node.values():
            yield from _raw_rooms(item)


def _raw_houses(node: Any) -> Iterator[dict[str, Any]]:
    """Objects with a house name anywhere in raw answers."""
    if isinstance(node, dict) and "hausname" in node:
        yield node
    if isinstance(node, dict | list):
        for item in node.values() if isinstance(node, dict) else node:
            yield from _raw_houses(item)


def _raw_room_id(room: Mapping[str, Any]) -> int | None:
    room_id = room.get("id")
    return room_id if isinstance(room_id, int) and not isinstance(room_id, bool) else None


def _raw_room_names(raw: dict[str, Any]) -> Iterator[tuple[int, str]]:
    """Room IDs and names of the raw answers, also of those the parsers reject."""
    for room, key in _raw_rooms(raw):
        if (room_id := _raw_room_id(room)) is not None and isinstance(room[key], str):
            yield room_id, room[key]


def _raw_other_names(raw: dict[str, Any]) -> Iterator[str]:
    """House names and names of rooms without a valid ID."""
    for house in _raw_houses(raw):
        if isinstance(house["hausname"], str):
            yield house["hausname"]
    for room, key in _raw_rooms(raw):
        if _raw_room_id(room) is None and isinstance(room[key], str):
            yield room[key]


def _hidden_name(name: Any) -> Any:
    """``REDACTED``, but a blank or missing name stays, to show that none is set."""
    return name if name is None or (isinstance(name, str) and not name.strip()) else REDACTED


def _set_raw_name_fields(raw: dict[str, Any]) -> None:
    """Name fields of the raw answers: rooms after their own ID, without a valid one hidden."""
    for house in _raw_houses(raw):
        house["hausname"] = _hidden_name(house["hausname"])
    for room, key in _raw_rooms(raw):
        room_id = _raw_room_id(room)
        room[key] = _hidden_name(room[key]) if room_id is None else f"Raum {room_id}"


def _set_name_fields(data: dict[str, Any], house: House | None) -> None:
    """Name each room after its own ID, also if its name is blank or shared with other rooms.

    The house name is always redacted; a blank one stays, to show that none is set.
    """
    if house is not None:
        data["temps"]["name"] = _hidden_name(house.name)
    floors = data["temps"]["floors"] if data["temps"] else []
    for room in [
        *(room for floor in floors for room in floor["rooms"]),
        *(data["room_details"] or ()),
    ]:
        room["name"] = f"Raum {room['id']}"


def _error_text(error: BaseException) -> str:
    """Type and text of an error, without the start of an answer that is no valid JSON.

    ``aiocontrome`` quotes it, but it may contain names that nobody can collect from it.
    """
    return _INVALID_JSON.sub(r"\1 (answer omitted)", f"{type(error).__name__}: {error}")


def _status(
    coordinator: ContromeCoordinator[Any], scrub: _Scrubber, names: _Names
) -> dict[str, Any]:
    error = coordinator.last_exception
    text = None if error is None else names.text(scrub(_error_text(error)))
    return {
        "last_update_success": coordinator.last_update_success,
        "last_update_success_time": _plain(coordinator.last_update_success_time),
        "last_exception": text,
        "error_count": coordinator.error_count,
        "consecutive_errors": coordinator.consecutive_errors,
        "last_error_time": _plain(coordinator.last_error_time),
    }


def _plain(value: Any) -> Any:
    """Convert aiocontrome models into JSON-like data that ``redact`` can walk through."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value
