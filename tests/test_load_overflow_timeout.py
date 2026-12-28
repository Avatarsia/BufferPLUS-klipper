"""Bound each continuous HALL1 pause without limiting valid recovery cycles."""
import pytest

from helpers import FakeGCmd, build_feeder, set_sensor_active


def setup_feeder():
    printer, feeder = build_feeder(state='IDLE', fire_connect=True)
    for pin in ('hall_empty', 'hall_full', 'hall_overflow', 'entrance'):
        set_sensor_active(feeder, pin, False)
    return printer, feeder


@pytest.mark.parametrize('abort', ['timeout', 'reactor error'])
def test_aborted_phase_never_resumes_when_hall1_clears(monkeypatch, abort):
    printer, feeder = setup_feeder()
    reactor = printer.reactor
    original = reactor.pause

    def pause(until):
        assert until < 32
        original(until)
        if not feeder.hall_overflow:
            set_sensor_active(feeder, 'hall_overflow', True)
            feeder._enter_overflow()
            assert feeder._overflow_resume_mm > 0
            if abort != 'timeout':
                raise RuntimeError(abort)

    monkeypatch.setattr(reactor, 'pause', pause)
    message = 'HALL1 active for 30' if abort == 'timeout' else abort
    with pytest.raises(RuntimeError, match=message):
        feeder.cmd_BUFFER_LOAD_PHASE1(FakeGCmd({'DISTANCE': 100}))
    if abort == 'timeout':
        assert 30 <= reactor.now < 31
    assert feeder._state == 'OVERFLOW'
    assert feeder._pending_remaining_mm == feeder._overflow_resume_mm == 0
    assert feeder._overflow_interrupted_state is None
    queued = len(feeder.motion_queuing.append_calls)
    set_sensor_active(feeder, 'hall_overflow', False)
    feeder._exit_overflow()
    assert len(feeder.motion_queuing.append_calls) == queued
    assert feeder._state == 'IDLE'


def test_repeated_hall1_pauses_resume_only_remaining_distance(monkeypatch):
    printer, feeder = setup_feeder()
    reactor = printer.reactor
    original = reactor.pause
    resumed = []

    def pause(until):
        assert until < 50
        original(until)
        if len(resumed) >= 3:
            return
        if not feeder.hall_overflow:
            set_sensor_active(feeder, 'hall_overflow', True)
            feeder._enter_overflow()
            reactor.now += 12.
        elif not feeder._move_in_flight():
            resumed.append(feeder._overflow_resume_mm)
            set_sensor_active(feeder, 'hall_overflow', False)
            feeder._exit_overflow()

    monkeypatch.setattr(reactor, 'pause', pause)
    chunk = feeder.max_move_chunk_mm
    feeder.cmd_BUFFER_LOAD_PHASE1(FakeGCmd({'DISTANCE': 4 * chunk}))
    assert resumed == pytest.approx([3 * chunk, 2 * chunk, chunk])
    assert reactor.now > 36
    assert feeder._state == 'IDLE'


@pytest.mark.parametrize('state,sync,allow,reason', [
    ('IDLE', None, 0, 'load_endstop_sensor'),
    ('JAM', None, 1, 'JAM active'),
    ('INIT', None, 1, 'wrong state'),
    ('IDLE', 'extruder', 1, 'BUFFER_UNSYNC'),
])
def test_reject_unsafe_distance_load_before_heat(state, sync, allow, reason):
    printer, feeder = setup_feeder()
    printer.lookup_object('extruder').heater.temperature = 20.
    feeder._state = state
    feeder._stepper_synced_to = sync
    with pytest.raises(RuntimeError, match=reason):
        feeder.cmd_BUFFER_LOAD_FILAMENT(FakeGCmd({'ALLOW_DISTANCE': allow}))
    assert not printer.lookup_object('gcode').scripts
