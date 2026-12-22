"""ClimateSync coordinator: delta algorithm, anti-flap, rate limiting, resync."""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DELTA_SOURCE_ENTITIES,
    CONF_DEMAND_ACTIVATION_THRESHOLD,
    CONF_DEMAND_DEACTIVATION_THRESHOLD,
    CONF_DESTINATION_ENTITY,
    CONF_DESTINATION_TARGET,
    CONF_IDLE_MODE,
    CONF_IDLE_TEMPERATURE,
    CONF_IDLE_VALUE,
    CONF_MAX_SETPOINT,
    CONF_MIN_CHANGE_THRESHOLD,
    CONF_MIN_SEND_INTERVAL,
    CONF_PRIMARY_SOURCE_ENTITIES,
    CONF_RESYNC_INTERVAL,
    CONF_ROUNDING_DIRECTION,
    CONF_ROUNDING_MODE,
    CONF_SECONDARY_DEMAND_THRESHOLD,
    CONF_SOURCE_ENTITIES,
    DEFAULT_DEMAND_ACTIVATION_THRESHOLD,
    DEFAULT_DEMAND_DEACTIVATION_THRESHOLD,
    DEFAULT_DESTINATION_TARGET,
    DEFAULT_IDLE_TEMPERATURE,
    DEFAULT_MAX_SETPOINT,
    DEFAULT_MIN_CHANGE_THRESHOLD,
    DEFAULT_MIN_SEND_INTERVAL,
    DEFAULT_RESYNC_INTERVAL,
    DEFAULT_ROUNDING_DIRECTION,
    DEFAULT_ROUNDING_MODE,
    DEFAULT_SECONDARY_DEMAND_THRESHOLD,
    DESTINATION_TARGET_HIGH,
    DESTINATION_TARGET_LOW,
    DESTINATION_TARGETS,
    IDLE_MODE_DELTA,
    IDLE_MODE_LEADING,
    IDLE_MODE_TARGET,
    ROUNDING_DIRECTION_CEILING,
    ROUNDING_DIRECTION_FLOOR,
    ROUNDING_DIRECTIONS,
    ROUNDING_MODE_2DEC,
    ROUNDING_MODE_HALF,
    ROUNDING_MODES,
    STATUS_APPLY_FAILED,
    STATUS_DEGRADED_SOURCE_DATA,
    STATUS_DESTINATION_UNAVAILABLE,
    STATUS_MISMATCH,
    STATUS_MISSING_SOURCE_DATA,
    STATUS_OK,
    STATUS_RATE_LIMITED,
)
from .setback import destination_limits, finite_temperature, idle_target

_LOGGER = logging.getLogger(__name__)
_ROUNDING_EPSILON = 1e-9
_DEMAND_EPSILON = 1e-6


def _setpoint_change_required(current: float, desired: float, threshold: float) -> bool:
    """Include the configured minimum, tolerating decimal float representation.

    An unchanged target never needs sending, including when the minimum is zero.
    """
    difference = abs(current - desired)
    return (
        difference > _ROUNDING_EPSILON and difference + _ROUNDING_EPSILON >= threshold
    )


def _safe_float(value: Any) -> float | None:
    """Convert a value to float, returning None if it is unavailable/unknown/missing."""
    if value is None:
        return None
    str_val = str(value).lower()
    if str_val in ("unknown", "unavailable", "none", ""):
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _rounding_step(mode: str) -> tuple[float, int]:
    """Return the quantum and display precision for a rounding mode."""
    if mode == ROUNDING_MODE_HALF:
        return 0.5, 1
    if mode == ROUNDING_MODE_2DEC:
        return 0.01, 2
    # Default / ROUNDING_MODE_1DEC
    return 0.1, 1


def _normalize_rounding_mode(mode: str) -> str:
    """Return a safe rounding mode."""
    if mode in ROUNDING_MODES:
        return mode
    return DEFAULT_ROUNDING_MODE


def _normalize_rounding_direction(direction: str) -> str:
    """Return a safe rounding direction."""
    if direction in ROUNDING_DIRECTIONS:
        return direction
    return DEFAULT_ROUNDING_DIRECTION


def _round_scaled(scaled: float, direction: str) -> float:
    """Round a scaled value using epsilon-safe floor/nearest/ceiling logic.

    Floor uses +epsilon for values slightly below boundaries; ceiling uses
    -epsilon for values slightly above boundaries, so float artifacts still
    land on the expected step. Nearest intentionally uses plain Python
    round() to preserve the legacy v1.2.1 behavior for existing configs.
    """
    if direction == ROUNDING_DIRECTION_FLOOR:
        return float(math.floor(scaled + _ROUNDING_EPSILON))
    if direction == ROUNDING_DIRECTION_CEILING:
        return float(math.ceil(scaled - _ROUNDING_EPSILON))
    return float(round(scaled))


