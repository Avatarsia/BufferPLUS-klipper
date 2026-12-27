"""PR #60 edge checks: step-gen pitfall and move mode."""
from helpers import FakeGCmd
from test_pr60_repro import TICK, make, run


def test_disable_waits_for_step_generation_during_print():
    printer, feeder, handle = make({'idle_motor_disable': True}, 'printing')
    mq = printer.lookup_object('motion_queuing')
    t = run(printer, feeder, 50.0, 1.0, True)
    printer.reactor.now = t
    feeder.cmd_BUFFER_SYNC_TO_EXTRUDER(FakeGCmd())
    feeder.cmd_BUFFER_UNSYNC(FakeGCmd())
    # own buffer move (regular submit) in IDLE
    feeder._submit_move(0.5, 5.0)
    move = feeder._current_move
    assert move is not None
    end = move['end_time']
    # step generation stalls behind the move end while MCU time runs on
    mq.last_step_gen_time = end - 0.05
    n_dis = len(handle.disables)
    tt = t
    while tt < end + 30.0:
        printer.reactor.now = tt
        # Klipper keeps calling the flush callback (toolhead print
        # motion), but the buffer's generator cursor stays behind.
        feeder._on_mcu_flush(tt, tt)
        mq.last_step_gen_time = end - 0.05
        feeder._main_tick(tt)
        tt = round(tt + TICK, 6)
    premature = len(handle.disables) - n_dis
    # now complete generation
    mq.last_step_gen_time = end + 1.0
    for _ in range(5):
        printer.reactor.now = tt
        feeder._on_mcu_flush(tt, tt)
        feeder._main_tick(tt)
        tt = round(tt + TICK, 6)
    final = len(handle.disables) - n_dis
    assert premature == 0, 'motor_disable before step generation finished'
    assert final >= 1, 'deferred disable never fired after generation'


def test_move_mode_idle_during_print():
    printer, feeder, handle = make({'idle_anchor_mode': 'move',
                                    'idle_motor_disable': True}, 'printing')
    mq = printer.lookup_object('motion_queuing')
    t = run(printer, feeder, 50.0, 1.0, True)
    printer.reactor.now = t
    feeder.cmd_BUFFER_SYNC_TO_EXTRUDER(FakeGCmd())
    feeder.cmd_BUFFER_UNSYNC(FakeGCmd())
    mq.last_step_gen_time = max(mq.last_step_gen_time, t + 5.0)
    n_dis = len(handle.disables)
    run(printer, feeder, t + TICK, 40.0, True)
    assert len(handle.disables) == n_dis
