"""Diagnostics download: entry, system info, coordinator status and data, all redacted.

Host, username and password are removed from the entry; sensor IDs, MACs and IP addresses are
replaced by ``aiocontrome.redact`` in one call over options, info and data, so the same sensor
gets the same placeholder everywhere. Error texts additionally lose host and credentials.

Room names are replaced by ``Raum <ID>`` and the house name by ``REDACTED`` in all text values
except FPS formulas, dict keys stay. All other names and texts stay readable apart from these
names in them: floor, scene, gateway and FPS names, sensor descriptions, FPS texts. Known limits,
these stay readable too: compounds ("Badheizung" for the room "Bad"), short forms ("gaeste_rl" for
"Gästezimmer"), plain numbers as names and names no room has any more (e.g. in the name of an FPS
block).
"""

from __future__ import annotations

import dataclasses
import html
import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import quote, quote_plus

from aiocontrome import REDACTED, House, SensorConnection, redact
from aiocontrome.client import basic_auth_header
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .coordinator import ContromeConfigEntry, ContromeCoordinator, ContromeRuntimeData

TO_REDACT = {CONF_HOST, CONF_USERNAME, CONF_PASSWORD}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ContromeConfigEntry
) -> dict[str, Any]:
    """Return the redacted diagnostics of a config entry."""
    data = entry.runtime_data
    coordinators: dict[str, ContromeCoordinator[Any]] = {
        "temps": data.house,
        "outs": data.outputs,
        "room_details": data.room_details,
        "upcomingoffsets": data.upcoming,
        "fps": data.fps,
    }
    scrub = _Scrubber(entry, data.client.base_url)
    house = data.house.data
    names = _Names(_known_rooms(data), () if house is None else (house.name,))
    # Names last: they could otherwise change sensor IDs before ``redact`` finds them.
    redacted = names.value(
        redact(
            {
                "options": dict(entry.options),
                "info": _plain(data.info),
                "data": {name: _plain(c.data) for name, c in coordinators.items()},
            }
        )
    )
    _set_name_fields(redacted["data"], house)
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
    }


class _Scrubber:
    """Removes host and credentials of the entry from error texts.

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
        for literal in self._literals:
            text = text.replace(literal, REDACTED)
        if self._username is not None:
            text = self._username.sub(REDACTED, text)
        cleaned: str = redact(text)
        return cleaned


class _Names:
    """Replaces room names in texts by ``Raum <ID>``, or ``Raum <ID>/<ID>`` if rooms share a name.

    House names become ``REDACTED``; a room of the same name wins. Takes ``(room ID, name)`` pairs
    and house names and works on any JSON-like data, so raw responses can use it as well.
    Names match as whole words, ignoring case; every character except letters and digits
    separates words, also ``_`` (``bad_rl``). Umlauts and ß match their transcriptions and
    vice versa, and the separators inside a name match any others (``bad_wc_rl`` for
    "Bad/WC"). Longer names win. Blank names are skipped, and so are plain numbers, which
    would hit timestamps. Never changed: placeholders of ``redact``, FPS variables with a room
    ID (``raum_23_soll``) and FPS formulas (a room "Max" would break ``max(...)``).
    """

    _TRANSCRIPTIONS: ClassVar[dict[str, str]] = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}
    _KINDS = "|".join(SensorConnection)
    _PROTECTED = (
        rf"{re.escape(REDACTED)}|\*\*(?:{_KINDS})_\d+\*\*"
        r"|(?<![^\W_])raum_\d+_(?:soll|ziel)(?![^\W_])"
    )
    _UNCHANGED_KEYS = frozenset({"formula"})

    def __init__(self, rooms: Iterable[tuple[int, str]], houses: Iterable[str] = ()) -> None:
        ids: dict[str, set[int]] = {}
        for room_id, name in rooms:
            ids.setdefault(self._normalize(name), set()).add(room_id)
        labels = {self._normalize(name): REDACTED for name in houses} | {
            key: f"Raum {'/'.join(map(str, sorted(room_ids)))}" for key, room_ids in ids.items()
        }
        keys = sorted((k for k in labels if k and not k.isdigit()), key=len, reverse=True)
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


def _set_name_fields(data: dict[str, Any], house: House | None) -> None:
    """Name each room after its own ID, also if its name is blank or shared with other rooms.

    The house name is always redacted; a blank one stays, to show that none is set.
    """
    if house is not None:
        data["temps"]["name"] = REDACTED if house.name.strip() else house.name
    floors = data["temps"]["floors"] if data["temps"] else []
    for room in [
        *(room for floor in floors for room in floor["rooms"]),
        *(data["room_details"] or ()),
    ]:
        room["name"] = f"Raum {room['id']}"


def _status(
    coordinator: ContromeCoordinator[Any], scrub: _Scrubber, names: _Names
) -> dict[str, Any]:
    error = coordinator.last_exception
    text = None if error is None else names.text(scrub(f"{type(error).__name__}: {error}"))
    return {
        "last_update_success": coordinator.last_update_success,
        "last_update_success_time": _plain(coordinator.last_update_success_time),
        "last_exception": text,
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
