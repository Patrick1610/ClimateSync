"""Tests for ClimateSyncCoordinator."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Mock the homeassistant package tree before importing coordinator
# ---------------------------------------------------------------------------
_mock_ha = MagicMock()

# homeassistant.core.callback must act as a transparent decorator
_mock_ha.core.callback = lambda fn: fn

# dt_util.utcnow – default return value; tests can override via patch
_mock_dt_util = MagicMock()
_NOW = datetime(2024, 1, 1, 12, 0, 0)
_mock_dt_util.utcnow = MagicMock(return_value=_NOW)

# Wire dt_util into the mock tree so `from homeassistant.util import dt` resolves
_mock_ha.util.dt = _mock_dt_util

_modules = {
    "homeassistant": _mock_ha,
    "homeassistant.config_entries": _mock_ha.config_entries,
    "homeassistant.core": _mock_ha.core,
    "homeassistant.helpers": _mock_ha.helpers,
    "homeassistant.helpers.event": _mock_ha.helpers.event,
    "homeassistant.util": _mock_ha.util,
    "homeassistant.util.dt": _mock_dt_util,
}

for mod_name, mod_obj in _modules.items():
    sys.modules.setdefault(mod_name, mod_obj)

# Now safe to import our code
from custom_components.climatesync.const import (  # noqa: E402
    CONF_DELTA_SOURCE_ENTITIES,
    CONF_DEMAND_ACTIVATION_THRESHOLD,
    CONF_DEMAND_DEACTIVATION_THRESHOLD,
    CONF_DESTINATION_ENTITY,
    CONF_DESTINATION_TARGET,
    CONF_IDLE_TEMPERATURE,
    CONF_MAX_SETPOINT,
    CONF_MIN_CHANGE_THRESHOLD,
    CONF_MIN_SEND_INTERVAL,
    CONF_PRIMARY_SOURCE_ENTITIES,
    CONF_RESYNC_INTERVAL,
    CONF_ROUNDING_DIRECTION,
    CONF_ROUNDING_MODE,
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
    DESTINATION_TARGET_LOW,
    ROUNDING_DIRECTION_CEILING,
    ROUNDING_DIRECTION_FLOOR,
    ROUNDING_DIRECTION_NEAREST,
    ROUNDING_MODE_1DEC,
    ROUNDING_MODE_2DEC,
    ROUNDING_MODE_HALF,
    STATUS_APPLY_FAILED,
    STATUS_DEGRADED_SOURCE_DATA,
    STATUS_MISMATCH,
    STATUS_MISSING_SOURCE_DATA,
    STATUS_OK,
    STATUS_RATE_LIMITED,
)
from custom_components.climatesync.coordinator import (  # noqa: E402
    ClimateSyncCoordinator,
    _apply_rounding,
    _safe_float,
    round_setpoint,
    select_leading_source,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_state(
    current_temperature: float | None,
    target_temperature: float | None,
    state: str = "heat",
    *,
    target_temp_low: float | None = None,
    target_temp_high: float | None = None,
) -> MagicMock:
    """Return a mock HA State object."""
    attrs: dict = {}
    if current_temperature is not None:
        attrs["current_temperature"] = current_temperature
    if target_temperature is not None:
        attrs["temperature"] = target_temperature
    if target_temp_low is not None:
        attrs["target_temp_low"] = target_temp_low
    if target_temp_high is not None:
        attrs["target_temp_high"] = target_temp_high
    s = MagicMock()
    s.state = state
    s.attributes = attrs
    return s


def _build_coordinator(
    *,
    source_entities: list[str] | None = None,
    delta_source_entities: list[str] | None = None,
    primary_source_entities: list[str] | None = None,
    destination_entity: str = "climate.dest",
    idle_temperature: float = DEFAULT_IDLE_TEMPERATURE,
    max_setpoint: float = DEFAULT_MAX_SETPOINT,
    min_change_threshold: float = DEFAULT_MIN_CHANGE_THRESHOLD,
    min_send_interval: int = DEFAULT_MIN_SEND_INTERVAL,
    resync_interval: int = DEFAULT_RESYNC_INTERVAL,
    rounding_mode: str = DEFAULT_ROUNDING_MODE,
    rounding_direction: str | None = None,
    demand_activation_threshold: float = DEFAULT_DEMAND_ACTIVATION_THRESHOLD,
    demand_deactivation_threshold: float = DEFAULT_DEMAND_DEACTIVATION_THRESHOLD,
    destination_target: str = DEFAULT_DESTINATION_TARGET,
) -> tuple[ClimateSyncCoordinator, MagicMock]:
    """Build a coordinator with a fully-mocked hass/entry, return (coordinator, hass)."""
    if source_entities is None:
        source_entities = ["climate.room1"]
    all_sources = source_entities + (delta_source_entities or [])
    if primary_source_entities is None:
        primary_source_entities = list(all_sources)

    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    hass.async_create_task.side_effect = lambda coroutine: coroutine.close()

    entry = MagicMock()
    entry.data = {
        CONF_SOURCE_ENTITIES: source_entities,
        CONF_PRIMARY_SOURCE_ENTITIES: primary_source_entities,
        CONF_DESTINATION_ENTITY: destination_entity,
        CONF_DESTINATION_TARGET: destination_target,
        CONF_IDLE_TEMPERATURE: idle_temperature,
    }
    entry.options = {
        CONF_ROUNDING_MODE: rounding_mode,
        CONF_MAX_SETPOINT: max_setpoint,
        CONF_MIN_CHANGE_THRESHOLD: min_change_threshold,
        CONF_MIN_SEND_INTERVAL: min_send_interval,
        CONF_RESYNC_INTERVAL: resync_interval,
        CONF_DEMAND_ACTIVATION_THRESHOLD: demand_activation_threshold,
        CONF_DEMAND_DEACTIVATION_THRESHOLD: demand_deactivation_threshold,
    }
    if delta_source_entities is not None:
        entry.data[CONF_DELTA_SOURCE_ENTITIES] = list(delta_source_entities)
    if rounding_direction is not None:
        entry.options[CONF_ROUNDING_DIRECTION] = rounding_direction

    coord = ClimateSyncCoordinator(hass, entry)
    # Apply config without setting up real HA listeners
    coord._source_entities = list(all_sources)
    coord._delta_source_entities = list(delta_source_entities or [])
    coord._primary_source_entities = list(primary_source_entities)
    coord._destination_entity = destination_entity
    coord._destination_target = destination_target
    coord._idle_temperature = float(idle_temperature)
    coord._max_setpoint = float(max_setpoint)
    coord._rounding_mode = rounding_mode
    if rounding_direction is not None:
        coord._rounding_direction = rounding_direction
    coord._min_change_threshold = float(min_change_threshold)
    coord._min_send_interval = int(min_send_interval)
    coord._resync_interval = int(resync_interval)
    coord._demand_activation_threshold = float(demand_activation_threshold)
    coord._demand_deactivation_threshold = float(demand_deactivation_threshold)

    return coord, hass


def _configure_states(hass: MagicMock, states: dict[str, MagicMock]) -> None:
    """Set ``hass.states.get`` to return per-entity mock states."""
    hass.states.get = lambda eid: states.get(eid)


def _delta_state(value: str, unit: str | None = "°C") -> MagicMock:
    state = MagicMock()
    state.state = value
    state.attributes = {"unit_of_measurement": unit}
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("sensor_delta", ["0.2", "0.45", "0.8", "6.208"])
async def test_mixed_sources_use_maximum_not_sum(sensor_delta):
    coord, hass = _build_coordinator(
        delta_source_entities=["sensor.pi_delta"], rounding_mode=ROUNDING_MODE_2DEC
    )
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(19.6, 20.0),
            "sensor.pi_delta": _delta_state(sensor_delta),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    expected = max(0.4, float(sensor_delta))
    assert coord.delta_max == pytest.approx(expected)
    assert coord.raw_setpoint == pytest.approx(20 + expected)
    assert coord.leading_room == (
        "sensor.pi_delta" if float(sensor_delta) > 0.4 else "climate.room1"
    )
    assert coord.usable_source_count == 2
    assert coord.room_deltas["sensor.pi_delta"]["current"] is None
    assert coord.room_deltas["sensor.pi_delta"]["target"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value", [None, "unknown", "unavailable", "", "oops", "nan", "inf", "-inf"]
)
async def test_bad_delta_contributes_zero_without_blocking_climate(value):
    coord, hass = _build_coordinator(delta_source_entities=["sensor.pi_delta"])
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(19.0, 20.0),
            "sensor.pi_delta": None if value is None else _delta_state(value),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    assert coord.delta_max == 1.0
    assert coord.raw_setpoint == 21.0
    assert coord.room_deltas["sensor.pi_delta"]["delta"] == 0
    assert coord.degraded_source_entities == ["sensor.pi_delta"]
    assert coord.status == STATUS_DEGRADED_SOURCE_DATA
    assert coord.demand_active is True
    assert hass.services.async_call.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", [None, "%", "°F", "K"])
async def test_wrong_delta_unit_is_zero_not_room_temperature_or_percentage(unit):
    coord, hass = _build_coordinator(delta_source_entities=["sensor.pi_delta"])
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(19.0, 20.0),
            "sensor.pi_delta": _delta_state("90", unit),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    assert coord.delta_max == 1
    assert coord.room_deltas["sensor.pi_delta"]["source_status"] == "invalid_delta_unit"


@pytest.mark.asyncio
@pytest.mark.parametrize("value, expected", [("0", 0), ("-0.5", 0), ("0.45", 0.45)])
async def test_sensor_only_configuration_accepts_zero_and_clamps_negative(
    value, expected
):
    coord, hass = _build_coordinator(
        source_entities=[], delta_source_entities=["sensor.pi_delta"]
    )
    _configure_states(
        hass,
        {
            "sensor.pi_delta": _delta_state(value),
            "climate.dest": _make_state(20.0, 21.0),
        },
    )
    await coord._async_evaluate()
    assert coord.delta_max == expected
    assert coord.usable_source_count == 1
    assert coord.degraded_source_entities == []
    assert coord.raw_setpoint == (20 + expected if expected else coord.idle_temperature)


@pytest.mark.asyncio
async def test_missing_climate_does_not_block_sensor_and_all_missing_withdraws_demand():
    coord, hass = _build_coordinator(delta_source_entities=["sensor.pi_delta"])
    states = {
        "sensor.pi_delta": _delta_state("0.6"),
        "climate.dest": _make_state(20.0, 20.6),
    }
    _configure_states(hass, states)
    await coord._async_evaluate()
    assert coord.delta_max == 0.6
    assert coord.demand_active
    states.clear()
    states["climate.dest"] = _make_state(20.0, 20.6)
    await coord._async_evaluate()
    assert coord.delta_max == 0
    assert not coord.demand_active
    assert coord.computed_setpoint == coord.idle_temperature
    assert coord.status == STATUS_MISSING_SOURCE_DATA


@pytest.mark.asyncio
async def test_delta_sensor_primary_scope_and_existing_hysteresis():
    coord, hass = _build_coordinator(
        delta_source_entities=["sensor.pi_delta"],
        primary_source_entities=["sensor.pi_delta"],
        demand_activation_threshold=0.1,
        demand_deactivation_threshold=0.0,
    )
    states = {
        "climate.room1": _make_state(19.0, 20.0),
        "climate.dest": _make_state(20.0, 21.0),
    }
    _configure_states(hass, states)
    for value, primary_active in [
        ("0.09", False),
        ("0.1", True),
        ("0.05", True),
        ("0", False),
        ("nan", False),
    ]:
        states["sensor.pi_delta"] = _delta_state(value)
        await coord._async_evaluate()
        assert coord.demand_active is True
        assert coord.primary_demand_active is primary_active
    assert coord.primary_degraded_source_entities == ["sensor.pi_delta"]


def test_apply_options_preserves_legacy_selection_and_watches_mixed_sources():
    coord, _ = _build_coordinator(primary_source_entities=["climate.room1"])
    coord.async_apply_options()
    assert coord.source_entities == ["climate.room1"]
    assert coord.delta_source_entities == []
    assert coord.primary_source_entities == ["climate.room1"]
    assert CONF_DELTA_SOURCE_ENTITIES not in coord.entry.data
    coord.entry.options[CONF_DELTA_SOURCE_ENTITIES] = ["sensor.pi_delta"]
    coord.entry.options[CONF_PRIMARY_SOURCE_ENTITIES] = ["sensor.pi_delta"]
    with patch(
        "custom_components.climatesync.coordinator.async_track_state_change_event"
    ) as track:
        coord.async_apply_options()
    assert coord.source_entities == ["climate.room1", "sensor.pi_delta"]
    assert coord.delta_source_entities == ["sensor.pi_delta"]
    assert coord.primary_source_entities == ["sensor.pi_delta"]
    assert track.call_args.args[1] == [
        "climate.room1",
        "sensor.pi_delta",
        "climate.dest",
    ]


def test_numeric_sensor_state_change_is_relevant():
    event = MagicMock()
    event.data = {"old_state": _delta_state("0.1"), "new_state": _delta_state("0.2")}
    assert ClimateSyncCoordinator._has_relevant_change(event)


def test_delta_sensor_unit_change_is_relevant_without_numeric_change():
    event = MagicMock()
    event.data = {
        "entity_id": "sensor.pi_delta",
        "old_state": _delta_state("0.6", "%"),
        "new_state": _delta_state("0.6", "°C"),
    }
    assert ClimateSyncCoordinator._has_relevant_change(event)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSafeFloat:
    """Unit tests for _safe_float helper."""

    def test_valid(self):
        assert _safe_float("21.5") == 21.5

    def test_none(self):
        assert _safe_float(None) is None

    def test_unknown(self):
        assert _safe_float("unknown") is None

    def test_unavailable(self):
        assert _safe_float("unavailable") is None


class TestApplyRounding:
    """Unit tests for _apply_rounding helper."""

    def test_half_step(self):
        # 21.3 → nearest 0.5 is 21.5
        assert _apply_rounding(21.3, "half_step") == 21.5

    def test_half_step_rounds_down(self):
        # 19.2 → nearest 0.5 is 19.0 (standard rounding, not ceiling)
        assert _apply_rounding(19.2, "half_step") == 19.0

    def test_half_step_exact_half_unchanged(self):
        assert _apply_rounding(19.0, "half_step") == 19.0
        assert _apply_rounding(19.5, "half_step") == 19.5

    def test_1dec(self):
        assert _apply_rounding(21.34, "1_decimal") == 21.3

    def test_2dec(self):
        assert _apply_rounding(21.346, "2_decimals") == 21.35

    @pytest.mark.parametrize(
        ("value", "mode", "expected"),
        [
            (19.25, ROUNDING_MODE_HALF, 19.0),
            (20.25, ROUNDING_MODE_HALF, 20.0),
            (19.15, ROUNDING_MODE_1DEC, 19.1),
            (19.25, ROUNDING_MODE_1DEC, 19.2),
            (19.005, ROUNDING_MODE_2DEC, 19.0),
            (19.025, ROUNDING_MODE_2DEC, 19.02),
        ],
    )
    def test_legacy_nearest_tie_cases(self, value: float, mode: str, expected: float):
        assert _apply_rounding(value, mode) == expected


class TestRoundSetpoint:
    """Unit tests for round_setpoint helper."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.2, 19.0),
            (19.3, 19.5),
            (19.0, 19.0),
            (19.5, 19.5),
            (19.25, 19.0),
            (20.25, 20.0),
        ],
    )
    def test_half_step_nearest(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_HALF, ROUNDING_DIRECTION_NEAREST)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.1, 19.0),
            (19.5, 19.5),
            (19.9, 19.5),
            (19.0, 19.0),
        ],
    )
    def test_half_step_floor(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_HALF, ROUNDING_DIRECTION_FLOOR)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.1, 19.5),
            (19.5, 19.5),
            (19.6, 20.0),
            (19.0, 19.0),
        ],
    )
    def test_half_step_ceiling(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_HALF, ROUNDING_DIRECTION_CEILING)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.14, 19.1),
            (19.16, 19.2),
            (19.10, 19.1),
            (19.15, 19.1),
            (19.25, 19.2),
        ],
    )
    def test_1_decimal_nearest(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_1DEC, ROUNDING_DIRECTION_NEAREST)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.19, 19.1),
            (19.11, 19.1),
            (19.10, 19.1),
        ],
    )
    def test_1_decimal_floor(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_1DEC, ROUNDING_DIRECTION_FLOOR)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.11, 19.2),
            (19.19, 19.2),
            (19.10, 19.1),
        ],
    )
    def test_1_decimal_ceiling(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_1DEC, ROUNDING_DIRECTION_CEILING)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.114, 19.11),
            (19.116, 19.12),
            (19.10, 19.1),
            (19.005, 19.0),
            (19.025, 19.02),
        ],
    )
    def test_2_decimals_nearest(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_2DEC, ROUNDING_DIRECTION_NEAREST)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.119, 19.11),
            (19.111, 19.11),
            (19.10, 19.1),
        ],
    )
    def test_2_decimals_floor(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_2DEC, ROUNDING_DIRECTION_FLOOR)
            == expected
        )

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (19.111, 19.12),
            (19.119, 19.12),
            (19.10, 19.1),
        ],
    )
    def test_2_decimals_ceiling(self, value: float, expected: float):
        assert (
            round_setpoint(value, ROUNDING_MODE_2DEC, ROUNDING_DIRECTION_CEILING)
            == expected
        )

    def test_missing_rounding_direction_defaults_to_nearest(self):
        coord, _ = _build_coordinator(rounding_mode=ROUNDING_MODE_HALF)

        coord.async_apply_options()

        assert coord.rounding_direction == DEFAULT_ROUNDING_DIRECTION
        assert coord.rounding_direction == ROUNDING_DIRECTION_NEAREST
        assert (
            round_setpoint(19.2, coord.rounding_mode, coord.rounding_direction) == 19.0
        )

    def test_invalid_rounding_direction_falls_back_to_nearest(self):
        assert round_setpoint(19.3, ROUNDING_MODE_HALF, "invalid") == 19.5

    def test_invalid_rounding_mode_falls_back_to_default(self):
        assert round_setpoint(19.26, "invalid_mode", ROUNDING_DIRECTION_FLOOR) == 19.2

    def test_epsilon_safe_floor_and_ceiling(self):
        assert (
            round_setpoint(19.5000000001, ROUNDING_MODE_HALF, ROUNDING_DIRECTION_FLOOR)
            == 19.5
        )
        assert (
            round_setpoint(
                19.4999999999, ROUNDING_MODE_HALF, ROUNDING_DIRECTION_CEILING
            )
            == 19.5
        )


