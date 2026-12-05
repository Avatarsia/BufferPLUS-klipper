from types import SimpleNamespace
import sys

import pytest

from helpers import build_feeder, set_sensor_active
from fakes_klipper import FakeConfig
from klipper_extras import buffer_feeder
from klipper_extras.buffer_auto_refill import AutoRefill


class Endstop:
    def __init__(self):
        self.triggered = False
        self.events = []

    def home_start(self, at, *sample_args):
        self.events.append(('arm', at))
        self.triggered = False
        return SimpleNamespace(test=lambda: self.triggered)

    def home_wait(self, at):
        self.events.append(('stop', at))
        return at if self.triggered else 0.


def test_local_endstop_reuses_the_same_sensor_with_physical_polarity(monkeypatch):
    board = object()
    stepper = SimpleNamespace(get_mcu=lambda: board)
    registered = []
    pin = SimpleNamespace(setup_pin=lambda kind, params: (
        registered.append((kind, params.copy())) or SimpleNamespace(
            get_mcu=lambda: board, add_stepper=registered.append)))
    pins = SimpleNamespace(parse_pin=lambda *args, **kwargs: {
        'chip': pin, 'invert': True, 'pullup': True, 'pin': 'PB3',
    })
    owner = SimpleNamespace(
        use_flush_callback_bang_bang=True, stepper=stepper,
        printer=SimpleNamespace(lookup_object=lambda name: pins))
    config = FakeConfig(values={
        'auto_refill_mcu_stop': True, 'auto_refill_jam_surplus_mm': 15.})
    monkeypatch.setitem(sys.modules, 'chelper', SimpleNamespace(
        get_ffi=lambda: (None, None)))

    assert AutoRefill.from_config(owner, config).jam_surplus == 15.
    assert registered[0][0] == 'endstop'
    assert registered[0][1]['pin'] == 'PB3'
    assert registered[0][1]['pullup'] is True
    assert registered[0][1]['invert'] is False
    assert registered[1] is stepper


@pytest.fixture
def refill(monkeypatch):
    _, feeder = build_feeder(
        {'use_flush_callback_bang_bang': True, 'feed_speed': 32.,
         'interrupt_chunk_mm': 9., 'min_feed_floor': 10.},
        fire_connect=True, state=buffer_feeder.STATE_AUTO, print_state='printing')
    for sensor in ('hall_full', 'hall_empty', 'hall_overflow'):
        set_sensor_active(feeder, sensor, False)
    set_sensor_active(feeder, 'entrance', True)
    monkeypatch.setattr(feeder, '_auto_submit_permission', lambda t: (True, 'printing'))
    demand = [12.7, 0.]
    monkeypatch.setattr(feeder, '_get_tracker_velocity', lambda: (True, demand[0]))
    monkeypatch.setattr(feeder.velocity_tracker, 'get_extruded_distance', lambda: demand[1])
    position = [0]
    monkeypatch.setattr(feeder.stepper, 'get_past_mcu_position', lambda t: position[0],
                        raising=False)
    monkeypatch.setattr(feeder.stepper, 'get_step_dist', lambda: 0.002, raising=False)
    endstop = Endstop()
    trimmed = []
    feeder.auto_refill = AutoRefill(feeder, endstop, trimmed.append, 15.)
    return feeder, endstop, demand, position, trimmed


def test_armed_refill_streams_through_hall3_release_and_stops_at_hall2(refill):
    feeder, endstop, _, _, trimmed = refill
    cycle = feeder.auto_refill
    queue = feeder.motion_queuing
    set_sensor_active(feeder, 'hall_empty', True)
    feeder.reactor.now = 10.
    cycle.tick(10.)
    queue.trigger_flush(10., 10.)
    first_count = len(queue.append_calls)
    assert first_count == 3
    assert feeder._current_move['distance'] == 9.
    assert queue.append_calls[0][1] > endstop.events[0][1]

    set_sensor_active(feeder, 'hall_empty', False)
    feeder.reactor.now = 10.5
    queue.trigger_flush(10.5, 10.65)
    assert len(queue.append_calls) == 2 * first_count
    assert feeder._commanded_pos == 18.

    endstop.triggered = True
    set_sensor_active(feeder, 'hall_full', True)
    queue.trigger_flush(10.55, 10.7)
    assert len(queue.append_calls) == 2 * first_count
    cycle.tick(10.55)
    assert trimmed
    assert endstop.events[-1][0] == 'stop'
    assert feeder._commanded_pos == 0.
    assert not cycle.owns_motion


