"""Sensors per room: valve positions and return-flow temperatures."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from statistics import fmean
from typing import Any

from aiocontrome import House, Output, OutputType, Room, Sensor
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ContromeConfigEntry, ContromeCoordinator
from .entity import (
    KEY_RETURN,
    KEY_VALVE,
    KEY_VALVE_OPENING,
    ContromeRoomEntity,
    NewEntities,
    async_add_room_entities,
    room_outputs,
    room_unique_id,
    selected_rooms,
)

PARALLEL_UPDATES = 0  # read-only, updated by the coordinators


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ContromeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of the selected rooms."""
    async_add_room_entities(entry, async_add_entities, _new_entities)


def _new_entities(entry: ContromeConfigEntry) -> NewEntities:
    data = entry.runtime_data
    house = data.house.data
    for room in selected_rooms(entry):
        outputs = room_outputs(data.outputs.data, room)
        for output in outputs:
            key = f"{KEY_VALVE}_{output.number}"
            uid = room_unique_id(house.id, output.floor_id, room.id, key)
            yield uid, partial(ValveSensor, data.outputs, room, uid, key, output)
        if outputs:
            uid = room_unique_id(house.id, room.floor_id, room.id, KEY_VALVE_OPENING)
            relay = outputs[0].type is OutputType.RELAY
            yield uid, partial(ValveOpeningSensor, data.outputs, room, uid, relay)
        for sensor in room.return_sensors:
            # By sensor ID: a renamed sensor keeps its entity, a replaced one gets a new entity.
            key = f"{KEY_RETURN}_{sensor.id.lower().replace(':', '_')}"
            uid = room_unique_id(house.id, room.floor_id, room.id, key)
            yield uid, partial(ReturnFlowSensor, data.house, room, uid, key, sensor)


class ValveSensor(ContromeRoomEntity[tuple[Output, ...]], SensorEntity):
    """Position of one output; unknown while the output type is unknown."""

    _attr_translation_key = "valve_output"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: ContromeCoordinator[tuple[Output, ...]],
        room: Room,
        unique_id: str,
        key: str,
        output: Output,
    ) -> None:
        super().__init__(coordinator, room, unique_id, platform=Platform.SENSOR, key=key)
        self._key = output.key
        self._attr_translation_placeholders = {"output": str(output.number)}

    @property
    def _output(self) -> Output | None:
        return next((o for o in self.coordinator.data if o.key == self._key), None)

    @property
    def available(self) -> bool:
        """Unavailable if ``outs/`` fails or no longer reports the output."""
        return super().available and self._output is not None

    @property
    def native_value(self) -> float | None:
        """Opening in percent."""
        return output.percent if (output := self._output) else None


class ValveOpeningSensor(ContromeRoomEntity[tuple[Output, ...]], SensorEntity):
    """Mean of all reported outputs of a room (relays: share of open outputs)."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: ContromeCoordinator[tuple[Output, ...]],
        room: Room,
        unique_id: str,
        relay: bool,
    ) -> None:
        super().__init__(
            coordinator, room, unique_id, platform=Platform.SENSOR, key=KEY_VALVE_OPENING
        )
        self._room = room
        # The type "relay" is always configured, never detected: it cannot change at runtime.
        self._attr_translation_key = "open_outputs" if relay else "valve_opening"

    @property
    def _percents(self) -> list[float | None]:
        return [o.percent for o in room_outputs(self.coordinator.data, self._room)]

    @property
    def available(self) -> bool:
        """Unavailable if ``outs/`` fails or reports no output of the room."""
        return super().available and bool(self._percents)

    @property
    def native_value(self) -> float | None:
        """Mean opening; unknown if the type of an output is unknown."""
        percents = self._percents
        known = [percent for percent in percents if percent is not None]
        return fmean(known) if known and len(known) == len(percents) else None


class ReturnFlowSensor(ContromeRoomEntity[House], SensorEntity):
    """Temperature of one return-flow sensor."""

    _attr_translation_key = "return_flow"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    # Changes with every transmission and would fill the database.
    _unrecorded_attributes = frozenset({"last_transmission"})

    def __init__(
        self,
        coordinator: ContromeCoordinator[House],
        room: Room,
        unique_id: str,
        key: str,
        sensor: Sensor,
    ) -> None:
        super().__init__(coordinator, room, unique_id, platform=Platform.SENSOR, key=key)
        self._room = room
        self._sensor_id = sensor.id
        self._attr_translation_placeholders = {"sensor": sensor.description or sensor.id}

    @property
    def _sensor(self) -> Sensor | None:
        return next(
            (
                sensor
                for room in self.coordinator.data.rooms
                if (room.floor_id, room.id) == (self._room.floor_id, self._room.id)
                for sensor in room.return_sensors
                if sensor.id == self._sensor_id
            ),
            None,
        )

    @property
    def available(self) -> bool:
        """Unavailable if ``temps/`` fails or no longer reports the sensor in this room."""
        return super().available and self._sensor is not None

    @property
    def native_value(self) -> float | None:
        """Temperature; unknown if Controme has no current value."""
        return sensor.value if (sensor := self._sensor) else None

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Sensor ID, connection and last transmission."""
        if (sensor := self._sensor) is None:
            return None
        return {
            "sensor_id": sensor.id,
            "connection": sensor.connection.value,
            "last_transmission": sensor.last_transmission,
        }