def test_apply_options_invalid_rounding_direction_defaults_to_nearest():
    coord, _ = _build_coordinator(rounding_mode=ROUNDING_MODE_HALF)
    coord.entry.options[CONF_ROUNDING_DIRECTION] = "bad_value"

    coord.async_apply_options()

    assert coord.rounding_direction == DEFAULT_ROUNDING_DIRECTION


def test_apply_options_reads_demand_hysteresis_thresholds():
    """Configured activation and deactivation thresholds are applied."""
    coord, _ = _build_coordinator()
    coord.entry.options[CONF_DEMAND_ACTIVATION_THRESHOLD] = 0.5
    coord.entry.options[CONF_DEMAND_DEACTIVATION_THRESHOLD] = 0.2

    coord.async_apply_options()

    assert coord.demand_activation_threshold == 0.5
    assert coord.demand_deactivation_threshold == 0.2


def test_initial_config_control_values_are_read_from_entry_data():
    """Step-4 values stored during setup work before an options save."""
    coord, _ = _build_coordinator()
    coord.entry.options = {}
    coord.entry.data[CONF_RESYNC_INTERVAL] = 120
    coord.entry.data[CONF_MIN_CHANGE_THRESHOLD] = 0.5
    coord.entry.data[CONF_MIN_SEND_INTERVAL] = 20

    coord.async_apply_options()

    assert coord._resync_interval == 120
    assert coord._min_change_threshold == 0.5
    assert coord._min_send_interval == 20