def round_setpoint(
    value: float,
    rounding_mode: str,
    rounding_direction: str = DEFAULT_ROUNDING_DIRECTION,
) -> float:
    """Round a setpoint using the selected mode and direction."""
    mode = _normalize_rounding_mode(rounding_mode)
    direction = _normalize_rounding_direction(rounding_direction)
    step, precision = _rounding_step(mode)
    scaled = value / step
    rounded = _round_scaled(scaled, direction) * step

    return round(rounded, precision)


def _apply_rounding(value: float, mode: str) -> float:
    """Apply the legacy nearest rounding mode to a temperature value."""
    return round_setpoint(value, mode, DEFAULT_ROUNDING_DIRECTION)


def _next_demand_state(
    current_state: bool,
    delta: float,
    activation_threshold: float,
    deactivation_threshold: float,
) -> bool:
    """Apply the configured hysteresis to one demand scope."""
    if current_state:
        return delta > deactivation_threshold + _DEMAND_EPSILON
    return delta + _DEMAND_EPSILON >= activation_threshold


def select_leading_source(
    selected_source: str | None,
    room_deltas: dict[str, dict[str, Any]],
) -> str | None:
    """Return the climate source whose temperatures describe the heating need.

    While a source drives the setpoint (``selected_source``), that source is
    the leading one, provided it is a climate entity with both temperatures.
    A numeric delta sensor has no room temperatures, so nothing is reported.

    Without a selected source (no demand) the climate source with the highest
    raw delta is returned, i.e. the room closest to needing heat. Ties keep the
    configured order. Sources that are off, unavailable or incomplete are
    ignored. ``None`` means no source has usable temperatures.
    """
    if selected_source is not None:
        row = room_deltas.get(selected_source)
        if row is None or row["current"] is None or row["target"] is None:
            return None
        return selected_source

    best: str | None = None
    best_raw_delta = 0.0
    for entity_id, row in room_deltas.items():
        if (
            row["source_status"] != "active"
            or row["current"] is None
            or row["target"] is None
        ):
            continue
        if best is None or row["raw_delta"] > best_raw_delta:
            best = entity_id
            best_raw_delta = row["raw_delta"]
    return best


