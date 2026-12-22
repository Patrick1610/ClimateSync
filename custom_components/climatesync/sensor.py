"""Sensor platform for ClimateSync."""

from __future__ import annotations

import hashlib  # noqa: S324 – used for non-cryptographic unique_id generation only
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import ClimateSyncCoordinator

_LOGGER = logging.getLogger(__name__)


def _entry_unique_id(entry_id: str, suffix: str) -> str:
    """Generate a stable unique_id based on entry_id and a role suffix."""
    return f"{entry_id}_{suffix}"


def _entity_slug(entity_id: str) -> str:
    """Convert an entity_id into a safe slug for unique_id / sensor name.

    Uses SHA-256 (truncated) purely as a deterministic, non-cryptographic
    way to generate a short stable identifier.
    """
    return hashlib.sha256(entity_id.encode()).hexdigest()[:8]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ClimateSync sensors."""
    coordinator: ClimateSyncCoordinator = hass.data[DOMAIN][entry.entry_id]

    device_info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="ClimateSync",
        manufacturer="Community",
        model="ClimateSync",
    )

    entities: list[SensorEntity] = []

    # Computed setpoint sensor (sorted first via "1." prefix)
    entities.append(DestinationSetpointSensor(coordinator, entry, device_info))

    # Max delta sensor (sorted second via "2." prefix)
    entities.append(MaxDeltaSensor(coordinator, entry, device_info))

    # Real temperatures of the room that drives the setpoint
    entities.append(LeadingSourceTemperatureSensor(coordinator, entry, device_info))
    entities.append(LeadingSourceTargetSensor(coordinator, entry, device_info))

    # Per-room delta sensors
    for source in coordinator.source_entities:
        entities.append(RoomDeltaSensor(coordinator, entry, source, device_info))

    # Destination current target sensor
    entities.append(DestinationCurrentTargetSensor(coordinator, entry, device_info))

    # Status sensor (diagnostic)
    entities.append(StatusSensor(coordinator, entry, device_info))

    async_add_entities(entities)


class _ClimateSyncBaseSensor(SensorEntity):
    """Base class for ClimateSync sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise base sensor."""
        self._coordinator = coordinator
        self._entry = entry
        self._attr_device_info = device_info
        self._unsub: Any = None

    async def async_added_to_hass(self) -> None:
        """Register with coordinator."""
        self._unsub = self._coordinator.async_add_listener(self._handle_update)

    async def async_will_remove_from_hass(self) -> None:
        """Unregister from coordinator."""
        if self._unsub:
            self._unsub()

    @callback
    def _handle_update(self) -> None:
        """Push update to HA."""
        self.async_write_ha_state()


class RoomDeltaSensor(_ClimateSyncBaseSensor):
    """Delta sensor for a single source climate entity."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.TEMPERATURE

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        source_entity_id: str,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise room delta sensor."""
        super().__init__(coordinator, entry, device_info)
        self._source_entity_id = source_entity_id
        slug = _entity_slug(source_entity_id)
        self._attr_unique_id = _entry_unique_id(entry.entry_id, f"delta_{slug}")
        # Build a friendly name from the entity_id
        friendly = source_entity_id.split(".")[-1].replace("_", " ").title()
        self._attr_name = f"Delta {friendly}"

    @property
    def native_value(self) -> float | None:
        """Return the room delta."""
        room = self._coordinator.room_deltas.get(self._source_entity_id)
        if room is None:
            return None
        return round(room["delta"], 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return diagnostic attributes."""
        room = self._coordinator.room_deltas.get(self._source_entity_id, {})
        return {
            "source_entity_id": self._source_entity_id,
            "current_temperature": room.get("current"),
            "target_temperature": room.get("target"),
            "raw_delta": room.get("raw_delta"),
            "source_status": room.get("source_status"),
        }