def test_legacy_config_defaults_all_sources_to_primary():
    """Entries created before primary selection preserve their old scope."""
    coord, _ = _build_coordinator(source_entities=["climate.room1", "climate.room2"])
    coord.entry.data.pop(CONF_PRIMARY_SOURCE_ENTITIES)
    coord.entry.options.pop(CONF_PRIMARY_SOURCE_ENTITIES, None)

    coord.async_apply_options()

    assert coord.primary_source_entities == [
        "climate.room1",
        "climate.room2",
    ]


def test_apply_options_reads_destination_target():
    """The selected destination target attribute is applied from options."""
    coord, _ = _build_coordinator()
    coord.entry.options[CONF_DESTINATION_TARGET] = DESTINATION_TARGET_LOW

    coord.async_apply_options()

    assert coord.destination_target == DESTINATION_TARGET_LOW


def test_legacy_config_defaults_to_single_temperature_target():
    """Existing entries without a target selection retain historical behaviour."""
    coord, _ = _build_coordinator()
    coord.entry.data.pop(CONF_DESTINATION_TARGET)
    coord.entry.options.pop(CONF_DESTINATION_TARGET, None)

    coord.async_apply_options()

    assert coord.destination_target == DEFAULT_DESTINATION_TARGET


# ---------------------------------------------------------------------------
# Core coordinator tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_mismatch_is_set():
    """STATUS_MISMATCH is set when destination target differs from computed setpoint."""
    coord, hass = _build_coordinator(min_change_threshold=0.2)

    # Source room: target 23, current 20 → delta 3
    # Destination: current 20, existing target 18 (will mismatch computed 23)
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=23.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=18.0
            ),
        },
    )

    # utcnow must advance so that mismatch_seconds > 0 on the second eval.
    # First eval sets mismatch_since; second eval computes elapsed > 0.
    t0 = datetime(2024, 1, 1, 12, 0, 0)
    t1 = t0 + timedelta(seconds=5)
    call_times = iter(
        [
            t0,
            t0,
            t0,
            t0,
            t0,  # first eval calls
            t1,
            t1,
            t1,
            t1,
            t1,
        ]
    )  # second eval calls
    _mock_dt_util.utcnow = MagicMock(side_effect=lambda: next(call_times))

    try:
        await coord._async_evaluate()
        # After first eval mismatch_since is set but mismatch_seconds == 0.
        # The service call succeeds so status may be OK or MISMATCH depending on
        # mismatch_seconds.  Reset the service call time so rate-limit doesn't block.
        coord.last_service_call_time = None

        await coord._async_evaluate()

        assert coord.computed_setpoint == 23.0
        assert coord.mismatch_seconds > 0
        assert coord.status == STATUS_MISMATCH
    finally:
        _mock_dt_util.utcnow = MagicMock(return_value=_NOW)


@pytest.mark.asyncio
async def test_status_ok_when_in_sync():
    """STATUS_OK when destination target already matches computed setpoint."""
    coord, hass = _build_coordinator(min_change_threshold=0.2)

    # Source: target 22, current 20 → delta 2; dest current 20 → setpoint 22
    # Dest target already 22 → within threshold → anti-flap skips → no mismatch
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.computed_setpoint == 22.0
    assert coord.status == STATUS_OK


@pytest.mark.asyncio
async def test_blocking_true_in_service_call():
    """The service call to set_temperature must use blocking=True."""
    coord, hass = _build_coordinator(min_change_threshold=0.2)

    # Force a mismatch large enough to trigger apply
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=25.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=18.0
            ),
        },
    )

    await coord._async_evaluate()

    hass.services.async_call.assert_called_once()
    _, kwargs = hass.services.async_call.call_args
    assert kwargs.get("blocking") is True


@pytest.mark.asyncio
async def test_anti_flap_skip_counter():
    """skipped_anti_flap increments when change is within threshold."""
    coord, hass = _build_coordinator(min_change_threshold=0.5)

    # Computed setpoint = dest_current + delta = 20 + 2 = 22.0
    # Dest target already 22.1 → diff 0.1 < threshold 0.5 → anti-flap skip
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=22.1
            ),
        },
    )

    assert coord.skipped_anti_flap == 0
    await coord._async_evaluate()
    assert coord.skipped_anti_flap == 1

    # Second evaluation should also skip
    await coord._async_evaluate()
    assert coord.skipped_anti_flap == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("current_target", "threshold", "expected_send"),
    [
        (21.9, 0.1, True),
        (22.1, 0.1, True),
        (21.8, 0.2, True),
        (22.2, 0.2, True),
        (21.95, 0.1, False),
        (22.0999, 0.1, False),
        (22.0, 0.0, False),
        (22.0000000001, 0.0, False),
        (22.01, 0.0, True),
    ],
)
async def test_minimum_destination_change_is_inclusive(
    current_target, threshold, expected_send
):
    """A whole configured step is sent in either direction; equality is quiet."""
    coord, hass = _build_coordinator(min_change_threshold=threshold)
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=current_target
            ),
        },
    )

    await coord._async_evaluate()

    assert hass.services.async_call.call_count == int(expected_send)
    assert (coord.mismatch_since is not None) is expected_send
    assert coord.skipped_anti_flap == int(not expected_send)
    if expected_send:
        assert hass.services.async_call.call_args.args[2]["temperature"] == 22.0


