"""Coverage for Python LOAD/BASELINE workflows and minimal lll.cfg parity."""
import configparser
from pathlib import Path

import pytest

from fakes_klipper import FakeConfig, FakeExtruder, FakePrinter
from helpers import FakeGCmd, build_feeder, set_sensor_active
from klipper_extras._buffer_config import BufferConfigValues


REPO_ROOT = Path(__file__).resolve().parents[1]


def _setup_load_feeder(temp=250., hall_full=False, hall_overflow=False, extruder_active='extruder'):
    printer = FakePrinter()
    ext0 = printer.lookup_object('extruder')
    ext0.heater.temperature = temp
    ext1 = FakeExtruder()
    ext1.get_name = lambda: 'extruder1'
    printer.objects['extruder1'] = ext1
    printer.lookup_object('toolhead').get_extruder = (
        lambda: ext0 if extruder_active == 'extruder' else ext1)
    _, feeder = build_feeder(printer=printer, state='IDLE', fire_connect=True)
    set_sensor_active(feeder, 'hall_empty', False)
    set_sensor_active(feeder, 'hall_full', hall_full)
    set_sensor_active(feeder, 'hall_overflow', hall_overflow)
    set_sensor_active(feeder, 'entrance', True)
    return printer, feeder


def test_python_load_filament_rejects_inactive_extruder_before_any_command():
    printer, feeder = _setup_load_feeder(temp=20., extruder_active='extruder1')
    with pytest.raises(RuntimeError, match='zuerst aktivieren'):
        feeder.cmd_BUFFER_LOAD_FILAMENT(FakeGCmd())
    assert not printer.lookup_object('gcode').scripts
    assert not feeder._macro_state_saved


def test_python_load_filament_conditional_heat_and_3_phase_sequence():
    printer, feeder = _setup_load_feeder(temp=100., hall_full=False, hall_overflow=False)
    feeder.cmd_BUFFER_LOAD_FILAMENT(FakeGCmd({'AUTO_HEAT_TARGET': 240., 'TEMP_WINDOW': 8.,
                                              'ALLOW_DISTANCE': 1}))
    scripts = [script for _, script in printer.lookup_object('gcode').scripts]
    assert any('SET_HEATER_TEMPERATURE HEATER=extruder TARGET=240' in s for s in scripts)
    assert any('TEMPERATURE_WAIT SENSOR=extruder MINIMUM=232' in s for s in scripts)
    idx_save = scripts.index('SAVE_GCODE_STATE NAME=buffer_feeder_op_mellow')
    idx_m83 = scripts.index('M83')
    idx_p1 = scripts.index('BUFFER_LOAD_PHASE1 BUFFER=mellow')
    idx_p3 = next(i for i, s in enumerate(scripts) if s.startswith('BUFFER_LOAD_PHASE3 BUFFER=mellow '))
    idx_sync = next(i for i, s in enumerate(scripts)
                    if s.startswith('BUFFER_LOAD_SYNCED BUFFER=mellow EXTRUDER=extruder '))
    idx_auto = scripts.index('BUFFER_AUTO_ON_IF_READY BUFFER=mellow')
    idx_restore = scripts.index('RESTORE_GCODE_STATE NAME=buffer_feeder_op_mellow MOVE=0')
    assert idx_save < idx_m83 < idx_p1 < idx_p3 < idx_sync < idx_auto < idx_restore
    assert not feeder._macro_state_saved


