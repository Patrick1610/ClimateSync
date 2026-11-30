"""Tests for ClimateSync sensor entities."""

from __future__ import annotations

import enum
import sys
from datetime import datetime
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

# ---------------------------------------------------------------------------
# Mock the homeassistant package tree before importing sensor module.
# We need real (non-MagicMock) base classes so that sensor subclasses can
# be instantiated without MagicMock __init__ side-effects.
# ---------------------------------------------------------------------------
_mock_ha = MagicMock()

# homeassistant.core.callback must act as a transparent decorator
_mock_ha.core.callback = lambda fn: fn


# --- Real stub for EntityCategory ---
class _EntityCategory(enum.Enum):
    DIAGNOSTIC = "diagnostic"
    CONFIG = "config"


# --- Real stub for SensorEntity ---
class _SensorEntity:
    """Minimal stand-in for homeassistant.components.sensor.SensorEntity."""

    _attr_has_entity_name: bool = False
    _attr_entity_category = None
    _attr_device_class = None
    _attr_state_class = None
    _attr_native_unit_of_measurement = None
    _attr_name: str | None = None
    _attr_unique_id: str | None = None
    _attr_device_info = None


class _BinarySensorEntity:
    """Minimal stand-in for a Home Assistant BinarySensorEntity."""

    _attr_has_entity_name: bool = False
    _attr_device_class = None
    _attr_name: str | None = None
    _attr_unique_id: str | None = None
    _attr_device_info = None


class _BinarySensorDeviceClass(enum.Enum):
    HEAT = "heat"


# Build a real module for homeassistant.components.sensor
_sensor_mod = ModuleType("homeassistant.components.sensor")
_sensor_mod.SensorEntity = _SensorEntity
_sensor_mod.SensorDeviceClass = MagicMock()
_sensor_mod.SensorStateClass = MagicMock()

# Build a real module for homeassistant.components.binary_sensor
_binary_sensor_mod = ModuleType("homeassistant.components.binary_sensor")
_binary_sensor_mod.BinarySensorEntity = _BinarySensorEntity
_binary_sensor_mod.BinarySensorDeviceClass = _BinarySensorDeviceClass

# Build a real module for homeassistant.helpers.entity
_entity_mod = ModuleType("homeassistant.helpers.entity")
_entity_mod.DeviceInfo = MagicMock()
_entity_mod.EntityCategory = _EntityCategory

# dt_util.utcnow – default return value
_mock_dt_util = MagicMock()
_NOW = datetime(2024, 1, 1, 12, 0, 0)
_mock_dt_util.utcnow = MagicMock(return_value=_NOW)
_mock_ha.util.dt = _mock_dt_util

_modules = {
    "homeassistant": _mock_ha,
    "homeassistant.components": _mock_ha.components,
    "homeassistant.components.sensor": _sensor_mod,
    "homeassistant.components.binary_sensor": _binary_sensor_mod,
    "homeassistant.config_entries": _mock_ha.config_entries,
    "homeassistant.const": _mock_ha.const,
    "homeassistant.core": _mock_ha.core,
    "homeassistant.helpers": _mock_ha.helpers,
    "homeassistant.helpers.entity": _entity_mod,
    "homeassistant.helpers.entity_platform": _mock_ha.helpers.entity_platform,
    "homeassistant.helpers.event": _mock_ha.helpers.event,
    "homeassistant.util": _mock_ha.util,
    "homeassistant.util.dt": _mock_dt_util,
}

for mod_name, mod_obj in _modules.items():
    sys.modules.setdefault(mod_name, mod_obj)