@pytest.mark.asyncio
async def test_rate_limit_skip_counter():
    """skipped_rate_limit increments when service call is rate-limited."""
    coord, hass = _build_coordinator(
        min_change_threshold=0.2,
        min_send_interval=60,
    )

    # First call: mismatch triggers actual service call
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=25.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=18.0
            ),
        },
    )

    await coord._async_evaluate()
    assert coord.skipped_rate_limit == 0
    assert hass.services.async_call.call_count == 1

    # Change dest target so anti-flap won't fire, but rate limit will
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=25.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=19.0
            ),
        },
    )

    await coord._async_evaluate()
    assert coord.skipped_rate_limit == 1
    assert coord.status == STATUS_RATE_LIMITED


@pytest.mark.asyncio
async def test_evaluation_count_increments():
    """evaluation_count increases with each _async_evaluate call."""
    coord, hass = _build_coordinator()

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
        },
    )

    assert coord.evaluation_count == 0
    await coord._async_evaluate()
    assert coord.evaluation_count == 1
    await coord._async_evaluate()
    assert coord.evaluation_count == 2
    await coord._async_evaluate()
    assert coord.evaluation_count == 3


@pytest.mark.asyncio
async def test_apply_failure_sets_status():
    """STATUS_APPLY_FAILED is set when the service call raises an exception."""
    coord, hass = _build_coordinator(min_change_threshold=0.2)

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=25.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=18.0
            ),
        },
    )

    hass.services.async_call = AsyncMock(side_effect=RuntimeError("connection lost"))

    await coord._async_evaluate()

    assert coord.status == STATUS_APPLY_FAILED
    assert coord.apply_failures == 1
    assert coord.last_error == "connection lost"


@pytest.mark.asyncio
async def test_degraded_source_takes_priority_over_mismatch():
    """Partial source loss is degraded while valid demand is still applied."""
    coord, hass = _build_coordinator(
        source_entities=["climate.room1", "climate.room2"],
        min_change_threshold=0.2,
    )

    # room1 is fine, room2 is unavailable
    # dest target 18 vs computed setpoint from room1 → mismatch exists too
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=25.0
            ),
            "climate.room2": _make_state(
                current_temperature=None, target_temperature=None, state="unavailable"
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=18.0
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.status == STATUS_DEGRADED_SOURCE_DATA
    assert coord.usable_source_count == 1
    assert coord.degraded_source_entities == ["climate.room2"]
    assert hass.services.async_call.call_count == 1


@pytest.mark.asyncio
async def test_off_source_with_valid_temperature_is_usable_zero_demand():
    """An off source with a valid measurement is inactive, not degraded."""
    coord, hass = _build_coordinator()
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(20.0, None, state="off"),
            "climate.dest": _make_state(20.0, DEFAULT_IDLE_TEMPERATURE),
        },
    )

    await coord._async_evaluate()

    assert coord.status == STATUS_OK
    assert coord.usable_source_count == 1
    assert coord.degraded_source_entities == []
    assert coord.inactive_source_entities == ["climate.room1"]
    assert coord.room_deltas["climate.room1"]["source_status"] == "inactive_off"
    assert coord.delta_max == 0.0
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_no_usable_sources_applies_idle_fallback():
    """A complete source-data outage actively withdraws prior heat demand."""
    coord, hass = _build_coordinator(source_entities=["climate.room1", "climate.room2"])
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(None, None, state="unavailable"),
            "climate.room2": _make_state(20.0, None, state="heat"),
            "climate.dest": _make_state(20.0, 18.0),
        },
    )

    await coord._async_evaluate()

    assert coord.status == STATUS_MISSING_SOURCE_DATA
    assert coord.usable_source_count == 0
    assert coord.degraded_source_entities == ["climate.room1", "climate.room2"]
    assert coord.computed_setpoint == DEFAULT_IDLE_TEMPERATURE
    assert coord.last_desired_setpoint == DEFAULT_IDLE_TEMPERATURE
    hass.services.async_call.assert_awaited_once_with(
        "climate",
        "set_temperature",
        {
            "entity_id": "climate.dest",
            "temperature": DEFAULT_IDLE_TEMPERATURE,
        },
        blocking=True,
    )


# ---------------------------------------------------------------------------
# Status priority ordering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_apply_failed_takes_priority_over_rate_limited():
    """STATUS_APPLY_FAILED takes priority over all other evaluation-level statuses."""
    coord, hass = _build_coordinator(min_change_threshold=0.2)

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=25.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=18.0
            ),
        },
    )

    hass.services.async_call = AsyncMock(side_effect=RuntimeError("boom"))

    await coord._async_evaluate()
    assert coord.status == STATUS_APPLY_FAILED


# ---------------------------------------------------------------------------
# Additional edge-case tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_destination_unavailable_when_state_unavailable():
    """STATUS_DESTINATION_UNAVAILABLE when destination entity is unavailable."""
    coord, hass = _build_coordinator()

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=22.0, state="unavailable"
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.status == "destination_unavailable"
    # Service call should NOT have been attempted
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_destination_unavailable_when_entity_missing():
    """STATUS_DESTINATION_UNAVAILABLE when destination entity does not exist."""
    coord, hass = _build_coordinator()

    # Destination entity returns None (not in HA state machine)
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.status == "destination_unavailable"
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_resync_increments_count():
    """Periodic resync callback increments resync_count and triggers evaluation."""
    coord, hass = _build_coordinator()

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
        },
    )

    assert coord.resync_count == 0
    coord._async_resync(None)
    assert coord.resync_count == 1
    coord._async_resync(None)
    assert coord.resync_count == 2

    # Verify async_create_task was called (evaluation triggered)
    assert hass.async_create_task.call_count == 2


@pytest.mark.asyncio
async def test_resync_skipped_when_apply_failed():
    """Resync should NOT trigger evaluation when status is APPLY_FAILED."""
    coord, hass = _build_coordinator()

    coord.status = STATUS_APPLY_FAILED
    coord._async_resync(None)
    assert coord.resync_count == 1
    # async_create_task should NOT have been called
    hass.async_create_task.assert_not_called()


@pytest.mark.asyncio
async def test_idle_temperature_when_no_demand():
    """When all rooms are satisfied (delta ≤ 0), destination gets idle temperature."""
    coord, hass = _build_coordinator(idle_temperature=5.0)

    # Room is already at target → delta = 0
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=22.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=20.0
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.computed_setpoint == 5.0
    assert coord.delta_max == 0.0


@pytest.mark.asyncio
async def test_small_positive_delta_does_not_activate_demand():
    """A 0.1 °C room delta must not start central heating by default."""
    coord, hass = _build_coordinator(
        idle_temperature=17.5,
        rounding_mode=ROUNDING_MODE_HALF,
        rounding_direction=ROUNDING_DIRECTION_CEILING,
    )

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=21.9, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=22.0, target_temperature=17.5
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.delta_max == pytest.approx(0.1)
    assert coord.demand_active is False
    assert coord.computed_setpoint == 17.5
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_demand_activates_at_activation_threshold():
    """Demand starts once the room delta reaches the configured threshold."""
    coord, hass = _build_coordinator(
        idle_temperature=17.5,
        min_change_threshold=0.0,
        rounding_mode=ROUNDING_MODE_HALF,
        rounding_direction=ROUNDING_DIRECTION_CEILING,
    )

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=21.7, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=22.0, target_temperature=17.5
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.delta_max == pytest.approx(0.3)
    assert coord.demand_active is True
    assert coord.raw_setpoint == pytest.approx(22.3)
    assert coord.computed_setpoint == 22.5