def test_python_load_filament_restores_gcode_state_on_mid_flow_failure(monkeypatch):
    printer, feeder = _setup_load_feeder(temp=250., hall_full=False)
    gcode = printer.lookup_object('gcode')
    seen = []
    boom = RuntimeError('phase3 aborted')

    def run(script):
        seen.append(script)
        if script.startswith('BUFFER_LOAD_PHASE3 '):
            raise boom

    monkeypatch.setattr(gcode, 'run_script_from_command', run)
    with pytest.raises(RuntimeError) as caught:
        feeder.cmd_BUFFER_LOAD_FILAMENT(FakeGCmd({'ALLOW_DISTANCE': 1}))
    assert caught.value is boom
    assert 'SAVE_GCODE_STATE NAME=buffer_feeder_op_mellow' in seen
    assert 'RESTORE_GCODE_STATE NAME=buffer_feeder_op_mellow MOVE=0' in seen
    assert not any(s.startswith('BUFFER_LOAD_SYNCED') for s in seen)
    assert not any(s.startswith('BUFFER_AUTO_ON') for s in seen)
    assert not feeder._macro_state_saved


def _setup_baseline_feeder(homed_axes='xyz'):
    printer, feeder = build_feeder(
        {'jam_action': 'PAUSE', 'hall3_demand_gain': 1.75,
         'buffer_debug_events': False, 'buffer_debug_metrics': True},
        state='IDLE', fire_connect=True)
    printer.lookup_object('toolhead').get_status = lambda et: {'homed_axes': homed_axes}
    return printer, feeder


@pytest.mark.parametrize('state', ['printing', 'paused'])
def test_baseline_refuses_live_job_before_any_command(state):
    printer, feeder = build_feeder(state='AUTO', print_state=state)
    with pytest.raises(RuntimeError, match='finish or cancel'):
        feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd())
    assert not printer.lookup_object('gcode').scripts


def test_generated_baseline_suite_runs_from_virtual_sd():
    printer, feeder = _setup_baseline_feeder()
    printer.objects['print_stats'].state = 'printing'
    printer.objects['virtual_sdcard'] = type('SD', (), {'is_cmd_from_sd': lambda self: True})()
    feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd({'DURATION': 1.}))
    assert any('MEASURE_END' in cmd for _, cmd in printer.lookup_object('gcode').scripts)


def test_python_baseline_run_executes_and_restores_settings():
    printer, feeder = _setup_baseline_feeder(homed_axes='')
    gcode = printer.lookup_object('gcode')
    # Mux registration includes BUFFER_RUN_BASELINE mapped to cmd_BUFFER_BASELINE_RUN.
    assert any(e['mux_value'] == 'mellow' for e in gcode.mux_commands['BUFFER_RUN_BASELINE'])

    feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd({
        'CASE_ID': 'c01', 'TEMP': 240., 'FLOW': 24., 'DURATION': 10.,
        'HALL3_DEMAND_GAIN': 2.0, 'SPEED': 55., 'TAIL_DURATION': 1.0,
    }))
    scripts = [script for _, script in gcode.scripts]
    assert 'SAVE_GCODE_STATE NAME=buffer_baseline_run' in scripts
    assert 'G28' in scripts
    assert 'M109 S240' in scripts
    assert any(s.startswith('BUFFER_BENCH_MODE BUFFER=mellow ENABLE=1 ') for s in scripts)
    assert 'BUFFER_SET BUFFER=mellow JAM_ACTION=NONE' in scripts
    assert 'BUFFER_SET BUFFER=mellow HALL3_DEMAND_GAIN=2.000' in scripts
    assert 'BUFFER_SET BUFFER=mellow SPEED=55.0' in scripts
    assert 'BUFFER_BENCHMARK_MARK BUFFER=mellow EVENT=MEASURE_START CASE_ID=c01' in scripts
    assert 'BUFFER_BENCHMARK_MARK BUFFER=mellow EVENT=MEASURE_END CASE_ID=c01' in scripts
    # Guaranteed restore tail
    assert scripts[-5:] == [
        'BUFFER_SET BUFFER=mellow JAM_ACTION=PAUSE',
        'BUFFER_SET BUFFER=mellow HALL3_DEMAND_GAIN=1.75',
        'BUFFER_SET BUFFER=mellow DEBUG_EVENTS=0 DEBUG_METRICS=1',
        'BUFFER_BENCH_MODE BUFFER=mellow ENABLE=0',
        'RESTORE_GCODE_STATE NAME=buffer_baseline_run',
    ]


