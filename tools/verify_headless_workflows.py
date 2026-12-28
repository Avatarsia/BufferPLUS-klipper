"""Headless Klippy regression for #29, #46, #72, #73. Linux, no printer access.

Use a clean Klipper checkout (tested with ce7002bedf37), GCC and a venv
with scripts/klippy-requirements.txt. In that checkout, build with:
    cp test/configs/linuxprocess.config .config
    make olddefconfig && make -j4
Then from this project, run:
    python tools/verify_headless_workflows.py /path/to/klipper

Two file-output MCUs, real macros, reactor, motion queues and C stepcompress.
Inject raw pin callbacks and run a Virtual SD print. Advance time during reactor
sleep, and use stock live flush handling instead of file-output fast-forward.
No serial transport, button packet decode, TMC, thermal or MCU timing model.
"""
import argparse
import hashlib
import logging
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def load_config(config):
    printer = config.get_printer()
    if not printer.get_start_args().get('debugoutput'):
        raise config.error("Test fixture requires file output")
    gcode = printer.lookup_object('gcode')
    gcode.register_mux_command('TEST_BUFFER', 'BUFFER', 'mellow',
                               lambda cmd: exercise(printer, gcode))
    return object()


def exercise(printer, gcode):
    reactor = printer.get_reactor()
    feeder = printer.lookup_object('buffer_feeder mellow')
    mq = printer.lookup_object('motion_queuing')
    start = reactor.monotonic()
    now = [start]
    reactor.monotonic = lambda: now[0]
    poll = reactor._check_fd_activity

    def advance(timeout):
        now[0] += max(.0001, timeout)
        return poll(0.)

    reactor._check_fd_activity = advance
    for _, mcu in printer.lookup_objects(module='mcu'):
        mcu.estimated_print_time = lambda et: et - start
    mq.can_pause = printer.lookup_object('toolhead').can_pause = True
    mq.flush_timer.callback = mq._flush_handler

    def wait(seconds):
        reactor.pause(now[0] + seconds)
        assert not printer.is_shutdown()

    def pin(name, active):
        feeder.sensors.on_pin_raw_change(
            now[0], name, active != feeder.sensors._pin_polarity_flip[name])

    def after(seconds, name, active):
        reactor.register_callback(lambda et: pin(name, active), now[0] + seconds)

    for name in ('hall_empty', 'hall_full', 'hall_overflow'):
        pin(name, False)
    wait(3.)
    assert feeder._startup_grace_done and feeder._state == 'IDLE'
    logging.info('PASS startup')
    pin('entrance', True)
    for _ in range(60):
        wait(.05)
        if feeder._grip_follow_active:
            break
    for _ in range(3):
        assert feeder._grip_follow_active and feeder._pending_remaining_mm > 0
        pin('hall_overflow', True)
        wait(.18)
        assert feeder._state == 'OVERFLOW' and feeder._overflow_resume_mm > 0
        pin('hall_overflow', False)
        for _ in range(60):
            wait(.05)
            if feeder._grip_follow_active and feeder._stepcompress_primed:
                break
        assert feeder._grip_follow_active and feeder._stepcompress_primed
    wait(25.)
    assert feeder._state == 'IDLE'
    logging.info('PASS grip')
    run = gcode.run_script_from_command
    for i in range(3):
        after(.2 + i * .45, 'hall_overflow', True)
        after(.4 + i * .45, 'hall_overflow', False)
    after(7., 'hall_full', True)
    run('LOAD_FILAMENT')
    assert feeder._stepper_synced_to is None and feeder.hall_full
    assert not feeder._macro_state_saved and feeder._state == 'AUTO'
    logging.info('PASS load')
    pin('hall_full', False)
    after(2., 'entrance', False)
    run('UNLOAD_FILAMENT TIP_CYCLES=1 SYNC_DIST=10 TIP_FINAL_RETRACT=5')
    assert feeder._stepper_synced_to is None and not feeder.entrance_detected
    assert not feeder._macro_state_saved and feeder._state == 'IDLE'
    logging.info('PASS unload')
    # Separate console commands release the mutex between UNLOAD and PRINT.
    # Otherwise idle_timeout can treat both as one continuous Printing event.
    mutex = gcode.get_mutex()
    mutex.unlock()
    try:
        timeout = printer.lookup_object('idle_timeout')
        for _ in range(100):
            wait(.05)
            if timeout.state == 'Ready':
                break
        assert timeout.state == 'Ready', timeout.state
    finally:
        mutex.lock()
    run('BUFFER_AUTO_ON BUFFER=mellow')
    pin('entrance', True)
    wait(.5)
    stats = printer.lookup_object('print_stats')
    before_print = feeder.stepper.get_past_mcu_position(now[0] - start)
    run('SDCARD_PRINT_FILE FILENAME=sample.gcode')
    # The SD worker and idle_timeout need the same command mutex as TEST_BUFFER.
    mutex.unlock()
    try:
        for _ in range(500):
            wait(.02)
            if stats.state == 'printing':
                break
        assert stats.state == 'printing'
        pin('hall_empty', True)
        after(2., 'hall_empty', False)
        # Virtual SD announces "printing" before lookahead has flushed the
        # first G1. Require actual steps while printing, even on a slow start.
        for _ in range(160):
            wait(.05)
            assert stats.state == 'printing'
            during_print = feeder.stepper.get_past_mcu_position(now[0] - start)
            if during_print > before_print:
                break
        assert during_print > before_print, (before_print, during_print, feeder._state)
        logging.info('PASS print feed: %d -> %d', before_print, during_print)
        for _ in range(400):
            wait(.05)
            if feeder._park_full_attempted:
                break
        assert stats.state == 'complete' and feeder._park_full_attempted
        logging.info('PASS print end')
        idle(feeder, wait, pin)
    finally:
        mutex.lock()
    pin('hall_full', False)
    wait(.2)
    before = feeder.stepper.get_past_mcu_position(now[0] - start)
    run('BUFFER_LOAD_PHASE1 BUFFER=mellow DISTANCE=5 SPEED=20')
    wait(1.)
    steps = feeder.stepper.get_past_mcu_position(now[0] - start) - before
    assert abs(steps * feeder.stepper.get_step_dist() - 5.) < .01, steps
    logging.info('PASS wake after 2h: %d steps', steps)
    logging.info('PASS complete')