@pytest.mark.asyncio
async def test_lower_target_is_read_and_written_with_preserved_upper_target():
    """A range destination receives an atomic low/high service call."""
    coord, hass = _build_coordinator(
        destination_target=DESTINATION_TARGET_LOW,
        min_change_threshold=0.0,
    )

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0,
                target_temperature=None,
                target_temp_low=18.0,
                target_temp_high=26.0,
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.destination_current_target == 18.0
    assert coord.destination_paired_target == 26.0
    assert coord.computed_setpoint == 22.0
    call_args = hass.services.async_call.call_args
    assert call_args[0][2] == {
        "entity_id": "climate.dest",
        "target_temp_low": 22.0,
        "target_temp_high": 26.0,
    }


@pytest.mark.asyncio
async def test_lower_target_re_reads_upper_target_immediately_before_write():
    """The atomic range call preserves the latest, not a stale, upper target."""
    coord, hass = _build_coordinator(
        destination_target=DESTINATION_TARGET_LOW,
        min_change_threshold=0.0,
    )
    room = _make_state(current_temperature=20.0, target_temperature=22.0)
    initial_dest = _make_state(
        current_temperature=20.0,
        target_temperature=None,
        target_temp_low=18.0,
        target_temp_high=26.0,
    )
    latest_dest = _make_state(
        current_temperature=20.0,
        target_temperature=None,
        target_temp_low=18.0,
        target_temp_high=27.0,
    )
    destination_reads = iter((initial_dest, latest_dest))

    def get_state(entity_id: str) -> MagicMock | None:
        if entity_id == "climate.room1":
            return room
        if entity_id == "climate.dest":
            return next(destination_reads)
        return None

    hass.states.get = get_state

    await coord._async_evaluate()

    call_args = hass.services.async_call.call_args
    assert call_args[0][2] == {
        "entity_id": "climate.dest",
        "target_temp_low": 22.0,
        "target_temp_high": 27.0,
    }


@pytest.mark.asyncio
async def test_lower_target_is_clamped_to_preserved_upper_target():
    """The lower range bound can never be written above the preserved upper bound."""
    coord, hass = _build_coordinator(
        destination_target=DESTINATION_TARGET_LOW,
        min_change_threshold=0.0,
        max_setpoint=35.0,
    )

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=15.0, target_temperature=30.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0,
                target_temperature=None,
                target_temp_low=18.0,
                target_temp_high=26.0,
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.computed_setpoint == 26.0
    call_args = hass.services.async_call.call_args
    assert call_args[0][2]["target_temp_low"] == 26.0
    assert call_args[0][2]["target_temp_high"] == 26.0


@pytest.mark.asyncio
async def test_lower_target_requires_valid_upper_target():
    """A range destination without a current upper bound is not written."""
    coord, hass = _build_coordinator(
        destination_target=DESTINATION_TARGET_LOW,
        min_change_threshold=0.0,
    )

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0,
                target_temperature=None,
                target_temp_low=18.0,
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.status == "destination_unavailable"
    assert "target_temp_low" in coord.last_error
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_demand_hysteresis_holds_then_deactivates():
    """Active demand persists through the hysteresis band and stops at 0.1 °C."""
    coord, hass = _build_coordinator(
        idle_temperature=17.5,
        min_change_threshold=0.0,
        rounding_mode=ROUNDING_MODE_1DEC,
    )

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=21.7, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=22.0, target_temperature=17.5
            ),
        },
    )
    await coord._async_evaluate()
    assert coord.demand_active is True

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=21.8, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=22.0, target_temperature=22.3
            ),
        },
    )
    await coord._async_evaluate()
    assert coord.delta_max == pytest.approx(0.2)
    assert coord.demand_active is True
    assert coord.computed_setpoint == 22.2

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=21.9, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=22.0, target_temperature=22.2
            ),
        },
    )
    await coord._async_evaluate()
    assert coord.delta_max == pytest.approx(0.1)
    assert coord.demand_active is False
    assert coord.computed_setpoint == 17.5


@pytest.mark.asyncio
async def test_secondary_source_can_start_general_but_not_primary_demand():
    """Secondary demand controls the destination without enabling piggyback."""
    coord, hass = _build_coordinator(
        source_entities=["climate.primary", "climate.secondary"],
        primary_source_entities=["climate.primary"],
        demand_activation_threshold=0.5,
        demand_deactivation_threshold=0.1,
        min_change_threshold=0.0,
    )
    _configure_states(
        hass,
        {
            "climate.primary": _make_state(20.0, 20.2),
            "climate.secondary": _make_state(20.0, 20.6),
            "climate.dest": _make_state(20.0, 17.5),
        },
    )

    await coord._async_evaluate()

    assert coord.delta_max == pytest.approx(0.6)
    assert coord.demand_active is True
    assert coord.primary_delta_max == pytest.approx(0.2)
    assert coord.primary_demand_active is False
    assert coord.leading_room == "climate.secondary"
    assert coord.primary_leading_room == "climate.primary"
    assert coord.computed_setpoint == pytest.approx(20.6)


@pytest.mark.asyncio
async def test_primary_demand_uses_same_hysteresis_thresholds():
    """Primary demand starts, holds, and stops at the shared thresholds."""
    coord, hass = _build_coordinator(
        source_entities=["climate.primary", "climate.secondary"],
        primary_source_entities=["climate.primary"],
        demand_activation_threshold=0.5,
        demand_deactivation_threshold=0.1,
        min_change_threshold=0.0,
    )

    _configure_states(
        hass,
        {
            "climate.primary": _make_state(20.0, 20.5),
            "climate.secondary": _make_state(20.0, 20.0),
            "climate.dest": _make_state(20.0, 17.5),
        },
    )
    await coord._async_evaluate()
    assert coord.primary_demand_active is True

    _configure_states(
        hass,
        {
            "climate.primary": _make_state(20.0, 20.3),
            "climate.secondary": _make_state(20.0, 20.0),
            "climate.dest": _make_state(20.0, 20.5),
        },
    )
    await coord._async_evaluate()
    assert coord.primary_delta_max == pytest.approx(0.3)
    assert coord.primary_demand_active is True

    _configure_states(
        hass,
        {
            "climate.primary": _make_state(20.0, 20.1),
            "climate.secondary": _make_state(20.0, 20.0),
            "climate.dest": _make_state(20.0, 20.3),
        },
    )
    await coord._async_evaluate()
    assert coord.primary_delta_max == pytest.approx(0.1)
    assert coord.primary_demand_active is False


@pytest.mark.asyncio
async def test_unusable_primary_scope_is_not_reported_as_active():
    """A degraded primary subset never reuses a stale active state."""
    coord, hass = _build_coordinator(
        source_entities=["climate.primary", "climate.secondary"],
        primary_source_entities=["climate.primary"],
        demand_activation_threshold=0.5,
        demand_deactivation_threshold=0.1,
    )
    coord.primary_demand_active = True
    _configure_states(
        hass,
        {
            "climate.primary": _make_state(None, None, state="unavailable"),
            "climate.secondary": _make_state(20.0, 21.0),
            "climate.dest": _make_state(20.0, 21.0),
        },
    )

    await coord._async_evaluate()

    assert coord.demand_active is True
    assert coord.primary_usable_source_count == 0
    assert coord.primary_degraded_source_entities == ["climate.primary"]
    assert coord.primary_demand_active is False