def test_python_baseline_run_restores_all_flags_on_mid_run_failure(monkeypatch):
    printer, feeder = _setup_baseline_feeder(homed_axes='xyz')
    gcode = printer.lookup_object('gcode')
    seen = []
    boom = RuntimeError('extrusion interrupted')

    def run(script):
        seen.append(script)
        if script.startswith('G1 E'):
            raise boom

    monkeypatch.setattr(gcode, 'run_script_from_command', run)
    with pytest.raises(RuntimeError) as caught:
        feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd({'DURATION': 10., 'FLOW': 20.}))
    assert caught.value is boom
    assert 'G28' not in seen
    assert seen[-5:] == [
        'BUFFER_SET BUFFER=mellow JAM_ACTION=PAUSE',
        'BUFFER_SET BUFFER=mellow HALL3_DEMAND_GAIN=1.75',
        'BUFFER_SET BUFFER=mellow DEBUG_EVENTS=0 DEBUG_METRICS=1',
        'BUFFER_BENCH_MODE BUFFER=mellow ENABLE=0',
        'RESTORE_GCODE_STATE NAME=buffer_baseline_run',
    ]


@pytest.mark.parametrize('failure', [None, 'BUFFER_PREP_BASELINE', 'G1 E'])
def test_baseline_restores_runout_and_diameter(monkeypatch, failure):
    printer, feeder = _setup_baseline_feeder()
    feeder._print_running = True
    feeder.hall3_demand_gain = 1.23456
    original = feeder.filament_diameter
    area = feeder.velocity_tracker._cross_section
    gcode = printer.lookup_object('gcode')

    def dispatch(script):
        if script.startswith('BUFFER_SET '):
            feeder.cmd_BUFFER_SET(FakeGCmd(dict(pair.split('=', 1)
                                              for pair in script.split()[1:])))
        elif script.startswith('DISABLE_RUNOUT_SENSOR'):
            feeder.cmd_DISABLE_RUNOUT_SENSOR(FakeGCmd())
        elif script.startswith(('BUFFER_PREP_BASELINE', 'G1 E')):
            assert not feeder._print_running
            assert feeder.filament_diameter == 2.85
            assert feeder.hall3_demand_gain == 1.5
            if failure and script.startswith(failure):
                raise RuntimeError('bench interrupted')

    monkeypatch.setattr(gcode, 'run_script_from_command', dispatch)
    cmd = FakeGCmd({'FILAMENT_DIAMETER': 2.85, 'DEFAULT_FILAMENT_DIAMETER': 2.})
    if failure:
        with pytest.raises(RuntimeError, match='bench interrupted'):
            feeder.cmd_BUFFER_BASELINE_RUN(cmd)
    else:
        feeder.cmd_BUFFER_BASELINE_RUN(cmd)
    assert feeder._print_running
    assert feeder.jam_action == 'PAUSE'
    assert feeder.hall3_demand_gain == 1.23456
    assert feeder.filament_diameter == original
    assert feeder.velocity_tracker._cross_section == area


@pytest.mark.parametrize('state', ['AUTO', 'JAM', 'OVERFLOW'])
def test_failed_baseline_stops_auto_and_preserves_lockout(monkeypatch, state):
    printer, feeder = _setup_baseline_feeder()

    def dispatch(script):
        if script.startswith('BUFFER_AUTO_ON_IF_READY'):
            feeder._engage_auto()
        elif script.startswith('G1 E'):
            assert feeder._state == 'AUTO'
            feeder._state = state
            feeder._jam_active = state == 'JAM'
            raise RuntimeError('interrupted')

    monkeypatch.setattr(printer.lookup_object('gcode'), 'run_script_from_command', dispatch)
    with pytest.raises(RuntimeError, match='interrupted'):
        feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd())
    assert feeder._state == ('IDLE' if state == 'AUTO' else state)
    assert feeder._jam_active == (state == 'JAM')
    assert feeder._auto_off_by_user


