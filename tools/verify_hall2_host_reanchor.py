#!/usr/bin/env python3
"""Verify host-side stop/restart accounting with stock Klipper C."""
import argparse
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from run_timing_regressions import PINNED_KLIPPER_COMMIT, check_klipper_source


def verify(ffi, lib, serialqueue, manager, trapq):
    frequency = 48e6
    step_distance = 0.002
    steppersync = lib.steppersyncmgr_alloc_steppersync(manager)
    lib.steppersync_setup_movequeue(steppersync, serialqueue, 1024)
    emitter = lib.steppersync_alloc_syncemitter(steppersync, b'hall2', 1)
    lib.steppersync_set_time(steppersync, 0., frequency)
    stepcompress = lib.syncemitter_get_stepcompress(emitter)
    lib.stepcompress_fill(stepcompress, 0, 1200, 1, 2)
    from klipper_extras._buffer_config import cartesian_stepper_args
    kinematics = lib.cartesian_stepper_alloc(*cartesian_stepper_args(ffi, lib))
    lib.itersolve_set_trapq(kinematics, trapq, step_distance)
    lib.syncemitter_set_stepper_kinematics(emitter, kinematics)

    def generate(until):
        assert lib.steppersyncmgr_gen_steps(manager, until, until, 0) == ffi.NULL

    def steps(at):
        return lib.stepcompress_find_past_position(stepcompress, round(at * frequency))

    def append_chunk(at, position):
        lib.trapq_append(trapq, at, 0.02, 0.13, 0.02, position, 0., 0.,
                         1., 0., 0., 0., 20., 1000.)

    def rebase_trapq(at):
        lib.trapq_set_position(trapq, at, 0., 0., 0.)
        lib.itersolve_set_position(kinematics, 0., 0., 0.)

    previous_steps = 0
    for cycle, trigger_offset in enumerate((0.025, 0.10, 0.17, 0.23)):
        start = 10. + cycle * 2.
        append_chunk(start, 0.)
        append_chunk(start + 0.17, 3.)
        generate(start + 0.29)
        trigger = start + trigger_offset
        # Inject the halted position the real MCU would report. The host
        # has already generated steps for part of the superseded trajectory.
        halted = steps(trigger)
        assert previous_steps < halted < steps(start + 0.29)

        rebase_trapq(trigger)
        assert lib.stepcompress_reset(stepcompress, 0) == 0
        anchor_clock = round((start + 0.30) * frequency)
        assert lib.stepcompress_set_last_position(stepcompress, anchor_clock, halted) == 0
        generate(start + 0.5)
        assert steps(start + 0.5) == halted

        append_chunk(start + 0.65, 0.)
        generate(start + 0.9)
        previous_steps = halted + 1500
        assert steps(start + 0.9) == previous_steps
        print(f'PASS host reanchor {cycle + 1}: halt={halted}, exactly 1500 new steps')
        rebase_trapq(start + 0.9)

    from klipper_extras._buffer_motion import MotionMixin

    feeder = SimpleNamespace(
        accel=1000., interrupt_chunk_mm=3., _commanded_pos=0.,
        trapq=trapq, trapq_append=lib.trapq_append)
    MotionMixin._append_refill_segments(feeder, 20., 18., 32., 0.032, 0.5305)
    generate(20.7)
    for segment in range(1, 6):
        boundary = 20. + (3. * segment / 32.) + 0.016
        assert steps(boundary) == previous_steps + 1500 * segment
    assert steps(20.7) == previous_steps + 9000
    print('PASS production high-flow trajectory: six 3 mm segments, 9000 steps')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--klipper-path', type=Path, required=True)
    args = parser.parse_args()
    klipper_path = args.klipper_path.resolve()
    check_klipper_source(klipper_path, PINNED_KLIPPER_COMMIT)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(klipper_path / 'klippy'))
    import chelper

    ffi, lib = chelper.get_ffi()
    fd = os.open(os.devnull, os.O_WRONLY)
    serialqueue = lib.serialqueue_alloc(fd, b'f', 0, b'h2')
    manager = lib.steppersyncmgr_alloc()
    trapq = lib.trapq_alloc()
    try:
        verify(ffi, lib, serialqueue, manager, trapq)
    finally:
        lib.serialqueue_exit(serialqueue)
        lib.serialqueue_free(serialqueue)
        lib.steppersyncmgr_free(manager)
        lib.trapq_free(trapq)
        os.close(fd)


if __name__ == '__main__':
    main()