@pytest.mark.asyncio
async def test_hysteresis_band_does_not_activate_after_restart():
    """A fresh coordinator stays idle when the initial delta is inside the band."""
    coord, hass = _build_coordinator(idle_temperature=17.5)

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=21.8, target_temperature=22.0
            ),
            "climate.dest": _make_state(
                current_temperature=22.0, target_temperature=17.5
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.delta_max == pytest.approx(0.2)
    assert coord.demand_active is False
    assert coord.computed_setpoint == 17.5


@pytest.mark.asyncio
async def test_rounding_direction_applies_to_raw_setpoint_not_delta():
    """Rounding direction is applied after destination_current + delta_max."""
    coord, hass = _build_coordinator(
        min_change_threshold=0.0,
        rounding_mode=ROUNDING_MODE_HALF,
        rounding_direction=ROUNDING_DIRECTION_CEILING,
        demand_activation_threshold=0.0,
        demand_deactivation_threshold=0.0,
    )

    # delta=0.1 and destination_current=19.1 produce raw=19.2.
    # Ceiling raw 19.2 to half steps gives 19.5. If the delta were rounded
    # separately first, this would become 20.0, which is not desired.
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=20.0, target_temperature=20.1
            ),
            "climate.dest": _make_state(
                current_temperature=19.1, target_temperature=5.0
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.raw_setpoint == pytest.approx(19.2)
    assert coord.rounded_setpoint == 19.5
    assert coord.computed_setpoint == 19.5
    call_args = hass.services.async_call.call_args
    assert call_args[0][2]["temperature"] == 19.5


# ---------------------------------------------------------------------------
# State-change filtering tests
# ---------------------------------------------------------------------------


def _make_event(old_state: MagicMock | None, new_state: MagicMock | None) -> MagicMock:
    """Return a mock state_changed event."""
    event = MagicMock()
    event.data = {"old_state": old_state, "new_state": new_state}
    return event


class TestHasRelevantChange:
    """Tests for _has_relevant_change static method."""

    def test_new_entity_added(self):
        """Evaluate when entity is newly added (old_state is None)."""
        new = _make_state(current_temperature=20.0, target_temperature=22.0)
        event = _make_event(None, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True

    def test_entity_removed(self):
        """Evaluate when entity is removed (new_state is None)."""
        old = _make_state(current_temperature=20.0, target_temperature=22.0)
        event = _make_event(old, None)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True

    def test_main_state_changed(self):
        """Evaluate when main state changes (e.g. heat → off)."""
        old = _make_state(
            current_temperature=20.0, target_temperature=22.0, state="heat"
        )
        new = _make_state(
            current_temperature=20.0, target_temperature=22.0, state="off"
        )
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True

    def test_current_temperature_changed(self):
        """Evaluate when current_temperature changes."""
        old = _make_state(current_temperature=20.0, target_temperature=22.0)
        new = _make_state(current_temperature=20.5, target_temperature=22.0)
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True

    def test_target_temperature_changed(self):
        """Evaluate when target temperature changes."""
        old = _make_state(current_temperature=20.0, target_temperature=22.0)
        new = _make_state(current_temperature=20.0, target_temperature=23.0)
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True

    def test_lower_target_temperature_changed(self):
        """Evaluate when the lower range target changes."""
        old = _make_state(
            current_temperature=20.0,
            target_temperature=None,
            target_temp_low=18.0,
            target_temp_high=26.0,
        )
        new = _make_state(
            current_temperature=20.0,
            target_temperature=None,
            target_temp_low=19.0,
            target_temp_high=26.0,
        )
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True

    def test_upper_target_temperature_changed(self):
        """Evaluate when the preserved upper range target changes."""
        old = _make_state(
            current_temperature=20.0,
            target_temperature=None,
            target_temp_low=18.0,
            target_temp_high=26.0,
        )
        new = _make_state(
            current_temperature=20.0,
            target_temperature=None,
            target_temp_low=18.0,
            target_temp_high=27.0,
        )
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True

    def test_irrelevant_attribute_change_ignored(self):
        """Skip evaluation when only non-temperature attributes change."""
        old = _make_state(current_temperature=20.0, target_temperature=22.0)
        old.attributes["hvac_action"] = "heating"
        new = _make_state(current_temperature=20.0, target_temperature=22.0)
        new.attributes["hvac_action"] = "idle"
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is False

    def test_no_change_at_all(self):
        """Skip evaluation when nothing changed."""
        old = _make_state(current_temperature=20.0, target_temperature=22.0)
        new = _make_state(current_temperature=20.0, target_temperature=22.0)
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is False

    def test_unavailable_state_triggers_evaluation(self):
        """Evaluate when entity becomes unavailable."""
        old = _make_state(
            current_temperature=20.0, target_temperature=22.0, state="heat"
        )
        new = _make_state(
            current_temperature=20.0, target_temperature=22.0, state="unavailable"
        )
        event = _make_event(old, new)
        assert ClimateSyncCoordinator._has_relevant_change(event) is True


# ---------------------------------------------------------------------------
# Max setpoint cap tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_max_setpoint_clamps_computed_value():
    """Setpoint is clamped to max_setpoint when the raw value exceeds it."""
    # Simulate the Plugwise cascade: Emma current=19.9, delta=25.1 → raw 45.0
    # With max_setpoint=35 the coordinator must cap it at 35.
    coord, hass = _build_coordinator(max_setpoint=35.0, min_change_threshold=0.2)

    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=9.9, target_temperature=35.0
            ),
            "climate.dest": _make_state(
                current_temperature=19.9, target_temperature=5.0
            ),
        },
    )

    await coord._async_evaluate()

    # Raw setpoint = 19.9 + 25.1 = 45.0 – must be clamped to 35.0
    assert coord.computed_setpoint == 35.0
    # Service call must have been made with the capped value
    hass.services.async_call.assert_called_once()
    call_args = hass.services.async_call.call_args
    assert call_args[0][2]["temperature"] == 35.0


@pytest.mark.asyncio
async def test_max_setpoint_does_not_clamp_normal_value():
    """Setpoint below max_setpoint is passed through unchanged."""
    coord, hass = _build_coordinator(max_setpoint=35.0, min_change_threshold=0.2)

    # delta=5, dest_current=20 → setpoint=25, well below max_setpoint
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(
                current_temperature=15.0, target_temperature=20.0
            ),
            "climate.dest": _make_state(
                current_temperature=20.0, target_temperature=5.0
            ),
        },
    )

    await coord._async_evaluate()

    assert coord.computed_setpoint == 25.0


# ---------------------------------------------------------------------------
# Double-listener bug regression test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_setup_registers_listeners_exactly_once():
    """async_setup must not create duplicate state listeners.

    Previously, async_apply_options() (called from async_setup) already
    registered listeners, but async_setup then called _setup_listeners() a
    second time, orphaning the first subscription.  After the fix, only one
    subscription should be stored.
    """
    coord, hass = _build_coordinator()

    # Patch _setup_listeners to count invocations
    call_count = {"n": 0}
    original = coord._setup_listeners

    def counting_setup():
        call_count["n"] += 1
        original()

    coord._setup_listeners = counting_setup

    # async_apply_options internally calls _setup_listeners (via _teardown+setup)
    coord.async_apply_options()

    assert call_count["n"] == 1, (
        "async_apply_options must call _setup_listeners exactly once"
    )


# ---------------------------------------------------------------------------
# Destination-triggered rate-limit bypass tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rate_limit_bypassed_when_destination_triggers_evaluation():
    """When the destination itself changes its reported temperature, the rate
    limiter must be bypassed so ClimateSync corrects the mismatch immediately.

    Scenario mirrors the real-world Plugwise Emma 45°C incident:
    1. ClimateSync sets Emma to 35°C (last_service_call_time = now).
    2. Emma firmware autonomously reports 45°C ~2s later.
    3. The destination state-change event triggers _async_evaluate with
       bypass_rate_limit=True.
    4. Despite only 2s elapsing (well within min_send_interval=60s), the
       service call must still be made to push 35°C back.
    """
    coord, hass = _build_coordinator(
        min_change_threshold=0.2,
        min_send_interval=60,
    )

    # Step 1: simulate a prior service call recorded 2 seconds ago
    t0 = datetime(2024, 1, 1, 12, 0, 0)
    t2s = t0 + timedelta(seconds=2)

    with patch("custom_components.climatesync.coordinator.dt_util") as mock_dt:
        mock_dt.utcnow = MagicMock(return_value=t2s)
        coord.last_service_call_time = t0  # last call was 2s ago

        # Step 2: destination reports 45, but computed setpoint is 35
        _configure_states(
            hass,
            {
                "climate.room1": _make_state(
                    current_temperature=19.7, target_temperature=35.0
                ),
                "climate.dest": _make_state(
                    current_temperature=19.9, target_temperature=45.0
                ),
            },
        )

        # Step 3: evaluate as if triggered by the destination changing (bypass=True)
        await coord._async_evaluate(bypass_rate_limit=True)

    # Service call must have fired (rate limit bypassed)
    assert hass.services.async_call.call_count == 1
    call_args = hass.services.async_call.call_args
    assert call_args[0][2]["temperature"] == 35.0

    # skipped_rate_limit counter must NOT have been incremented
    assert coord.skipped_rate_limit == 0