def test_baseline_default_diameter_only_affects_calculation():
    printer, feeder = _setup_baseline_feeder()
    feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd({
        'DEFAULT_FILAMENT_DIAMETER': 2., 'DURATION': 1., 'FLOW': 3.14159265,
    }))
    scripts = [script for _, script in printer.lookup_object('gcode').scripts]
    assert 'G1 E1 F60' in scripts
    assert not any('FILAMENT_DIAMETER=' in script for script in scripts)


def test_python_baseline_run_rejects_mismatched_extruder_before_gcode():
    printer, feeder = _setup_baseline_feeder(homed_axes='xyz')
    ext1 = FakeExtruder()
    ext1.get_name = lambda: 'extruder1'
    printer.objects['extruder1'] = ext1
    printer.lookup_object('toolhead').get_extruder = lambda: ext1
    with pytest.raises(RuntimeError, match='zuerst aktivieren'):
        feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd())
    assert not printer.lookup_object('gcode').scripts


@pytest.mark.parametrize('bad_params', [{'FLOW': float('nan')}, {'TEMP': float('inf')}])
def test_python_baseline_run_rejects_non_finite_params_before_gcode(bad_params):
    printer, feeder = _setup_baseline_feeder(homed_axes='xyz')
    with pytest.raises(RuntimeError, match='finite'):
        feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd(bad_params))
    assert not printer.lookup_object('gcode').scripts


def test_python_baseline_run_m83_failure_still_restores_gcode_state(monkeypatch):
    printer, feeder = _setup_baseline_feeder(homed_axes='xyz')
    gcode = printer.lookup_object('gcode')
    seen = []
    boom = RuntimeError('M83 failed')

    def run(script):
        seen.append(script)
        if script == 'M83':
            raise boom

    monkeypatch.setattr(gcode, 'run_script_from_command', run)
    with pytest.raises(RuntimeError) as caught:
        feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd({'DURATION': 5., 'FLOW': 20.}))
    assert caught.value is boom
    assert 'SAVE_GCODE_STATE NAME=buffer_baseline_run' in seen
    assert 'RESTORE_GCODE_STATE NAME=buffer_baseline_run' in seen


def test_python_baseline_run_preserves_multiword_jam_action():
    printer, feeder = _setup_baseline_feeder(homed_axes='xyz')
    feeder.jam_action = 'M117 Buffer Jam'
    feeder.cmd_BUFFER_BASELINE_RUN(FakeGCmd({'DURATION': 5., 'FLOW': 20.}))
    assert feeder.jam_action == 'M117 Buffer Jam'


def test_legacy_overflow_prime_skip_does_not_arm_pending_stream():
    printer, feeder = build_feeder(
        {'use_flush_callback_bang_bang': False}, state='AUTO', fire_connect=True)
    for name in ('hall_overflow', 'hall_full', 'hall_empty'):
        set_sensor_active(feeder, name, False)
    set_sensor_active(feeder, 'entrance', True)
    feeder._needs_overflow_prime = True
    printer.lookup_object('toolhead').last_move_time = 100.0
    feeder._tick_auto_feed(0.0)
    assert feeder._needs_overflow_prime is False
    assert feeder._pending_remaining_mm == 0.0