class MaxDeltaSensor(_ClimateSyncBaseSensor):
    """Sensor reporting the maximum delta across all rooms."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_name = "2. Delta Max"

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise max delta sensor."""
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = _entry_unique_id(entry.entry_id, "delta_max")

    @property
    def native_value(self) -> float | None:
        """Return max delta."""
        return round(self._coordinator.delta_max, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return room deltas map and leading room."""
        deltas = {
            entity_id: round(info["delta"], 2)
            for entity_id, info in self._coordinator.room_deltas.items()
        }
        return {
            "room_deltas": deltas,
            "leading_room": self._coordinator.leading_room,
            "secondary_delta_max": self._coordinator.secondary_delta_max,
            "secondary_demand_threshold": self._coordinator.secondary_demand_threshold,
            "selected_delta": self._coordinator.selected_delta,
            "selected_source": self._coordinator.selected_source,
            "demand_active": self._coordinator.demand_active,
            "demand_activation_threshold": self._coordinator.demand_activation_threshold,
            "demand_deactivation_threshold": self._coordinator.demand_deactivation_threshold,
            "primary_delta_max": round(self._coordinator.primary_delta_max, 2),
            "primary_leading_room": self._coordinator.primary_leading_room,
            "primary_demand_active": self._coordinator.primary_demand_active,
            "primary_source_entities": list(self._coordinator.primary_source_entities),
            "usable_source_count": self._coordinator.usable_source_count,
            "degraded_source_entities": list(
                self._coordinator.degraded_source_entities
            ),
            "inactive_source_entities": list(
                self._coordinator.inactive_source_entities
            ),
        }


class _LeadingSourceSensor(_ClimateSyncBaseSensor):
    """Base for sensors reporting a temperature of the leading climate source."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _value_attribute: str = ""

    @property
    def native_value(self) -> float | None:
        """Return the temperature of the leading source, rounded to 2 decimals."""
        value = getattr(self._coordinator, self._value_attribute)
        if value is None:
            return None
        return round(value, 2)

    @property
    def available(self) -> bool:
        """Unavailable while no climate source has usable temperatures."""
        return self._coordinator.leading_source is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the source this value comes from."""
        source = self._coordinator.leading_source
        row = self._coordinator.room_deltas.get(source, {}) if source else {}
        delta = row.get("delta")
        return {
            "source_entity_id": source,
            "delta": round(delta, 2) if delta is not None else None,
            "demand_active": self._coordinator.demand_active,
        }


class LeadingSourceTemperatureSensor(_LeadingSourceSensor):
    """Current temperature of the leading climate source.

    The leading source is the room that drives the setpoint. Without demand it
    is the room closest to needing heat. Together with the leading source
    target, this is the real temperature pair of the room with the highest
    heating need.
    """

    _attr_name = "3. Leading Source Temperature"
    _value_attribute = "leading_source_current"

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise leading source temperature sensor."""
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = _entry_unique_id(
            entry.entry_id, "leading_source_temperature"
        )


class LeadingSourceTargetSensor(_LeadingSourceSensor):
    """Target temperature of the leading climate source."""

    _attr_name = "4. Leading Source Target"
    _value_attribute = "leading_source_target"

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise leading source target sensor."""
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = _entry_unique_id(entry.entry_id, "leading_source_target")


class DestinationSetpointSensor(_ClimateSyncBaseSensor):
    """Sensor reporting the computed destination setpoint."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_name = "1. Destination Setpoint"

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise setpoint sensor."""
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = _entry_unique_id(entry.entry_id, "destination_setpoint")

    @property
    def native_value(self) -> float | None:
        """Return computed setpoint."""
        return self._coordinator.computed_setpoint

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return detailed setpoint context."""
        rounded_setpoint = self._coordinator.rounded_setpoint
        if rounded_setpoint is None:
            rounded_setpoint = self._coordinator.computed_setpoint
        return {
            "destination_entity_id": self._coordinator.destination_entity,
            "destination_target": self._coordinator.destination_target,
            "destination_current_temperature": self._coordinator.destination_current_temperature,
            "destination_current_target": self._coordinator.destination_current_target,
            "delta_max": round(self._coordinator.delta_max, 2),
            "selected_delta": self._coordinator.selected_delta,
            "selected_source": self._coordinator.selected_source,
            "demand_active": self._coordinator.demand_active,
            "demand_activation_threshold": self._coordinator.demand_activation_threshold,
            "demand_deactivation_threshold": self._coordinator.demand_deactivation_threshold,
            "rounding_mode": self._coordinator.rounding_mode,
            "rounding_direction": self._coordinator.rounding_direction,
            "raw_setpoint": self._coordinator.raw_setpoint,
            "rounded_setpoint": rounded_setpoint,
            "final_setpoint": self._coordinator.computed_setpoint,
            "idle_temperature": self._coordinator.idle_temperature,
            "idle_mode": self._coordinator.idle_mode,
            "idle_value": self._coordinator.idle_value,
            "idle_setpoint": self._coordinator.idle_setpoint,
            "idle_setpoint_stage": "before_rounding_and_limits",
            "idle_fallback_active": self._coordinator.idle_fallback_active,
        }


class DestinationCurrentTargetSensor(_ClimateSyncBaseSensor):
    """Sensor reporting the current target temperature of the destination."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_name = "Destination Current Target"

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise destination current target sensor."""
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = _entry_unique_id(
            entry.entry_id, "destination_current_target"
        )

    @property
    def native_value(self) -> float | None:
        """Return the current target temperature of the destination."""
        return self._coordinator.destination_current_target

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return destination context."""
        return {
            "destination_entity_id": self._coordinator.destination_entity,
            "destination_target": self._coordinator.destination_target,
            "destination_current_temperature": self._coordinator.destination_current_temperature,
        }


class StatusSensor(_ClimateSyncBaseSensor):
    """Diagnostic status sensor for ClimateSync."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Status"

    def __init__(
        self,
        coordinator: ClimateSyncCoordinator,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialise status sensor."""
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = _entry_unique_id(entry.entry_id, "status")

    @property
    def native_value(self) -> str:
        """Return current status string."""
        return self._coordinator.status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return rich diagnostics."""
        coord = self._coordinator
        last_update = (
            coord.last_update_time.isoformat() if coord.last_update_time else None
        )
        last_call = (
            coord.last_service_call_time.isoformat()
            if coord.last_service_call_time
            else None
        )
        return {
            "destination_entity_id": coord.destination_entity,
            "destination_target": coord.destination_target,
            "last_update_time": last_update,
            "last_service_call_time": last_call,
            "last_desired_setpoint": coord.last_desired_setpoint,
            "last_applied_setpoint": coord.last_applied_setpoint,
            "current_destination_target": coord.destination_current_target,
            "demand_active": coord.demand_active,
            "demand_activation_threshold": coord.demand_activation_threshold,
            "demand_deactivation_threshold": coord.demand_deactivation_threshold,
            "primary_delta_max": round(coord.primary_delta_max, 2),
            "primary_leading_room": coord.primary_leading_room,
            "primary_demand_active": coord.primary_demand_active,
            "primary_source_entities": list(coord.primary_source_entities),
            "primary_usable_source_count": coord.primary_usable_source_count,
            "primary_degraded_source_entities": list(
                coord.primary_degraded_source_entities
            ),
            "rounding_mode": coord.rounding_mode,
            "rounding_direction": coord.rounding_direction,
            "raw_setpoint": coord.raw_setpoint,
            "rounded_setpoint": coord.rounded_setpoint
            if coord.rounded_setpoint is not None
            else coord.computed_setpoint,
            "final_setpoint": coord.computed_setpoint,
            "mismatch_seconds": round(coord.mismatch_seconds, 1),
            "mismatch_since": (
                coord.mismatch_since.isoformat() if coord.mismatch_since else None
            ),
            "resync_count": coord.resync_count,
            "apply_attempts": coord.apply_attempts,
            "apply_failures": coord.apply_failures,
            "evaluation_count": coord.evaluation_count,
            "skipped_anti_flap": coord.skipped_anti_flap,
            "skipped_rate_limit": coord.skipped_rate_limit,
            "last_error": coord.last_error,
            "source_count": len(coord.source_entities),
            "usable_source_count": coord.usable_source_count,
            "degraded_source_entities": list(coord.degraded_source_entities),
            "inactive_source_entities": list(coord.inactive_source_entities),
        }