@pytest.mark.asyncio
async def test_rate_limit_still_applies_for_source_triggered_evaluation():
    """Rate limiter must still apply when a source entity triggers the evaluation."""
    coord, hass = _build_coordinator(
        min_change_threshold=0.2,
        min_send_interval=60,
    )

    t0 = datetime(2024, 1, 1, 12, 0, 0)
    t2s = t0 + timedelta(seconds=2)

    with patch("custom_components.climatesync.coordinator.dt_util") as mock_dt:
        mock_dt.utcnow = MagicMock(return_value=t2s)
        coord.last_service_call_time = t0  # last call was 2s ago

        _configure_states(
            hass,
            {
                "climate.room1": _make_state(
                    current_temperature=19.7, target_temperature=35.0
                ),
                "climate.dest": _make_state(
                    current_temperature=19.9, target_temperature=20.0
                ),
            },
        )

        # Source-triggered evaluation (bypass=False, the default)
        await coord._async_evaluate(bypass_rate_limit=False)

    # Service call must NOT have fired (rate limited)
    hass.services.async_call.assert_not_called()
    assert coord.skipped_rate_limit == 1
    assert coord.status == STATUS_RATE_LIMITED


@pytest.mark.asyncio
@pytest.mark.parametrize("setback,expected", [(0, 20.7), (10, 10.7), (30, 5)])
async def test_relative_idle_target_follows_current_and_respects_device_minimum(
    setback, expected
):
    coord, hass = _build_coordinator(idle_temperature=setback)
    coord._idle_mode = "delta"
    dest = _make_state(20.7, 25)
    dest.attributes.update(min_temp=5, max_temp=35)
    _configure_states(
        hass, {"climate.room1": _make_state(20, 19), "climate.dest": dest}
    )
    await coord._async_evaluate()
    assert not coord.demand_active
    assert coord.computed_setpoint == expected
    assert hass.services.async_call.call_args.args[2]["temperature"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [None, float("nan"), float("inf")])
async def test_relative_idle_missing_current_withdraws_stale_demand_to_device_minimum(
    current,
):
    coord, hass = _build_coordinator(idle_temperature=0)
    coord._idle_mode = "delta"
    dest = _make_state(current, 25)
    dest.attributes.update(min_temp=5, max_temp=35)
    _configure_states(hass, {"climate.dest": dest})
    await coord._async_evaluate()
    assert coord.computed_setpoint == 5
    assert coord.idle_fallback_active
    assert hass.services.async_call.call_args.args[2]["temperature"] == 5


@pytest.mark.asyncio
async def test_delta_zero_returns_to_current_after_run_then_tracks_room_measurement():
    coord, hass = _build_coordinator(idle_temperature=0)
    coord._idle_mode = "delta"
    room = _make_state(19, 20)
    dest = _make_state(20.7, 10)
    dest.attributes.update(min_temp=5, max_temp=35)
    _configure_states(hass, {"climate.room1": room, "climate.dest": dest})
    await coord._async_evaluate(bypass_rate_limit=True)
    assert coord.computed_setpoint == 21.7
    room.attributes["temperature"] = 18
    await coord._async_evaluate(bypass_rate_limit=True)
    assert coord.computed_setpoint == 20.7
    dest.attributes["current_temperature"] = 20.8
    await coord._async_evaluate(bypass_rate_limit=True)
    assert coord.computed_setpoint == 20.8
    assert coord.idle_value == 0


@pytest.mark.asyncio
async def test_relative_idle_range_preserves_upper_target_and_clamps_lower():
    coord, hass = _build_coordinator(
        idle_temperature=0, destination_target=DESTINATION_TARGET_LOW
    )
    coord._idle_mode = "delta"
    dest = _make_state(20.7, None, target_temp_low=10, target_temp_high=20)
    dest.attributes.update(min_temp=5, max_temp=35)
    _configure_states(
        hass, {"climate.room1": _make_state(20, 19), "climate.dest": dest}
    )
    await coord._async_evaluate()
    assert coord.computed_setpoint == 20
    assert hass.services.async_call.call_args.args[2] == {
        "entity_id": "climate.dest",
        "target_temp_low": 20,
        "target_temp_high": 20,
    }


def test_new_options_zero_overrides_legacy_idle_and_survives_reload():
    coord, hass = _build_coordinator(idle_temperature=10)
    coord.entry.options.update(idle_mode="delta", idle_value=0, idle_temperature=17.5)
    coord.async_apply_options()
    assert coord.idle_mode == "delta"
    assert coord.idle_value == 0
    coord.async_apply_options()
    assert coord.idle_value == 0
    assert coord.destination_entity == "climate.dest"


@pytest.mark.asyncio
async def test_relative_idle_without_current_or_minimum_never_sends_invalid_target():
    coord, hass = _build_coordinator(idle_temperature=0)
    coord._idle_mode = "delta"
    _configure_states(hass, {"climate.dest": _make_state(None, 25)})
    await coord._async_evaluate()
    assert coord.status == "destination_unavailable"
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_inconsistent_device_limits_block_commands():
    coord, hass = _build_coordinator(idle_temperature=0, max_setpoint=20)
    coord._idle_mode = "delta"
    dest = _make_state(20.7, 25)
    dest.attributes.update(min_temp=25, max_temp=35)
    _configure_states(hass, {"climate.dest": dest})
    await coord._async_evaluate()
    assert coord.status == "destination_unavailable"
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_idle_minimum_clamp_is_visible_in_logs(caplog):
    coord, hass = _build_coordinator(idle_temperature=30)
    coord._idle_mode = "delta"
    dest = _make_state(20.7, 25)
    dest.attributes.update(min_temp=5, max_temp=35)
    _configure_states(hass, {"climate.dest": dest})
    await coord._async_evaluate()
    assert coord.computed_setpoint == 5
    assert "clamped target" in caplog.text


@pytest.mark.asyncio
async def test_tiny_active_demand_can_round_to_zero_emma_delta_but_zero_source_uses_idle():
    coord, hass = _build_coordinator(
        source_entities=[],
        delta_source_entities=["sensor.pi_delta"],
        idle_temperature=10,
        demand_activation_threshold=0.001,
        demand_deactivation_threshold=0,
    )
    source = _delta_state("0")
    dest = _make_state(20.3, 10)
    _configure_states(hass, {"sensor.pi_delta": source, "climate.dest": dest})
    await coord._async_evaluate(bypass_rate_limit=True)
    assert not coord.demand_active
    assert coord.computed_setpoint == 10
    hass.services.async_call.assert_not_called()

    # 1% normalized room power * 0.03. Keep it positive internally.
    source.state = "0.030"
    await coord._async_evaluate(bypass_rate_limit=True)
    assert coord.demand_active
    assert coord.primary_demand_active
    assert coord.raw_setpoint == pytest.approx(20.33)
    assert coord.computed_setpoint == 20.3
    assert hass.services.async_call.call_args.args[2]["temperature"] == 20.3

    # Larger requests still modulate normally.
    source.state = "0.300"
    dest.attributes["temperature"] = 20.3
    await coord._async_evaluate(bypass_rate_limit=True)
    assert coord.computed_setpoint == 20.6

    # Fully zero means withdraw to idle, not target=current.
    source.state = "0"
    dest.attributes["temperature"] = 20.6
    await coord._async_evaluate(bypass_rate_limit=True)
    assert not coord.demand_active
    assert not coord.primary_demand_active
    assert coord.computed_setpoint == 10
    assert hass.services.async_call.call_args.args[2]["temperature"] == 10


@pytest.mark.asyncio
async def test_millidegree_threshold_does_not_activate_from_zero_after_restart():
    coord, hass = _build_coordinator(
        source_entities=[],
        delta_source_entities=["sensor.pi_delta"],
        idle_temperature=10,
        demand_activation_threshold=0.001,
        demand_deactivation_threshold=0,
    )
    source = _delta_state("0")
    _configure_states(
        hass, {"sensor.pi_delta": source, "climate.dest": _make_state(20.3, 10)}
    )
    for _ in range(3):
        await coord._async_evaluate(bypass_rate_limit=True)
        assert not coord.demand_active
        assert coord.computed_setpoint == 10
    source.state = "0.0005"
    await coord._async_evaluate()
    assert not coord.demand_active
    source.state = "0.001"
    await coord._async_evaluate(bypass_rate_limit=True)
    assert coord.demand_active