from custom_components.climatesync.binary_sensor import (  # noqa: E402
    HeatingDemandActiveBinarySensor,
    PrimaryHeatingDemandActiveBinarySensor,
)
from custom_components.climatesync.const import (  # noqa: E402
    CONF_DESTINATION_ENTITY,
    CONF_DESTINATION_TARGET,
    CONF_IDLE_TEMPERATURE,
    CONF_SOURCE_ENTITIES,
    DEFAULT_DEMAND_ACTIVATION_THRESHOLD,
    DEFAULT_DEMAND_DEACTIVATION_THRESHOLD,
    DEFAULT_DESTINATION_TARGET,
    DEFAULT_IDLE_TEMPERATURE,
    DEFAULT_MIN_CHANGE_THRESHOLD,
    DEFAULT_MIN_SEND_INTERVAL,
    DEFAULT_RESYNC_INTERVAL,
    DEFAULT_ROUNDING_DIRECTION,
    DEFAULT_ROUNDING_MODE,
)
from custom_components.climatesync.coordinator import (  # noqa: E402
    ClimateSyncCoordinator,
)
from custom_components.climatesync.sensor import (  # noqa: E402
    DestinationCurrentTargetSensor,
    DestinationSetpointSensor,
    LeadingSourceTargetSensor,
    LeadingSourceTemperatureSensor,
    MaxDeltaSensor,
    RoomDeltaSensor,
    StatusSensor,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_coordinator(
    *,
    source_entities: list[str] | None = None,
    destination_entity: str = "climate.dest",
) -> tuple[ClimateSyncCoordinator, MagicMock]:
    """Build a coordinator with a fully-mocked hass/entry."""
    if source_entities is None:
        source_entities = ["climate.room1"]

    hass = MagicMock()
    hass.services.async_call = AsyncMock()

    entry = MagicMock()
    entry.data = {
        CONF_SOURCE_ENTITIES: source_entities,
        CONF_DESTINATION_ENTITY: destination_entity,
        CONF_DESTINATION_TARGET: DEFAULT_DESTINATION_TARGET,
        CONF_IDLE_TEMPERATURE: DEFAULT_IDLE_TEMPERATURE,
    }
    entry.options = {
        "rounding_mode": DEFAULT_ROUNDING_MODE,
        "min_change_threshold": DEFAULT_MIN_CHANGE_THRESHOLD,
        "min_send_interval_seconds": DEFAULT_MIN_SEND_INTERVAL,
        "resync_interval_seconds": DEFAULT_RESYNC_INTERVAL,
    }
    entry.entry_id = "test_entry_123"

    coord = ClimateSyncCoordinator(hass, entry)
    coord._source_entities = list(source_entities)
    coord._primary_source_entities = list(source_entities)
    coord._destination_entity = destination_entity
    coord._destination_target = DEFAULT_DESTINATION_TARGET
    coord._idle_temperature = float(DEFAULT_IDLE_TEMPERATURE)
    coord._rounding_mode = DEFAULT_ROUNDING_MODE
    coord._rounding_direction = DEFAULT_ROUNDING_DIRECTION

    return coord, hass


def _make_device_info() -> MagicMock:
    """Return a mock DeviceInfo."""
    return MagicMock()


# ---------------------------------------------------------------------------
# Tests: Entity categorization
# ---------------------------------------------------------------------------


class TestEntityCategorization:
    """Verify sensors vs diagnostic categorization."""

    def test_room_delta_is_not_diagnostic(self):
        """RoomDeltaSensor should NOT have entity_category set (regular sensor)."""
        coord, _ = _build_coordinator()
        sensor = RoomDeltaSensor(
            coord, coord.entry, "climate.room1", _make_device_info()
        )
        assert (
            not hasattr(sensor, "_attr_entity_category")
            or sensor._attr_entity_category is None
        )

    def test_max_delta_is_not_diagnostic(self):
        """MaxDeltaSensor should NOT have entity_category set (regular sensor)."""
        coord, _ = _build_coordinator()
        sensor = MaxDeltaSensor(coord, coord.entry, _make_device_info())
        assert (
            not hasattr(sensor, "_attr_entity_category")
            or sensor._attr_entity_category is None
        )

    def test_setpoint_is_not_diagnostic(self):
        """DestinationSetpointSensor should NOT have entity_category set (regular sensor)."""
        coord, _ = _build_coordinator()
        sensor = DestinationSetpointSensor(coord, coord.entry, _make_device_info())
        assert (
            not hasattr(sensor, "_attr_entity_category")
            or sensor._attr_entity_category is None
        )

    def test_destination_current_target_is_not_diagnostic(self):
        """DestinationCurrentTargetSensor should NOT have entity_category set."""
        coord, _ = _build_coordinator()
        sensor = DestinationCurrentTargetSensor(coord, coord.entry, _make_device_info())
        assert (
            not hasattr(sensor, "_attr_entity_category")
            or sensor._attr_entity_category is None
        )

    def test_status_is_diagnostic(self):
        """StatusSensor should have entity_category set to DIAGNOSTIC."""
        coord, _ = _build_coordinator()
        sensor = StatusSensor(coord, coord.entry, _make_device_info())
        assert sensor._attr_entity_category is not None


class TestDemandBinarySensors:
    """Verify the all-source and primary demand entities."""

    def test_all_source_demand_state_and_context(self):
        coord, _ = _build_coordinator(
            source_entities=["climate.primary", "climate.secondary"]
        )
        coord._primary_source_entities = ["climate.primary"]
        coord.demand_active = True
        coord.delta_max = 0.7
        coord.leading_room = "climate.secondary"
        coord.usable_source_count = 2

        entity = HeatingDemandActiveBinarySensor(
            coord, coord.entry, _make_device_info()
        )

        assert entity.is_on is True
        assert entity.available is True
        assert entity._attr_name == "Heating Demand Active"
        assert entity._attr_unique_id == "test_entry_123_heating_demand_active"
        assert entity.extra_state_attributes["scope"] == "all_sources"
        assert entity.extra_state_attributes["leading_source"] == "climate.secondary"

    def test_primary_demand_has_independent_state_and_scope(self):
        coord, _ = _build_coordinator(
            source_entities=["climate.primary", "climate.secondary"]
        )
        coord._primary_source_entities = ["climate.primary"]
        coord.demand_active = True
        coord.primary_demand_active = False
        coord.primary_delta_max = 0.2
        coord.primary_leading_room = "climate.primary"
        coord.primary_usable_source_count = 1

        entity = PrimaryHeatingDemandActiveBinarySensor(
            coord, coord.entry, _make_device_info()
        )

        assert entity.is_on is False
        assert entity.available is True
        assert entity._attr_name == "Primary Heating Demand Active"
        assert entity._attr_unique_id == "test_entry_123_primary_heating_demand_active"
        assert entity.extra_state_attributes["scope"] == "primary_sources"
        assert entity.extra_state_attributes["source_entities"] == ["climate.primary"]

    def test_primary_demand_unavailable_without_usable_primary_source(self):
        coord, _ = _build_coordinator()
        coord.primary_usable_source_count = 0
        entity = PrimaryHeatingDemandActiveBinarySensor(
            coord, coord.entry, _make_device_info()
        )

        assert entity.available is False


# ---------------------------------------------------------------------------
# Tests: Sensor naming / sort order
# ---------------------------------------------------------------------------


class TestSensorNaming:
    """Verify sensor names support correct sort ordering."""

    def test_setpoint_name_has_1_prefix(self):
        """DestinationSetpointSensor name should start with '1.'."""
        coord, _ = _build_coordinator()
        sensor = DestinationSetpointSensor(coord, coord.entry, _make_device_info())
        assert sensor._attr_name == "1. Destination Setpoint"

    def test_max_delta_name_has_2_prefix(self):
        """MaxDeltaSensor name should start with '2.'."""
        coord, _ = _build_coordinator()
        sensor = MaxDeltaSensor(coord, coord.entry, _make_device_info())
        assert sensor._attr_name == "2. Delta Max"

    def test_room_delta_name_starts_with_delta(self):
        """RoomDeltaSensor name should start with 'Delta'."""
        coord, _ = _build_coordinator()
        sensor = RoomDeltaSensor(
            coord, coord.entry, "climate.living_room", _make_device_info()
        )
        assert sensor._attr_name.startswith("Delta ")

    def test_sort_order_is_correct(self):
        """Names should sort in the order: setpoint, delta max, then room deltas."""
        coord, _ = _build_coordinator(
            source_entities=["climate.room1", "climate.room2"]
        )
        di = _make_device_info()

        setpoint = DestinationSetpointSensor(coord, coord.entry, di)
        max_delta = MaxDeltaSensor(coord, coord.entry, di)
        room1 = RoomDeltaSensor(coord, coord.entry, "climate.room1", di)
        room2 = RoomDeltaSensor(coord, coord.entry, "climate.room2", di)

        names = [
            setpoint._attr_name,
            max_delta._attr_name,
            room1._attr_name,
            room2._attr_name,
        ]
        assert names == sorted(names)


# ---------------------------------------------------------------------------
# Tests: setpoint diagnostics
# ---------------------------------------------------------------------------


class TestSetpointDiagnostics:
    """Verify rounding diagnostics are exposed as sensor attributes."""

    def test_destination_setpoint_attributes_include_rounding_context(self):
        coord, _ = _build_coordinator(destination_entity="climate.emma")
        coord.destination_current_temperature = 19.1
        coord.destination_current_target = 19.0
        coord.delta_max = 0.1
        coord.raw_setpoint = 19.2
        coord.rounded_setpoint = 19.5
        coord.computed_setpoint = 19.5

        sensor = DestinationSetpointSensor(coord, coord.entry, _make_device_info())
        attrs = sensor.extra_state_attributes

        assert attrs["destination_entity_id"] == "climate.emma"
        assert attrs["rounding_mode"] == DEFAULT_ROUNDING_MODE
        assert attrs["rounding_direction"] == DEFAULT_ROUNDING_DIRECTION
        assert attrs["raw_setpoint"] == 19.2
        assert attrs["rounded_setpoint"] == 19.5
        assert attrs["final_setpoint"] == 19.5
        assert attrs["destination_target"] == DEFAULT_DESTINATION_TARGET
        assert attrs["demand_active"] is False
        assert (
            attrs["demand_activation_threshold"] == DEFAULT_DEMAND_ACTIVATION_THRESHOLD
        )
        assert (
            attrs["demand_deactivation_threshold"]
            == DEFAULT_DEMAND_DEACTIVATION_THRESHOLD
        )

    def test_max_delta_attributes_include_demand_context(self):
        coord, _ = _build_coordinator()
        coord.delta_max = 0.3
        coord.demand_active = True
        coord.usable_source_count = 1
        coord.degraded_source_entities = ["climate.room2"]
        coord.inactive_source_entities = ["climate.room1"]

        sensor = MaxDeltaSensor(coord, coord.entry, _make_device_info())
        attrs = sensor.extra_state_attributes

        assert attrs["demand_active"] is True
        assert (
            attrs["demand_activation_threshold"] == DEFAULT_DEMAND_ACTIVATION_THRESHOLD
        )
        assert (
            attrs["demand_deactivation_threshold"]
            == DEFAULT_DEMAND_DEACTIVATION_THRESHOLD
        )
        assert attrs["usable_source_count"] == 1
        assert attrs["degraded_source_entities"] == ["climate.room2"]
        assert attrs["inactive_source_entities"] == ["climate.room1"]

    def test_status_attributes_include_rounding_context(self):
        coord, _ = _build_coordinator()
        coord.raw_setpoint = 19.2
        coord.rounded_setpoint = 19.5
        coord.computed_setpoint = 19.5
        coord.usable_source_count = 1
        coord.degraded_source_entities = ["climate.room2"]
        coord.inactive_source_entities = ["climate.room1"]

        sensor = StatusSensor(coord, coord.entry, _make_device_info())
        attrs = sensor.extra_state_attributes

        assert attrs["destination_entity_id"] == "climate.dest"
        assert attrs["rounding_mode"] == DEFAULT_ROUNDING_MODE
        assert attrs["rounding_direction"] == DEFAULT_ROUNDING_DIRECTION
        assert attrs["raw_setpoint"] == 19.2
        assert attrs["rounded_setpoint"] == 19.5
        assert attrs["final_setpoint"] == 19.5
        assert attrs["destination_target"] == DEFAULT_DESTINATION_TARGET
        assert attrs["demand_active"] is False
        assert (
            attrs["demand_activation_threshold"] == DEFAULT_DEMAND_ACTIVATION_THRESHOLD
        )
        assert (
            attrs["demand_deactivation_threshold"]
            == DEFAULT_DEMAND_DEACTIVATION_THRESHOLD
        )
        assert attrs["source_count"] == 1
        assert attrs["usable_source_count"] == 1
        assert attrs["degraded_source_entities"] == ["climate.room2"]
        assert attrs["inactive_source_entities"] == ["climate.room1"]

    def test_room_delta_attributes_include_source_status(self):
        """Room diagnostics expose active, inactive, or degraded classification."""
        coord, _ = _build_coordinator()
        coord.room_deltas["climate.room1"] = {
            "delta": 0.0,
            "current": 20.0,
            "target": None,
            "raw_delta": 0.0,
            "source_status": "inactive_off",
        }
        sensor = RoomDeltaSensor(
            coord, coord.entry, "climate.room1", _make_device_info()
        )

        assert sensor.extra_state_attributes["source_status"] == "inactive_off"

    def test_rounding_attributes_fallback_to_final_setpoint(self):
        coord, _ = _build_coordinator()
        coord.raw_setpoint = 19.2
        coord.rounded_setpoint = None
        coord.computed_setpoint = 19.5

        setpoint_sensor = DestinationSetpointSensor(
            coord, coord.entry, _make_device_info()
        )
        status_sensor = StatusSensor(coord, coord.entry, _make_device_info())

        assert setpoint_sensor.extra_state_attributes["rounded_setpoint"] == 19.5
        assert status_sensor.extra_state_attributes["rounded_setpoint"] == 19.5


# ---------------------------------------------------------------------------
# Tests: DestinationCurrentTargetSensor
# ---------------------------------------------------------------------------


class TestDestinationCurrentTargetSensor:
    """Tests for the new DestinationCurrentTargetSensor."""

    def test_unique_id(self):
        """Verify unique_id format."""
        coord, _ = _build_coordinator()
        sensor = DestinationCurrentTargetSensor(coord, coord.entry, _make_device_info())
        assert sensor._attr_unique_id == "test_entry_123_destination_current_target"

    def test_name(self):
        """Verify name."""
        coord, _ = _build_coordinator()
        sensor = DestinationCurrentTargetSensor(coord, coord.entry, _make_device_info())
        assert sensor._attr_name == "Destination Current Target"

    def test_native_value_returns_destination_target(self):
        """native_value should return the coordinator's destination_current_target."""
        coord, _ = _build_coordinator()
        coord.destination_current_target = 21.5
        sensor = DestinationCurrentTargetSensor(coord, coord.entry, _make_device_info())
        assert sensor.native_value == 21.5

    def test_native_value_returns_none_when_unavailable(self):
        """native_value should return None when destination_current_target is None."""
        coord, _ = _build_coordinator()
        coord.destination_current_target = None
        sensor = DestinationCurrentTargetSensor(coord, coord.entry, _make_device_info())
        assert sensor.native_value is None

    def test_extra_state_attributes(self):
        """Verify extra_state_attributes returns destination context."""
        coord, _ = _build_coordinator(destination_entity="climate.emma")
        coord.destination_current_temperature = 19.5
        sensor = DestinationCurrentTargetSensor(coord, coord.entry, _make_device_info())
        attrs = sensor.extra_state_attributes
        assert attrs["destination_entity_id"] == "climate.emma"
        assert attrs["destination_current_temperature"] == 19.5


# ---------------------------------------------------------------------------
# Tests: Leading source sensors
# ---------------------------------------------------------------------------


def _coordinator_with_leading_source(
    *,
    source: str | None = "climate.room1",
    current: float | None = 15.3,
    target: float | None = 19.0,
    delta: float = 3.7,
) -> ClimateSyncCoordinator:
    coord, _ = _build_coordinator()
    coord.leading_source = source
    coord.leading_source_current = current
    coord.leading_source_target = target
    coord.demand_active = True
    if source is not None:
        coord.room_deltas = {source: {"delta": delta}}
    return coord


class TestLeadingSourceSensors:
    """The real temperatures of the room that drives the setpoint."""

    def test_names_ids_and_units(self):
        coord = _coordinator_with_leading_source()
        temperature = LeadingSourceTemperatureSensor(
            coord, coord.entry, _make_device_info()
        )
        target = LeadingSourceTargetSensor(coord, coord.entry, _make_device_info())
        assert temperature._attr_name == "3. Leading Source Temperature"
        assert target._attr_name == "4. Leading Source Target"
        assert temperature._attr_unique_id == "test_entry_123_leading_source_temperature"
        assert target._attr_unique_id == "test_entry_123_leading_source_target"
        assert temperature._attr_native_unit_of_measurement is not None
        assert target._attr_native_unit_of_measurement is not None

    def test_not_diagnostic(self):
        coord = _coordinator_with_leading_source()
        for cls in (LeadingSourceTemperatureSensor, LeadingSourceTargetSensor):
            sensor = cls(coord, coord.entry, _make_device_info())
            assert sensor._attr_entity_category is None

    def test_values_and_rounding(self):
        coord = _coordinator_with_leading_source(current=15.349, target=19.0)
        temperature = LeadingSourceTemperatureSensor(
            coord, coord.entry, _make_device_info()
        )
        target = LeadingSourceTargetSensor(coord, coord.entry, _make_device_info())
        assert temperature.native_value == 15.35
        assert target.native_value == 19.0
        assert temperature.available is True
        assert target.available is True

    def test_unavailable_without_leading_source(self):
        coord = _coordinator_with_leading_source(
            source=None, current=None, target=None
        )
        for cls in (LeadingSourceTemperatureSensor, LeadingSourceTargetSensor):
            sensor = cls(coord, coord.entry, _make_device_info())
            assert sensor.native_value is None
            assert sensor.available is False
            attrs = sensor.extra_state_attributes
            assert attrs["source_entity_id"] is None
            assert attrs["delta"] is None

    def test_attributes_name_the_source(self):
        coord = _coordinator_with_leading_source(source="climate.room2", delta=3.704)
        sensor = LeadingSourceTemperatureSensor(
            coord, coord.entry, _make_device_info()
        )
        assert sensor.extra_state_attributes == {
            "source_entity_id": "climate.room2",
            "delta": 3.7,
            "demand_active": True,
        }

    def test_sort_after_delta_max_and_before_room_deltas(self):
        coord = _coordinator_with_leading_source()
        di = _make_device_info()
        names = [
            DestinationSetpointSensor(coord, coord.entry, di)._attr_name,
            MaxDeltaSensor(coord, coord.entry, di)._attr_name,
            LeadingSourceTemperatureSensor(coord, coord.entry, di)._attr_name,
            LeadingSourceTargetSensor(coord, coord.entry, di)._attr_name,
            RoomDeltaSensor(coord, coord.entry, "climate.room1", di)._attr_name,
        ]
        assert names == sorted(names)