class ClimateSyncCoordinator:
    """Drives delta-based thermostat synchronisation."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise coordinator."""
        self.hass = hass
        self.entry = entry

        # Resolved config / options
        self._source_entities: list[str] = []
        self._delta_source_entities: list[str] = []
        self._primary_source_entities: list[str] = []
        self._destination_entity: str = ""
        self._destination_target: str = DEFAULT_DESTINATION_TARGET
        self._idle_temperature: float = DEFAULT_IDLE_TEMPERATURE
        self._idle_mode: str = IDLE_MODE_TARGET
        self.idle_setpoint: float | None = None
        self.idle_fallback_active: bool = False
        self._max_setpoint: float = DEFAULT_MAX_SETPOINT
        self._rounding_mode: str = DEFAULT_ROUNDING_MODE
        self._rounding_direction: str = DEFAULT_ROUNDING_DIRECTION
        self._resync_interval: int = DEFAULT_RESYNC_INTERVAL
        self._min_change_threshold: float = DEFAULT_MIN_CHANGE_THRESHOLD
        self._min_send_interval: int = DEFAULT_MIN_SEND_INTERVAL
        self._demand_activation_threshold: float = DEFAULT_DEMAND_ACTIVATION_THRESHOLD
        self._demand_deactivation_threshold: float = (
            DEFAULT_DEMAND_DEACTIVATION_THRESHOLD
        )

        self.secondary_demand_threshold = DEFAULT_SECONDARY_DEMAND_THRESHOLD
        self.secondary_delta_max = 0.0
        self.selected_delta = 0.0
        self.selected_source: str | None = None
        # Climate source whose own temperatures describe the heating need
        self.leading_source: str | None = None
        self.leading_source_current: float | None = None
        self.leading_source_target: float | None = None

        # Per-room deltas  {entity_id: {"delta": float, "current": float|None, "target": float|None}}
        self.room_deltas: dict[str, dict[str, Any]] = {}
        self.delta_max: float = 0.0
        self.leading_room: str | None = None
        self.demand_active: bool = False
        self.usable_source_count: int = 0
        self.degraded_source_entities: list[str] = []
        self.inactive_source_entities: list[str] = []
        self.primary_delta_max: float = 0.0
        self.primary_leading_room: str | None = None
        self.primary_demand_active: bool = False
        self.primary_usable_source_count: int = 0
        self.primary_degraded_source_entities: list[str] = []
        self.primary_inactive_source_entities: list[str] = []

        # Destination tracking
        self.destination_current_temperature: float | None = None
        self.destination_current_target: float | None = None
        self.destination_paired_target: float | None = None

        # Computed setpoint
        self.raw_setpoint: float | None = None
        self.rounded_setpoint: float | None = None
        self.computed_setpoint: float | None = None

        # Diagnostics
        self.status: str = STATUS_OK
        self.last_update_time: datetime | None = None
        self.last_service_call_time: datetime | None = None
        self.last_desired_setpoint: float | None = None
        self.last_applied_setpoint: float | None = None
        self.mismatch_since: datetime | None = None
        self.mismatch_seconds: float = 0.0
        self.resync_count: int = 0
        self.apply_attempts: int = 0
        self.apply_failures: int = 0
        self.last_error: str | None = None
        self.evaluation_count: int = 0
        self.skipped_anti_flap: int = 0
        self.skipped_rate_limit: int = 0

        # Internal
        self._unsub_state_listeners: list = []
        self._unsub_resync: Any | None = None
        self._listeners: list = []

    # ------------------------------------------------------------------
    # Setup / teardown
    # ------------------------------------------------------------------

    async def async_setup(self) -> None:
        """Set up coordinator, resolve config, register listeners."""
        self.async_apply_options()
        # Do initial calculation
        await self._async_evaluate()

    def async_apply_options(self) -> None:
        """Re-read config entry data + options (called on options update)."""
        data = self.entry.data
        opts = self.entry.options

        self._source_entities = list(
            opts.get(CONF_SOURCE_ENTITIES, data.get(CONF_SOURCE_ENTITIES, []))
        )
        self._delta_source_entities = list(
            opts.get(
                CONF_DELTA_SOURCE_ENTITIES,
                data.get(CONF_DELTA_SOURCE_ENTITIES, []),
            )
        )
        self._source_entities = list(
            dict.fromkeys(self._source_entities + self._delta_source_entities)
        )
        configured_primary_sources = list(
            opts.get(
                CONF_PRIMARY_SOURCE_ENTITIES,
                data.get(CONF_PRIMARY_SOURCE_ENTITIES, self._source_entities),
            )
        )
        configured_primary_set = set(configured_primary_sources)
        self._primary_source_entities = [
            entity_id
            for entity_id in self._source_entities
            if entity_id in configured_primary_set
        ]
        self._destination_entity = opts.get(
            CONF_DESTINATION_ENTITY, data.get(CONF_DESTINATION_ENTITY, "")
        )
        destination_target = opts.get(
            CONF_DESTINATION_TARGET,
            data.get(CONF_DESTINATION_TARGET, DEFAULT_DESTINATION_TARGET),
        )
        self._destination_target = (
            destination_target
            if destination_target in DESTINATION_TARGETS
            else DEFAULT_DESTINATION_TARGET
        )

        # Options override data for shared keys
        self._idle_temperature = float(
            opts.get(
                CONF_IDLE_VALUE,
                opts.get(
                    CONF_IDLE_TEMPERATURE,
                    data.get(
                        CONF_IDLE_VALUE,
                        data.get(CONF_IDLE_TEMPERATURE, DEFAULT_IDLE_TEMPERATURE),
                    ),
                ),
            )
        )
        self._idle_mode = opts.get(
            CONF_IDLE_MODE, data.get(CONF_IDLE_MODE, IDLE_MODE_TARGET)
        )
        self._max_setpoint = float(
            opts.get(
                CONF_MAX_SETPOINT,
                data.get(CONF_MAX_SETPOINT, DEFAULT_MAX_SETPOINT),
            )
        )
        self._rounding_mode = opts.get(
            CONF_ROUNDING_MODE,
            data.get(CONF_ROUNDING_MODE, DEFAULT_ROUNDING_MODE),
        )
        self._rounding_mode = _normalize_rounding_mode(self._rounding_mode)
        self._rounding_direction = _normalize_rounding_direction(
            opts.get(
                CONF_ROUNDING_DIRECTION,
                data.get(CONF_ROUNDING_DIRECTION, DEFAULT_ROUNDING_DIRECTION),
            )
        )
        self._resync_interval = int(
            opts.get(
                CONF_RESYNC_INTERVAL,
                data.get(CONF_RESYNC_INTERVAL, DEFAULT_RESYNC_INTERVAL),
            )
        )
        self._min_change_threshold = float(
            opts.get(
                CONF_MIN_CHANGE_THRESHOLD,
                data.get(CONF_MIN_CHANGE_THRESHOLD, DEFAULT_MIN_CHANGE_THRESHOLD),
            )
        )
        self._min_send_interval = int(
            opts.get(
                CONF_MIN_SEND_INTERVAL,
                data.get(CONF_MIN_SEND_INTERVAL, DEFAULT_MIN_SEND_INTERVAL),
            )
        )
        self.secondary_demand_threshold = float(
            opts.get(
                CONF_SECONDARY_DEMAND_THRESHOLD,
                data.get(CONF_SECONDARY_DEMAND_THRESHOLD, DEFAULT_SECONDARY_DEMAND_THRESHOLD),
            )
        )
        self._demand_activation_threshold = float(
            opts.get(
                CONF_DEMAND_ACTIVATION_THRESHOLD,
                data.get(
                    CONF_DEMAND_ACTIVATION_THRESHOLD,
                    DEFAULT_DEMAND_ACTIVATION_THRESHOLD,
                ),
            )
        )
        self._demand_deactivation_threshold = float(
            opts.get(
                CONF_DEMAND_DEACTIVATION_THRESHOLD,
                data.get(
                    CONF_DEMAND_DEACTIVATION_THRESHOLD,
                    DEFAULT_DEMAND_DEACTIVATION_THRESHOLD,
                ),
            )
        )

        # Re-register listeners with updated intervals if already set up
        self._teardown_listeners()
        self._setup_listeners()

    @staticmethod
    def _has_relevant_change(event: Any) -> bool:
        """Return True when temperature-relevant attributes changed.

        Only ``current_temperature``, target-temperature attributes, and the
        main entity state (e.g. heat → off, unavailable) are considered relevant.
        Other attribute changes (hvac_action, preset_mode, …) are ignored so
        that integrations like Versatile Thermostat, which forward many TRV
        attribute updates, do not trigger unnecessary evaluations.
        """
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")

        # Entity added or removed — always evaluate
        if old_state is None or new_state is None:
            return True

        # Main state changed (e.g. heat → off, unavailable)
        if old_state.state != new_state.state:
            return True

        _ATTRS = (
            "current_temperature",
            "temperature",
            "target_temp_low",
            DESTINATION_TARGET_HIGH,
        )
        old_attrs = old_state.attributes
        new_attrs = new_state.attributes
        for attr in _ATTRS:
            if old_attrs.get(attr) != new_attrs.get(attr):
                return True

        # A delta sensor's unit is part of its input contract. Re-evaluate a
        # unit failure/recovery even when the numeric state is unchanged.
        if event.data.get("entity_id", "").startswith("sensor."):
            return old_attrs.get("unit_of_measurement") != new_attrs.get(
                "unit_of_measurement"
            )

        return False

    def _setup_listeners(self) -> None:
        """Register state-change listeners and periodic resync."""
        if not self._source_entities and not self._destination_entity:
            return

        entities_to_watch = list(self._source_entities)
        if self._destination_entity:
            entities_to_watch.append(self._destination_entity)

        @callback
        def _handle_state_change(event: Any) -> None:
            if self._has_relevant_change(event):
                # When the destination itself changed its reported temperature
                # after ClimateSync already set it (e.g. firmware compensation),
                # bypass the rate limiter so the correction is applied immediately.
                triggered_by_destination = (
                    event.data.get("entity_id") == self._destination_entity
                )
                self.hass.async_create_task(
                    self._async_evaluate(bypass_rate_limit=triggered_by_destination)
                )

        self._unsub_state_listeners = [
            async_track_state_change_event(
                self.hass,
                entities_to_watch,
                _handle_state_change,
            )
        ]

        self._unsub_resync = async_track_time_interval(
            self.hass,
            self._async_resync,
            timedelta(seconds=self._resync_interval),
        )

    def _teardown_listeners(self) -> None:
        """Unsubscribe all listeners."""
        for unsub in self._unsub_state_listeners:
            unsub()
        self._unsub_state_listeners = []
        if self._unsub_resync is not None:
            self._unsub_resync()
            self._unsub_resync = None

    def async_teardown(self) -> None:
        """Tear down on unload."""
        self._teardown_listeners()

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    async def _async_evaluate(self, *, bypass_rate_limit: bool = False) -> None:
        """Compute deltas, setpoint, and apply if needed."""
        self.last_update_time = dt_util.utcnow()
        self.evaluation_count += 1
        _LOGGER.debug("ClimateSync: evaluation #%d started", self.evaluation_count)

        # Read destination state
        dest_state = self.hass.states.get(self._destination_entity)
        if dest_state is None or dest_state.state in ("unavailable", "unknown"):
            self.status = STATUS_DESTINATION_UNAVAILABLE
            _LOGGER.debug(
                "ClimateSync: destination %s unavailable",
                self._destination_entity,
            )
            self._notify_listeners()
            return

        self.destination_current_temperature = finite_temperature(
            dest_state.attributes.get("current_temperature")
        )
        self.destination_current_target = _safe_float(
            dest_state.attributes.get(self._destination_target)
        )
        self.destination_paired_target = (
            _safe_float(dest_state.attributes.get(DESTINATION_TARGET_HIGH))
            if self._destination_target == DESTINATION_TARGET_LOW
            else None
        )

        if self.destination_current_target is None or (
            self._destination_target == DESTINATION_TARGET_LOW
            and self.destination_paired_target is None
        ):
            self.status = STATUS_DESTINATION_UNAVAILABLE
            self.last_error = (
                f"Destination {self._destination_entity} does not expose "
                f"a valid {self._destination_target} target"
            )
            _LOGGER.warning("ClimateSync: %s", self.last_error)
            self._notify_listeners()
            return

        _LOGGER.debug(
            "ClimateSync: destination current=%.2f target=%s",
            self.destination_current_temperature or 0.0,
            self.destination_current_target,
        )

        # Compute room deltas
        self.room_deltas = {}
        self.usable_source_count = 0
        self.degraded_source_entities = []
        self.inactive_source_entities = []
        max_delta = 0.0
        leading = None
        for entity_id in self._source_entities:
            state: State | None = self.hass.states.get(entity_id)
            if state is None or state.state in ("unavailable", "unknown"):
                self.room_deltas[entity_id] = {
                    "delta": 0.0,
                    "current": None,
                    "target": None,
                    "raw_delta": 0.0,
                    "source_entity_id": entity_id,
                    "source_status": "unavailable",
                }
                self.degraded_source_entities.append(entity_id)
                _LOGGER.debug("ClimateSync: source %s unavailable", entity_id)
                continue

            if entity_id in self._delta_source_entities:
                # Explicit delta input, not a room temperature or a percentage.
                current = target = None
                value = _safe_float(state.state)
                if state.attributes.get("unit_of_measurement") != "°C":
                    source_status = "invalid_delta_unit"
                elif value is None or not math.isfinite(value):
                    source_status = "invalid_delta"
                else:
                    source_status = "active"
                if source_status == "active":
                    self.usable_source_count += 1
                    raw_delta = effective_raw_delta = value
                else:
                    self.degraded_source_entities.append(entity_id)
                    raw_delta = effective_raw_delta = 0.0
            else:
                current = _safe_float(state.attributes.get("current_temperature"))
                target = _safe_float(state.attributes.get("temperature"))

                if state.state == "off" and current is not None:
                    self.usable_source_count += 1
                    self.inactive_source_entities.append(entity_id)
                    raw_delta = 0.0
                    effective_raw_delta = 0.0
                    source_status = "inactive_off"
                elif current is None or target is None:
                    self.degraded_source_entities.append(entity_id)
                    raw_delta = 0.0
                    effective_raw_delta = 0.0
                    source_status = "missing_temperature"
                else:
                    self.usable_source_count += 1
                    raw_delta = target - current
                    effective_raw_delta = raw_delta
                    source_status = "active"

            delta = max(effective_raw_delta, 0.0)

            self.room_deltas[entity_id] = {
                "delta": delta,
                "current": current,
                "target": target,
                "raw_delta": raw_delta,
                "source_entity_id": entity_id,
                "source_status": source_status,
            }

            if delta > max_delta:
                max_delta = delta
                leading = entity_id

            _LOGGER.debug(
                "ClimateSync: room %s current=%.2f target=%.2f delta=%.2f",
                entity_id,
                current or 0.0,
                target or 0.0,
                delta,
            )

        self.delta_max = max_delta
        self.leading_room = leading

        primary_rows = {
            entity_id: self.room_deltas[entity_id]
            for entity_id in self._primary_source_entities
            if entity_id in self.room_deltas
        }
        self.primary_usable_source_count = sum(
            row["source_status"] in ("active", "inactive_off")
            for row in primary_rows.values()
        )
        self.primary_degraded_source_entities = [
            entity_id
            for entity_id, row in primary_rows.items()
            if row["source_status"]
            in (
                "unavailable",
                "missing_temperature",
                "invalid_delta",
                "invalid_delta_unit",
            )
        ]
        self.primary_inactive_source_entities = [
            entity_id
            for entity_id, row in primary_rows.items()
            if row["source_status"] == "inactive_off"
        ]
        self.primary_delta_max = 0.0
        self.primary_leading_room = None
        for entity_id, row in primary_rows.items():
            if row["delta"] > self.primary_delta_max:
                self.primary_delta_max = row["delta"]
                self.primary_leading_room = entity_id

        self.secondary_delta_max = 0.0
        secondary_leading_source = None
        for entity_id, row in self.room_deltas.items():
            if entity_id not in primary_rows and row["delta"] > self.secondary_delta_max:
                self.secondary_delta_max = row["delta"]
                secondary_leading_source = entity_id

        if self.secondary_demand_threshold == 0:
            # Preserve the original maximum and source ordering for existing entries.
            self.selected_delta = max_delta
            self.selected_source = leading
        elif (
            self.secondary_delta_max + _DEMAND_EPSILON >= self.secondary_demand_threshold
            and self.secondary_delta_max > self.primary_delta_max
        ):
            self.selected_delta = self.secondary_delta_max
            self.selected_source = secondary_leading_source
        else:
            self.selected_delta = self.primary_delta_max
            self.selected_source = self.primary_leading_room

        # Expose the real temperatures of the leading climate source.
        self.leading_source = select_leading_source(
            self.selected_source, self.room_deltas
        )
        if self.leading_source is None:
            self.leading_source_current = None
            self.leading_source_target = None
        else:
            leading_row = self.room_deltas[self.leading_source]
            self.leading_source_current = leading_row["current"]
            self.leading_source_target = leading_row["target"]

        # Apply demand hysteresis before setpoint calculation. A small positive
        # source delta is often measurement or rounding noise and must not turn
        # the central heat source on. Once demand is active, keep it active
        # until the lower deactivation threshold is reached.
        self.demand_active = _next_demand_state(
            self.demand_active,
            self.selected_delta,
            self._demand_activation_threshold,
            self._demand_deactivation_threshold,
        )
        if self.primary_usable_source_count == 0:
            self.primary_demand_active = False
        else:
            self.primary_demand_active = _next_demand_state(
                self.primary_demand_active,
                self.primary_delta_max,
                self._demand_activation_threshold,
                self._demand_deactivation_threshold,
            )

        # The configured value means an absolute target or a non-negative setback.
        minimum, maximum = destination_limits(dest_state.attributes)
        self.idle_fallback_active = (
            self._idle_mode == IDLE_MODE_DELTA
            and self.destination_current_temperature is None
        ) or (
            self._idle_mode == IDLE_MODE_LEADING
            and self.leading_source_target is None
        )
        self.idle_setpoint = idle_target(
            self._idle_mode,
            self._idle_temperature,
            self.destination_current_temperature,
            minimum,
            self.leading_source_target,
        )
        if not self.demand_active or self.destination_current_temperature is None:
            setpoint_raw = self.idle_setpoint
        else:
            setpoint_raw = self.destination_current_temperature + self.selected_delta

        if setpoint_raw is None or not math.isfinite(setpoint_raw):
            self.status = STATUS_DESTINATION_UNAVAILABLE
            self.last_error = (
                "Cannot calculate idle target without a current temperature or minimum"
            )
            self._notify_listeners()
            return

        self.raw_setpoint = setpoint_raw
        setpoint_rounded = round_setpoint(
            setpoint_raw,
            self._rounding_mode,
            self._rounding_direction,
        )
        self.rounded_setpoint = setpoint_rounded
        # Intersect the configured ceiling, device range and preserved upper target.
        ceiling = self._max_setpoint
        if maximum is not None:
            ceiling = min(ceiling, maximum)
        if (
            self._destination_target == DESTINATION_TARGET_LOW
            and self.destination_paired_target is not None
        ):
            ceiling = min(ceiling, self.destination_paired_target)
        if minimum is not None and minimum > ceiling:
            self.status = STATUS_DESTINATION_UNAVAILABLE
            self.last_error = "Destination target limits are inconsistent"
            self._notify_listeners()
            return
        setpoint_final = min(setpoint_rounded, ceiling)
        if minimum is not None:
            setpoint_final = max(setpoint_final, minimum)
        if setpoint_final != setpoint_rounded:
            _LOGGER.warning(
                "ClimateSync: clamped target %.2f to %.2f (minimum=%s, ceiling=%.2f)",
                setpoint_rounded,
                setpoint_final,
                minimum,
                ceiling,
            )
        self.computed_setpoint = setpoint_final
        self.last_desired_setpoint = setpoint_final

        _LOGGER.debug(
            "ClimateSync: computed setpoint=%.2f raw=%.2f rounded=%.2f "
            "(rounding_mode=%s, rounding_direction=%s, max_delta=%.2f, leading=%s)",
            setpoint_final,
            setpoint_raw,
            setpoint_rounded,
            self._rounding_mode,
            self._rounding_direction,
            max_delta,
            leading,
        )

        # Mismatch tracking
        if self.destination_current_target is not None:
            diff = abs(self.destination_current_target - setpoint_final)
            if _setpoint_change_required(
                self.destination_current_target,
                setpoint_final,
                self._min_change_threshold,
            ):
                if self.mismatch_since is None:
                    self.mismatch_since = dt_util.utcnow()
                self.mismatch_seconds = (
                    dt_util.utcnow() - self.mismatch_since
                ).total_seconds()
                _LOGGER.debug(
                    "ClimateSync: mismatch detected, desired=%.2f actual=%.2f diff=%.2f for %.1fs",
                    setpoint_final,
                    self.destination_current_target,
                    diff,
                    self.mismatch_seconds,
                )
            else:
                self.mismatch_since = None
                self.mismatch_seconds = 0.0

        # Reset status before apply – apply may set RATE_LIMITED or APPLY_FAILED
        self.status = STATUS_OK

        # Apply setpoint
        await self._async_apply_setpoint(
            setpoint_final, bypass_rate_limit=bypass_rate_limit
        )

        # Determine final status: preserve apply-specific status, then layer on
        # evaluation-level statuses in priority order.
        if self.status not in (STATUS_APPLY_FAILED, STATUS_RATE_LIMITED):
            if self.usable_source_count == 0:
                self.status = STATUS_MISSING_SOURCE_DATA
            elif self.degraded_source_entities:
                self.status = STATUS_DEGRADED_SOURCE_DATA
            elif self.mismatch_seconds > 0:
                self.status = STATUS_MISMATCH

        _LOGGER.debug(
            "ClimateSync: evaluation #%d finished, status=%s",
            self.evaluation_count,
            self.status,
        )

        self._notify_listeners()

    @callback
    def _async_resync(self, _now: Any) -> None:
        """Periodic resync callback."""
        self.resync_count += 1
        _LOGGER.debug("ClimateSync: periodic resync #%d", self.resync_count)
        if self.status not in (
            STATUS_DESTINATION_UNAVAILABLE,
            STATUS_APPLY_FAILED,
        ):
            self.hass.async_create_task(self._async_evaluate())

    async def _async_apply_setpoint(
        self, setpoint: float, *, bypass_rate_limit: bool = False
    ) -> None:
        """Apply setpoint to destination if anti-flap and rate-limit allow."""
        current_target = self.destination_current_target

        # Anti-flap
        if current_target is not None:
            if not _setpoint_change_required(
                current_target, setpoint, self._min_change_threshold
            ):
                self.skipped_anti_flap += 1
                _LOGGER.debug(
                    "ClimateSync: skipped (anti-flap), current=%.2f desired=%.2f diff=%.2f threshold=%.2f",
                    current_target,
                    setpoint,
                    abs(current_target - setpoint),
                    self._min_change_threshold,
                )
                return

        # Rate limiting – skipped when the destination itself triggered the
        # evaluation (firmware-side change that ClimateSync must correct).
        if self.last_service_call_time is not None:
            elapsed = (dt_util.utcnow() - self.last_service_call_time).total_seconds()
            if elapsed < self._min_send_interval:
                if bypass_rate_limit:
                    _LOGGER.debug(
                        "ClimateSync: rate-limit bypassed (destination self-changed), "
                        "elapsed=%.1fs min_interval=%ds",
                        elapsed,
                        self._min_send_interval,
                    )
                else:
                    self.skipped_rate_limit += 1
                    self.status = STATUS_RATE_LIMITED
                    _LOGGER.debug(
                        "ClimateSync: skipped (rate-limit), elapsed=%.1fs min_interval=%ds",
                        elapsed,
                        self._min_send_interval,
                    )
                    return

        self.apply_attempts += 1
        _LOGGER.debug(
            "ClimateSync: applying setpoint %.2f to %s (attempt #%d)",
            setpoint,
            self._destination_entity,
            self.apply_attempts,
        )
        try:
            service_data: dict[str, Any] = {
                "entity_id": self._destination_entity,
                self._destination_target: setpoint,
            }
            if self._destination_target == DESTINATION_TARGET_LOW:
                latest_state = self.hass.states.get(self._destination_entity)
                latest_high = (
                    _safe_float(latest_state.attributes.get(DESTINATION_TARGET_HIGH))
                    if latest_state is not None
                    else None
                )
                if latest_high is None:
                    raise ValueError(
                        "Destination no longer exposes a valid target_temp_high"
                    )
                if setpoint > latest_high:
                    setpoint = latest_high
                    service_data[DESTINATION_TARGET_LOW] = setpoint
                    self.computed_setpoint = setpoint
                    self.last_desired_setpoint = setpoint
                service_data[DESTINATION_TARGET_HIGH] = latest_high

            await self.hass.services.async_call(
                "climate",
                "set_temperature",
                service_data,
                blocking=True,
            )
            self.last_applied_setpoint = setpoint
            self.last_service_call_time = dt_util.utcnow()
            _LOGGER.debug(
                "ClimateSync: setpoint %.2f applied successfully",
                setpoint,
            )
        except Exception as exc:  # noqa: BLE001 – service calls can raise many HA-internal types
            self.apply_failures += 1
            self.last_error = str(exc)
            self.status = STATUS_APPLY_FAILED
            _LOGGER.error(
                "ClimateSync: failed to set temperature on %s: %s",
                self._destination_entity,
                exc,
            )

    # ------------------------------------------------------------------
    # Listener helpers (for sensor entities to subscribe)
    # ------------------------------------------------------------------

    def async_add_listener(self, update_callback: Any) -> Any:
        """Register a listener that is called after each evaluation."""
        self._listeners.append(update_callback)

        @callback
        def _remove() -> None:
            self._listeners.remove(update_callback)

        return _remove

    @callback
    def _notify_listeners(self) -> None:
        """Notify all registered listeners."""
        for listener in list(self._listeners):
            listener()

    # ------------------------------------------------------------------
    # Properties for sensors
    # ------------------------------------------------------------------

    @property
    def source_entities(self) -> list[str]:
        """Return source entity ids."""
        return self._source_entities

    @property
    def delta_source_entities(self) -> list[str]:
        """Return the explicitly configured numerical delta inputs."""
        return self._delta_source_entities

    @property
    def primary_source_entities(self) -> list[str]:
        """Return primary source entity ids."""
        return self._primary_source_entities

    @property
    def destination_entity(self) -> str:
        """Return destination entity id."""
        return self._destination_entity

    @property
    def idle_temperature(self) -> float | None:
        """Return the absolute idle temperature, including in relative mode."""
        return (
            self._idle_temperature
            if self._idle_mode == IDLE_MODE_TARGET
            else self.idle_setpoint
        )

    @property
    def idle_mode(self) -> str:
        """Return how the single idle value is interpreted."""
        return self._idle_mode

    @property
    def idle_value(self) -> float:
        """Return the configured absolute target or temperature reduction."""
        return self._idle_temperature

    @property
    def max_setpoint(self) -> float:
        """Return maximum setpoint."""
        return self._max_setpoint

    @property
    def rounding_mode(self) -> str:
        """Return rounding mode."""
        return self._rounding_mode

    @property
    def rounding_direction(self) -> str:
        """Return rounding direction."""
        return self._rounding_direction

    @property
    def resync_interval(self) -> int:
        """Return the periodic resync interval in seconds."""
        return self._resync_interval

    @property
    def min_change_threshold(self) -> float:
        """Return the destination anti-flap threshold."""
        return self._min_change_threshold

    @property
    def min_send_interval(self) -> int:
        """Return the minimum interval between destination writes."""
        return self._min_send_interval

    @property
    def destination_target(self) -> str:
        """Return the configured destination target attribute."""
        return self._destination_target

    @property
    def demand_activation_threshold(self) -> float:
        """Return the delta required to activate heating demand."""
        return self._demand_activation_threshold

    @property
    def demand_deactivation_threshold(self) -> float:
        """Return the delta at or below which heating demand stops."""
        return self._demand_deactivation_threshold