def test_high_flow_batch_keeps_velocity_between_three_mm_segments(refill):
    feeder, _, demand, _, _ = refill
    demand[0] = 29.1
    set_sensor_active(feeder, 'hall_empty', True)
    feeder.reactor.now = 10.
    feeder.auto_refill.tick(10.)
    feeder.motion_queuing.trigger_flush(10., 10.)
    moves = feeder.motion_queuing.append_calls
    assert [move[5] for move in moves] == pytest.approx([0., 3., 6., 9., 12., 15.])
    assert [move[11] for move in moves] == pytest.approx([0., 32., 32., 32., 32., 32.])
    for previous, following in zip(moves, moves[1:]):
        assert previous[1] + sum(previous[2:5]) == pytest.approx(following[1])
    assert 18. / sum(sum(move[2:5]) for move in moves) > demand[0]
    first_end = feeder._current_move['end_time']
    feeder.reactor.now = first_end - 0.55
    feeder.motion_queuing.trigger_flush(first_end - 0.55, first_end - 0.30)
    assert len(moves) == 12
    assert moves[6][1] == pytest.approx(first_end)


def test_sensor_report_without_mcu_trigger_fails_closed(refill, monkeypatch):
    feeder, endstop, _, _, _ = refill
    cycle = feeder.auto_refill
    faults = []
    monkeypatch.setattr(feeder, '_trigger_jam', lambda kind, msg: faults.append(kind))
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(10.)
    set_sensor_active(feeder, 'hall_full', True)
    cycle.tick(10.5)
    assert endstop.events[-1][0] == 'stop'
    assert faults == ['HALL2_STOP']
    assert cycle.target_speed() == 0.
    assert cycle.owns_motion


def test_pause_blocks_submits_and_new_cycle_rearms_after_resume(refill):
    feeder, endstop, _, _, _ = refill
    cycle = feeder.auto_refill
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(10.)
    feeder._bang_bang_suspended = True
    assert cycle.target_speed() == 0.
    cycle.tick(11.)
    assert not cycle.owns_motion
    feeder._bang_bang_suspended = False
    cycle.tick(12.)
    assert cycle.target_speed() > 0.
    assert [operation for operation, _ in endstop.events] == ['arm', 'stop', 'arm']


def test_print_end_disarms_before_attempting_park(refill, monkeypatch):
    feeder, endstop, _, _, _ = refill
    cycle = feeder.auto_refill
    feeder.park_full_on_print_end = True
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(10.)
    set_sensor_active(feeder, 'hall_empty', False)
    monkeypatch.setattr(feeder, '_auto_submit_permission', lambda t: (False, 'inactive'))
    monkeypatch.setattr(feeder, '_get_print_stats_state', lambda t: 'complete')
    feeder.reactor.now = 11.
    feeder._maybe_park_full_on_print_end(11., 'complete')
    assert not feeder._park_full_attempted

    cycle.tick(11.)
    assert not cycle.owns_motion
    assert feeder._park_full_attempted
    assert endstop.events[-1][0] == 'stop'


def test_native_stop_waits_for_fresh_hall3_after_hall2(refill):
    feeder, endstop, _, _, _ = refill
    cycle = feeder.auto_refill
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(10.)
    endstop.triggered = True
    cycle.tick(11.)
    cycle.tick(12.)
    assert not cycle.owns_motion
    set_sensor_active(feeder, 'hall_empty', False)
    cycle.tick(13.)
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(14.)
    assert cycle.owns_motion


def test_hall3_edge_during_native_stop_cleanup_is_kept(refill, monkeypatch):
    feeder, endstop, _, _, _ = refill
    cycle = feeder.auto_refill
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(10.)
    set_sensor_active(feeder, 'hall_empty', False)
    endstop.triggered = True

    def finish(at):
        set_sensor_active(feeder, 'hall_empty', True)
        feeder._pin_change_time['hall_empty'] = at + 0.1
        return at

    monkeypatch.setattr(endstop, 'home_wait', finish)
    cycle.tick(11.)
    cycle.tick(12.)
    assert cycle.owns_motion


def test_global_motor_disable_requires_new_demand_before_rearming(refill):
    feeder, _, _, _, _ = refill
    cycle = feeder.auto_refill
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(10.)
    feeder._global_disable_in_progress = True
    feeder._halt_motion()
    feeder._global_disable_in_progress = False
    cycle.tick(11.)
    cycle.tick(12.)
    assert not cycle.owns_motion
    set_sensor_active(feeder, 'hall_empty', False)
    cycle.tick(13.)
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(14.)
    assert cycle.owns_motion


def test_refill_distributes_faults_by_available_surplus(refill, monkeypatch):
    feeder, _, demand, position, _ = refill
    cycle = feeder.auto_refill
    faults = []
    monkeypatch.setattr(feeder, '_trigger_jam', lambda kind, msg: faults.append(kind))
    set_sensor_active(feeder, 'hall_empty', True)
    cycle.tick(10.)
    demand[1] = 100.
    position[0] = 49000
    cycle.check_jam(10. + feeder.jam_supply_dwell_time)
    assert faults == []
    assert any('Foerderreserve' in message
               for message in feeder.printer.lookup_object('gcode').info_messages)
    position[0] = 60000
    cycle.check_jam(11. + feeder.jam_supply_dwell_time)
    assert faults == ['SUPPLY']
