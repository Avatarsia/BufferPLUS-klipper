"""PR #60 repro: silent idle-disable reachability on the published tree.

The feeder enters IDLE through startup and uses the SYNC/UNSYNC commands.
The fake enable handle records each motor_disable call.
"""
import pytest

from helpers import FakeGCmd, build_feeder, set_sensor_active
from klipper_extras import buffer_feeder

TICK = 0.02


def make(values, print_state, state=buffer_feeder.STATE_IDLE):
    cfg = {'idle_anchor_mode': 'silent',
           'auto_engage_on_boot': state == buffer_feeder.STATE_AUTO}
    cfg.update(values or {})
    printer, feeder = build_feeder(cfg, fire_connect=True,
                                   print_state=print_state, grace_done=False)
    for name in ('hall_overflow', 'hall_full', 'hall_empty'):
        set_sensor_active(feeder, name, False)
    set_sensor_active(feeder, 'entrance', True)
    feeder._end_startup_grace(printer.reactor.monotonic())
    assert feeder._state == state
    handle = feeder._stepper_enable
    return printer, feeder, handle


def run(printer, feeder, start, seconds, flushing):
    mq = printer.lookup_object('motion_queuing')
    t = start
    end = start + seconds
    while t < end:
        printer.reactor.now = t
        if flushing:
            # Toolhead keeps Klipper flushing (normal print motion).
            mq.trigger_flush(t, t + 0.1)
        feeder._main_tick(t)
        t = round(t + TICK, 6)
    return t


def sync_unsync(printer, feeder, t):
    mq = printer.lookup_object('motion_queuing')
    printer.reactor.now = t
    feeder.cmd_BUFFER_SYNC_TO_EXTRUDER(FakeGCmd())
    feeder.cmd_BUFFER_UNSYNC(FakeGCmd())
    # let any gap-reprime anchor finish step generation
    mq.last_step_gen_time = max(mq.last_step_gen_time, t + 5.0)


@pytest.mark.parametrize('print_state,flushing,hall_full,imd', [
    # Kernbehauptung PR #60: IDLE, Druck laeuft, Flush aktiv -> kein Disable
    ('printing', True, False, True),
    ('printing', True, False, False),
    # Kontrolle: Druck laeuft, Flush still (P7-78-Override) -> Disable
    ('printing', False, False, True),
    # Kontrolle: kein Druck -> Disable
    ('standby', True, False, True),
    # Nebenbefund: kein Druck, HALL2 aktiv, idle_motor_disable=False
    ('standby', False, True, False),
])
def test_idle_disable_after_sync_unsync(print_state, flushing, hall_full, imd):
    printer, feeder, handle = make({'idle_motor_disable': imd}, print_state)
    t = run(printer, feeder, 50.0, 1.0, True)  # at least one flush seen
    # IDLE initially: nothing enabled
    enabled_before = len(handle.enables)
    sync_unsync(printer, feeder, t)
    assert len(handle.enables) > enabled_before
    assert feeder._state == buffer_feeder.STATE_IDLE
    n_dis = len(handle.disables)
    if hall_full:
        set_sensor_active(feeder, 'hall_full', True)
    run(printer, feeder, t + TICK, 40.0, flushing)
    assert len(handle.disables) == n_dis + 1


def test_auto_during_print_stays_energized_by_design():
    printer, feeder, handle = make({'idle_motor_disable': True},
                                   'printing', state=buffer_feeder.STATE_AUTO)
    t = run(printer, feeder, 50.0, 1.0, True)
    feeder._enable_stepper()
    n_dis = len(handle.disables)
    set_sensor_active(feeder, 'hall_full', True)
    run(printer, feeder, t, 40.0, True)
    assert len(handle.disables) == n_dis