@pytest.mark.asyncio
async def test_secondary_threshold_selects_demand_without_feeding_back_into_primary():
    primary = "sensor.primary"
    secondary = "sensor.secondary"
    coord, hass = _build_coordinator(
        source_entities=[],
        delta_source_entities=[primary, secondary],
        primary_source_entities=[primary],
        demand_activation_threshold=0.1,
        demand_deactivation_threshold=0.0,
    )
    coord.entry.options["secondary_demand_threshold"] = 0.7
    coord.async_apply_options()
    states = {"climate.dest": _make_state(20.0, 20.0)}
    _configure_states(hass, states)

    for p, s, expected, winner, primary_active in [
        ("0.5", "0.699", 0.5, primary, True),
        ("0.1", "0.7", 0.7, secondary, True),
        ("0", "0.9", 0.9, secondary, False),
        ("0", "0.699", 0.0, None, False),
        ("1.2", "0.9", 1.2, primary, True),
        ("unavailable", "0.7", 0.7, secondary, False),
        ("0.5", "unknown", 0.5, primary, True),
    ]:
        states[primary] = _delta_state(p)
        states[secondary] = _delta_state(s)
        await coord._async_evaluate()
        assert coord.selected_delta == expected
        assert coord.selected_source == winner
        assert coord.demand_active is bool(expected)
        assert coord.primary_demand_active is primary_active
        assert coord.raw_setpoint == (20 + expected if expected else coord.idle_temperature)
    assert coord.secondary_delta_max == 0

    coord.entry.options.pop("secondary_demand_threshold")
    coord.async_apply_options()
    states[secondary] = _delta_state("0.699")
    await coord._async_evaluate()
    assert coord.delta_max == coord.selected_delta == 0.699
    assert coord.selected_source == secondary


@pytest.mark.asyncio
async def test_secondary_climate_exact_threshold_survives_float_subtraction():
    coord, hass = _build_coordinator(
        source_entities=["climate.primary", "climate.secondary"],
        primary_source_entities=["climate.primary"],
    )
    coord.entry.options["secondary_demand_threshold"] = 0.7
    coord.async_apply_options()
    _configure_states(
        hass,
        {
            "climate.primary": _make_state(20.0, 20.0),
            "climate.secondary": _make_state(20.0, 20.7),
            "climate.dest": _make_state(20.0, 20.0),
        },
    )
    await coord._async_evaluate()
    assert coord.selected_source == "climate.secondary"
    assert coord.computed_setpoint == 20.7


# ---------------------------------------------------------------------------
# Leading source temperatures
# ---------------------------------------------------------------------------


def _row(
    current: float | None,
    target: float | None,
    *,
    status: str = "active",
) -> dict:
    raw = 0.0 if current is None or target is None else target - current
    return {
        "delta": max(raw, 0.0),
        "current": current,
        "target": target,
        "raw_delta": raw,
        "source_status": status,
    }


class TestSelectLeadingSource:
    """Pure selection logic."""

    def test_selected_source_wins(self):
        rows = {"a": _row(19.0, 20.0), "b": _row(15.0, 19.0)}
        assert select_leading_source("a", rows) == "a"

    def test_selected_delta_sensor_has_no_temperatures(self):
        rows = {"a": _row(19.0, 20.0), "sensor.delta": _row(None, None)}
        assert select_leading_source("sensor.delta", rows) is None

    def test_selected_source_missing_from_rows(self):
        assert select_leading_source("gone", {"a": _row(19.0, 20.0)}) is None

    def test_without_selection_highest_raw_delta_wins(self):
        rows = {"a": _row(22.0, 20.0), "b": _row(20.2, 20.0), "c": _row(25.0, 20.0)}
        assert select_leading_source(None, rows) == "b"

    def test_without_selection_ties_keep_configured_order(self):
        rows = {"a": _row(20.0, 20.0), "b": _row(21.0, 21.0)}
        assert select_leading_source(None, rows) == "a"

    @pytest.mark.parametrize("status", ["inactive_off", "unavailable", "invalid_delta"])
    def test_without_selection_ignores_unusable_rows(self, status):
        rows = {
            "bad": _row(20.0, 30.0, status=status),
            "ok": _row(25.0, 20.0),
        }
        assert select_leading_source(None, rows) == "ok"

    def test_without_selection_and_no_usable_rows(self):
        rows = {"bad": _row(None, None, status="unavailable")}
        assert select_leading_source(None, rows) is None
        assert select_leading_source(None, {}) is None


@pytest.mark.asyncio
async def test_leading_source_reports_real_temperatures_of_neediest_room():
    coord, hass = _build_coordinator(
        source_entities=["climate.room1", "climate.room2", "climate.room3"]
    )
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(19.0, 20.0),
            "climate.room2": _make_state(15.3, 19.0),
            "climate.room3": _make_state(21.0, 21.0),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    assert coord.selected_source == "climate.room2"
    assert coord.leading_source == "climate.room2"
    assert coord.leading_source_current == 15.3
    assert coord.leading_source_target == 19.0
    # Destination temperature plus the delta equals the leading room's target
    # when the destination mirrors the leading room's temperature.
    assert 15.3 + coord.selected_delta == pytest.approx(coord.leading_source_target)


@pytest.mark.asyncio
async def test_leading_source_without_demand_is_room_closest_to_needing_heat():
    coord, hass = _build_coordinator(
        source_entities=["climate.room1", "climate.room2"]
    )
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(22.0, 20.0),
            "climate.room2": _make_state(20.2, 20.0),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    assert coord.demand_active is False
    assert coord.selected_source is None
    assert coord.leading_source == "climate.room2"
    assert coord.leading_source_current == 20.2
    assert coord.leading_source_target == 20.0


@pytest.mark.asyncio
async def test_leading_source_below_activation_threshold_still_reports_room():
    coord, hass = _build_coordinator()
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(19.8, 20.0),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    assert coord.demand_active is False
    assert coord.leading_source == "climate.room1"
    assert coord.leading_source_current == 19.8
    assert coord.leading_source_target == 20.0


@pytest.mark.asyncio
async def test_leading_source_skips_off_unavailable_and_incomplete_rooms():
    coord, hass = _build_coordinator(
        source_entities=[
            "climate.off",
            "climate.gone",
            "climate.incomplete",
            "climate.ok",
        ]
    )
    _configure_states(
        hass,
        {
            "climate.off": _make_state(10.0, 30.0, state="off"),
            "climate.incomplete": _make_state(None, 25.0),
            "climate.ok": _make_state(21.0, 20.0),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    assert coord.leading_source == "climate.ok"
    assert coord.leading_source_current == 21.0


@pytest.mark.asyncio
async def test_leading_source_is_none_when_delta_sensor_drives_setpoint():
    coord, hass = _build_coordinator(delta_source_entities=["sensor.pi_delta"])
    _configure_states(
        hass,
        {
            "climate.room1": _make_state(19.9, 20.0),
            "sensor.pi_delta": _delta_state("0.8"),
            "climate.dest": _make_state(20.0, 5.0),
        },
    )
    await coord._async_evaluate()
    assert coord.selected_source == "sensor.pi_delta"
    assert coord.leading_source is None
    assert coord.leading_source_current is None
    assert coord.leading_source_target is None


@pytest.mark.asyncio
async def test_leading_source_is_none_without_usable_sources():
    coord, hass = _build_coordinator()
    _configure_states(hass, {"climate.dest": _make_state(20.0, 5.0)})
    await coord._async_evaluate()
    assert coord.leading_source is None
    assert coord.leading_source_current is None
    assert coord.leading_source_target is None


@pytest.mark.asyncio
async def test_leading_source_recovers_after_source_returns():
    coord, hass = _build_coordinator()
    states = {"climate.dest": _make_state(20.0, 5.0)}
    _configure_states(hass, states)
    await coord._async_evaluate()
    assert coord.leading_source is None
    states["climate.room1"] = _make_state(15.0, 19.0)
    await coord._async_evaluate()
    assert coord.leading_source == "climate.room1"
    assert (coord.leading_source_current, coord.leading_source_target) == (15.0, 19.0)