def test_minimal_lll_cfg_effective_config_and_wrapper_macros():
    jinja2 = pytest.importorskip('jinja2')
    cfg = configparser.RawConfigParser()
    cfg.read(REPO_ROOT / 'lll.cfg', encoding='utf-8')
    assert cfg.has_section('include lll_macros.cfg')
    assert not any(name.startswith('gcode_macro ') for name in cfg.sections())
    cfg.read(REPO_ROOT / 'lll_macros.cfg', encoding='utf-8')
    section = dict(cfg['buffer_feeder mellow'])

    hardware_keys = {
        'step_pin', 'dir_pin', 'enable_pin', 'microsteps', 'gear_ratio', 'rotation_distance',
        'hall_empty_pin', 'hall_full_pin', 'hall_overflow_pin', 'entrance_pin',
        'feed_button_pin', 'retract_button_pin',
    }
    expected_overrides = {
        'feed_speed': 32.0,
        'grip_duration': 5.0,
        'load_slow_distance': 100.0,
        'max_feed_time': 180.0,
        'max_feed_distance': 4000.0,
        'lead_time': 0.12,
        'interrupt_chunk_mm': 3.0,
        'idle_anchor_mode': 'silent',
        'idle_motor_disable': True,
        'jam_supply_dwell_time': 240.0,
        'use_flush_callback_bang_bang': True,
        'flush_callback_chunk_mm': 45.0,
        'min_feed_floor': 10.0,
        'buffer_debug_metrics': True,
        'buffer_sensor_messages': False,
    }
    actual_override_keys = set(section) - hardware_keys
    assert actual_override_keys == set(expected_overrides)
    assert len(actual_override_keys) == 15

    parsed = BufferConfigValues.from_config(FakeConfig(values=section))
    for key, expected in expected_overrides.items():
        assert getattr(parsed, key) == expected

    # Python defaults remain effective for non-overridden fields.
    assert parsed.extruder_name == 'extruder'
    assert parsed.accel == 1000.0
    assert parsed.max_move_chunk_mm == 50.0
    assert parsed.hall3_demand_gain == 1.5
    assert parsed.jam_action == 'PAUSE'
    assert parsed.min_temp == 180.0

    # All 6 wrapper macros exist and route BUFFER=.
    macro_names = (
        '_SAVE_E_MODE', '_RESTORE_E_MODE', 'LOAD_FILAMENT',
        'UNLOAD_FILAMENT', 'CLEAR_JAM', 'BUFFER_BASELINE_RUN',
    )
    env = jinja2.Environment(variable_start_string='{', variable_end_string='}',
                             undefined=jinja2.StrictUndefined)
    baseline_vars = {
        'default_temp': 250, 'default_flow': 30, 'default_duration': 60,
        'default_x': 160, 'default_y': 160, 'default_z': 185,
        'default_chunk_e': 100, 'default_travel_f': 12000,
        'default_filament_diameter': 1.75, 'default_prep_chunk_mm': 5,
        'default_prep_speed': 15, 'default_prep_max_distance': 200,
        'default_prep_settle_ms': 150, 'default_tail_duration': 2.0,
    }
    printer_ctx = {
        'gcode_macro LOAD_FILAMENT': {'auto_heat_target': 250, 'temp_window': 5},
        'gcode_macro BUFFER_BASELINE_RUN': baseline_vars,
    }
    for name in macro_names:
        sec = 'gcode_macro ' + name
        assert sec in cfg, f'missing {sec} in lll_macros.cfg'
        rendered = env.from_string(cfg[sec]['gcode']).render(
            printer=printer_ctx, params={'BUFFER': 'second'}, rawparams='EXTRA=1')
        assert 'BUFFER=second' in rendered
        if name == 'LOAD_FILAMENT':
            assert 'ALLOW_DISTANCE=1' in rendered
        assert 'BUFFER=mellow' not in rendered
    baseline_rendered = env.from_string(cfg['gcode_macro BUFFER_BASELINE_RUN']['gcode']).render(
        printer=printer_ctx, params={'BUFFER': 'second'}, rawparams='FLOW=25')
    assert baseline_rendered.strip().startswith('BUFFER_RUN_BASELINE BUFFER=second ')
    assert 'Z=185' in baseline_rendered
    assert ' DEFAULT_FILAMENT_DIAMETER=1.75' in baseline_rendered
    assert baseline_rendered.strip().endswith('FLOW=25')
