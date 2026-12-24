"""Binary sensor per room: is it heating?"""

from __future__ import annotations

from functools import partial

from aiocontrome import Output, Room
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ContromeConfigEntry, ContromeCoordinator
from .entity import (
    KEY_HEATING,
    ContromeRoomEntity,
    NewEntities,
    async_add_room_entities,
    room_unique_id,
    selected_rooms,
)

PARALLEL_UPDATES = 0  # read-only, updated by the coordinators


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ContromeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors of the selected rooms."""
    async_add_room_entities(entry, async_add_entities, _new_entities)


def _new_entities(entry: ContromeConfigEntry) -> NewEntities:
    data = entry.runtime_data
    with_outputs = {output.room_id for output in data.outputs.data}
    for room in selected_rooms(entry):
        if room.id in with_outputs:
            uid = room_unique_id(data.house.data.id, room.floor_id, room.id, KEY_HEATING)
            yield uid, partial(HeatingBinarySensor, data.outputs, room, uid)


class HeatingBinarySensor(ContromeRoomEntity[tuple[Output, ...]], BinarySensorEntity):
    """On while any output of the room is open; correct for every output type."""

    _attr_translation_key = "heating"
    _attr_device_class = BinarySensorDeviceClass.HEAT

    def __init__(
        self, coordinator: ContromeCoordinator[tuple[Output, ...]], room: Room, unique_id: str
    ) -> None:
        super().__init__(
            coordinator, room, unique_id, platform=Platform.BINARY_SENSOR, key=KEY_HEATING
        )
        self._room_id = room.id

    @property
    def _values(self) -> list[float]:
        return [o.raw_value for o in self.coordinator.data if o.room_id == self._room_id]

    @property
    def available(self) -> bool:
        """Unavailable if ``outs/`` fails or reports no output of the room."""
        return super().available and bool(self._values)

    @property
    def is_on(self) -> bool:
        """Whether any output is open."""
        return any(value > 0 for value in self._values)