def idle(feeder, wait, pin):
    pin('hall_full', True)
    wait(5.)
    assert not feeder._park_full_active
    position = feeder._commanded_pos
    end = feeder._last_move_end_time
    for seconds in (300, 6900):
        wait(seconds)
        assert feeder._commanded_pos == position and not feeder._jam_active
        assert feeder._last_move_end_time == end
        assert not feeder._stepper_enable.is_motor_enabled()
        assert feeder._silent_idle_disabled
        logging.info('PASS idle +%s', seconds)


BASE = """[mcu]
serial: /dev/null
[mcu LLL_PLUS]
serial: /dev/null
[printer]
kinematics: none
max_velocity: 300
max_accel: 3000
[extruder]
step_pin: gpio0
dir_pin: gpio1
microsteps: 16
rotation_distance: 32
nozzle_diameter: 0.4
filament_diameter: 1.75
max_extrude_only_distance: 400
heater_pin: gpio2
sensor_type: Generic 3950
sensor_pin: analog0
control: watermark
min_temp: 0
max_temp: 300
[pause_resume]
[respond]
[virtual_sdcard]
path: .
[test_buffer]
"""


def verify_packets(root, dictionary):
    sys.path.insert(0, str(root / 'klippy'))
    import msgproto
    parser = msgproto.MessageParser()
    parser.process_identify(dictionary.read_bytes(), decompress=False)
    data = (root / 'output-LLL_PLUS').read_bytes()
    steps = 0
    while data:
        size = parser.check_packet(data)
        assert size > 0, 'Invalid MCU packet'
        steps += sum(line.startswith('queue_step ') for line in parser.dump(data[:size]))
        data = data[size:]
    assert steps > 0
    print(f'PASS LLL_PLUS: {steps} queue_step commands')


