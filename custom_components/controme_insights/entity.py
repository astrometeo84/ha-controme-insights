"""Base for room entities and their devices.

Room entities belong to the room device of the official Controme integration if it exists. A device
is owned by exactly one config entry (since Home Assistant 2026.8), so ``device_info`` with the
identifier of the official integration would create a second device of our own. The entities are
therefore attached with ``Entity.device_entry``, which leaves the foreign device untouched.
Without that device they get a room device of this config entry.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Iterator

from aiocontrome import Output, Room
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import CONF_ROOMS, DOMAIN, OFFICIAL_DOMAIN
from .coordinator import ContromeConfigEntry, ContromeCoordinator

_LOGGER = logging.getLogger(__name__)

KEY_VALVE = "valve"
KEY_VALVE_OPENING = "valve_opening"
KEY_HEATING = "heating"
KEY_RETURN = "return"

type NewEntities = Iterator[tuple[str, Callable[[], Entity]]]
"""Unique ID and factory of every entity that the current data allow."""


def room_unique_id(house_id: int, floor_id: int, room_id: int, key: str) -> str:
    """Unique ID of a room entity (flame4ever scheme)."""
    return f"{house_id}_{floor_id}_{room_id}_{key}"


_ROOM_UNIQUE_ID = re.compile(
    rf"\d+_\d+_(?P<room>\d+)_(?:{KEY_VALVE}_.+|{KEY_HEATING}|{KEY_RETURN}_.+)"
)


def _room_id(entity: er.RegistryEntry) -> int | None:
    """Room of a registered entity; ``None`` if it is no room entity."""
    match = _ROOM_UNIQUE_ID.fullmatch(entity.unique_id)
    return int(match["room"]) if match else None


def selected_rooms(entry: ContromeConfigEntry) -> Iterator[Room]:
    """Reported rooms that are selected in the options."""
    selected = entry.options.get(CONF_ROOMS, ())
    return (room for room in entry.runtime_data.house.data.rooms if room.id in selected)


def room_outputs(outputs: Iterable[Output], room: Room) -> list[Output]:
    """Outputs of a room on its floor (the floor is part of the unique IDs)."""
    return [o for o in outputs if (o.floor_id, o.room_id) == (room.floor_id, room.id)]


# --- Devices ----------------------------------------------------------------------------------


def _official_devices(hass: HomeAssistant, room_id: int) -> list[dr.DeviceEntry]:
    """Usable devices of the official integration for a room ID, one per Mini-Server at most.

    Identifiers are unique per config entry only, hence one lookup per entry. Devices that are
    disabled because their config entry is disabled do not count: Home Assistant would disable our
    entities with them. A device disabled by the user counts, there this is the expected effect.
    """
    registry = dr.async_get(hass)
    identifier = (OFFICIAL_DOMAIN, f"room_{room_id}")
    return [
        device
        for entry in hass.config_entries.async_entries(OFFICIAL_DOMAIN)
        if (device := registry.async_get_device_by_identifier(identifier, entry.entry_id))
        and device.disabled_by is not dr.DeviceEntryDisabler.CONFIG_ENTRY
    ]


def _official_device(hass: HomeAssistant, room_id: int) -> dr.DeviceEntry | None:
    """The official room device; ``None`` if there is none or it is ambiguous."""
    devices = _official_devices(hass, room_id)
    return devices[0] if len(devices) == 1 else None


def _own_identifier(entry: ContromeConfigEntry, room_id: int) -> tuple[str, str]:
    return (DOMAIN, f"{entry.entry_id}_room_{room_id}")


def _is_hidden_by_controme(hass: HomeAssistant, device: dr.DeviceEntry | None, name: str) -> bool:
    """Whether the generated entity ID could start with ``controme_``.

    Home Assistant builds it from the names of area and device. The NOVA plugin hides
    ``sensor.controme_*``.
    """
    names = [name]
    if device is not None:
        names = [device.name_by_user or device.name or ""]
        if device.area_id and (area := ar.async_get(hass).async_get_area(device.area_id)):
            names.append(area.name)
    return any(f"{slugify(part)}_".startswith("controme_") for part in names)


@callback
def async_sync_room_devices(hass: HomeAssistant, entry: ContromeConfigEntry) -> None:
    """Bring registered room entities and own room devices in line with options and registry.

    - Entities of rooms deselected in the options are removed. A room, output or sensor that is
      merely missing in an answer never removes anything.
    - Entities (also disabled ones) move to the official room device, or back to an own device.
    - Entities that were disabled only because of their device are enabled if the device they
      belong to now is enabled. Those disabled by the user or by an integration stay disabled.
    - Own room devices without entities are removed.

    Only entities and devices of this config entry are changed.
    """
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    names = {room.id: room.name for room in entry.runtime_data.house.data.rooms}
    selected = entry.options.get(CONF_ROOMS)

    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        if (room_id := _room_id(entity)) is None:
            continue
        if selected is not None and room_id not in selected:
            entities.async_remove(entity.entity_id)
            continue
        device = _official_device(hass, room_id)
        if device is None:
            device = devices.async_get_device_by_identifier(
                _own_identifier(entry, room_id), entry.entry_id
            )
        if device is None and room_id in names:
            device = devices.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={_own_identifier(entry, room_id)},
                name=names[room_id],
            )
        if device is None:
            continue
        if device.id != entity.device_id:
            entities.async_update_entity(entity.entity_id, device_id=device.id)
        if entity.disabled_by is er.RegistryEntryDisabler.DEVICE and not device.disabled:
            entities.async_update_entity(entity.entity_id, disabled_by=None)

    own_prefix = f"{entry.entry_id}_room_"
    for own in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if any(
            domain == DOMAIN and value.startswith(own_prefix) for domain, value in own.identifiers
        ) and not er.async_entries_for_device(entities, own.id, include_disabled_entities=True):
            devices.async_remove_device(own.id)


@callback
def async_setup_room_devices(hass: HomeAssistant, entry: ContromeConfigEntry) -> None:
    """Sync the room devices now and whenever a device of the official integration changes.

    Covers that it is installed, removed, disabled or enabled while this entry is loaded. Changes
    of our own devices and entities do not trigger a sync, so it cannot cause itself.
    """
    ambiguous: set[int] = set()

    @callback
    def _is_official(event_data: dr.EventDeviceRegistryUpdatedData) -> bool:
        if event_data["action"] == "remove":
            identifiers: Iterable[Iterable[str]] = event_data["device"]["identifiers"]
        else:
            device = dr.async_get(hass).async_get(
                event_data["device_id"], include_child_devices=False
            )
            identifiers = device.identifiers if device else ()
        return any(next(iter(identifier)) == OFFICIAL_DOMAIN for identifier in identifiers)

    @callback
    def _sync(_event: Event[dr.EventDeviceRegistryUpdatedData] | None = None) -> None:
        nonlocal ambiguous
        async_sync_room_devices(hass, entry)
        rooms = {r.id for r in selected_rooms(entry) if len(_official_devices(hass, r.id)) > 1}
        if rooms - ambiguous:
            _LOGGER.warning(
                "Several devices of the official Controme integration match the room IDs %s; "
                "using separate room devices",
                sorted(rooms),
            )
        ambiguous = rooms

    entry.async_on_unload(
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _sync, event_filter=_is_official)
    )
    _sync()


# --- Entities ---------------------------------------------------------------------------------


@callback
def async_add_room_entities(
    entry: ContromeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    new_entities: Callable[[ContromeConfigEntry], NewEntities],
) -> None:
    """Add the entities of the current data, later also those of new outputs and sensors.

    Every unique ID is added once: an entity that disappears and returns stays the same.
    """
    added: set[str] = set()

    @callback
    def _add_new() -> None:
        new = {uid: create for uid, create in new_entities(entry) if uid not in added}
        if new:
            added.update(new)
            async_add_entities(create() for create in new.values())

    _add_new()
    data = entry.runtime_data
    for coordinator in (data.house, data.outputs):
        entry.async_on_unload(coordinator.async_add_listener(_add_new))


class ContromeRoomEntity[T](CoordinatorEntity[ContromeCoordinator[T]]):
    """Entity of a room; available as long as its own coordinator succeeds."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ContromeCoordinator[T],
        room: Room,
        unique_id: str,
        *,
        platform: Platform,
        key: str,
    ) -> None:
        super().__init__(coordinator)
        hass, entry = coordinator.hass, coordinator.config_entry
        self._attr_unique_id = unique_id
        device = _official_device(hass, room.id)
        if device is not None:
            self.device_entry = device
        else:
            identifier = _own_identifier(entry, room.id)
            self._attr_device_info = DeviceInfo(identifiers={identifier}, name=room.name)
            device = dr.async_get(hass).async_get_device_by_identifier(identifier, entry.entry_id)
        if _is_hidden_by_controme(hass, device, room.name):
            # Only a suggestion for new entities; a registered entity ID stays.
            prefix = slugify(room.name)
            if f"{prefix}_".startswith("controme_"):
                prefix = f"room_{room.id}"
            self.entity_id = f"{platform}.{prefix}_{slugify(key)}"

    async def async_added_to_hass(self) -> None:
        """Leave the device to the registry from now on."""
        await super().async_added_to_hass()
        # Home Assistant adds the entity again when the user changes its entity ID. The device info
        # would then move it back to the own device, even if it has moved to the official one.
        self._attr_device_info = None