def main():
    if not __debug__:
        raise SystemExit('Run without -O: assertions are required')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('klipper', type=Path)
    src = parser.parse_args().klipper.resolve()
    repo = Path(__file__).resolve().parents[1]
    dictionary = src / 'out/klipper.dict'
    print('dictionary sha256', hashlib.sha256(dictionary.read_bytes()).hexdigest())
    digest = hashlib.sha256()
    configs = [repo / 'lll.cfg', repo / 'lll_macros.cfg']
    for path in sorted((repo / 'klipper_extras').glob('*buffer*.py')) + configs:
        digest.update(path.name.encode() + b'\0' + path.read_bytes())
    print('plugin and config sha256', digest.hexdigest())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(src / 'klippy', root / 'klippy',
                        ignore=shutil.ignore_patterns('__pycache__', 'c_helper.so',
                                                      'buffer_feeder.py', '_buffer_*.py'))
        extras = root / 'klippy/extras'
        shutil.copy(__file__, extras / 'test_buffer.py')
        (extras / 'buffer_feeder.py').symlink_to(repo / 'klipper_extras/buffer_feeder.py')
        template = (repo / 'lll.cfg').read_text()
        cfg = template[template.index('[buffer_feeder mellow]'):template.index('[tmc2208')]
        cfg = re.sub(r'LLL_PLUS:P([A-C])(\d+)', lambda m: 'LLL_PLUS:gpio%d' % (
            16 * (ord(m[1]) - ord('A')) + int(m[2])), cfg)
        cfg = re.sub(r'(?m)^grip_duration: .*$', 'grip_duration: 0.3', cfg)
        cfg += 'grip_follow_distance: 150\nload_fast_distance: 300\nmax_move_chunk_mm: 6\n'
        cfg += template[template.index('[include lll_macros.cfg]'):]
        (root / 'lll_macros.cfg').symlink_to(repo / 'lll_macros.cfg')
        (root / 'lll.cfg').write_text(cfg)
        (root / 'printer.cfg').write_text(BASE + '[include lll.cfg]\n')
        # Park-fill is intentionally skipped if a feed is still in flight
        # at print end. Give the last AUTO chunk time to drain. End the SD
        # file with queued dwell time so print_stats reaches "complete"
        # before idle_timeout:ready. A trailing M400 can reverse that order.
        (root / 'sample.gcode').write_text('M83\n' + 'G1 E3 F900\n' * 30
                                           + 'G4 P5000\n')
        (root / 'input').write_text('TEST_BUFFER BUFFER=mellow\n')
        proc = subprocess.run([
            sys.executable, '-B', 'klippy/klippy.py', 'printer.cfg', '-i', 'input',
            '-o', 'output', '-d', str(dictionary), '-d', 'LLL_PLUS=' + str(dictionary)],
            cwd=root, capture_output=True, timeout=90, text=True)
        log = proc.stderr + proc.stdout
        if proc.returncode or 'PASS complete' not in log or re.search(
                r'Traceback|Invalid sequence|Exception in|Shutdown|Timer too close'
                r'|ERROR:|Unknown command', log):
            print('\n'.join(line for line in log.splitlines()
                            if 'buffer_metrics:' not in line)[-8000:])
            raise SystemExit(1)
        verify_packets(root, dictionary)
        for state in ('INITIAL_GRIP', 'LOAD_PHASE_1'):
            resumes = re.findall(
                rf'{state} -> OVERFLOW.*?OVERFLOW -> IDLE.*?IDLE -> {state}'
                r'.*?stepcompress re-primed via flush_step_generation', log, re.S)
            if len(resumes) != 3:
                raise SystemExit(f'{state}: expected 3 reprimes, saw {len(resumes)}')
            print(f'PASS {state}: {len(resumes)} overflow resumes with reprime')
        for line in log.splitlines():
            if 'PASS ' in line:
                print(line)


if __name__ == '__main__':
    try:
        main()
    except subprocess.TimeoutExpired as exc:
        print((exc.stderr or b'')[-2200:].decode())
        raise SystemExit(1)
