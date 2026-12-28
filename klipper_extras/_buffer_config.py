"""Constants, value types, config parsing, runtime tuning and runtime defaults.

Private module (leading underscore) so Klipper's load_config_prefix discovery
skips it -- only buffer_feeder itself is a config entry-point.
"""
from dataclasses import dataclass
from enum import Enum
from types import SimpleNamespace

STATE_INIT, STATE_IDLE, STATE_INITIAL_GRIP = "INIT", "IDLE", "INITIAL_GRIP"
STATE_AUTO, STATE_MANUAL_FEED, STATE_MANUAL_RETRACT = "AUTO", "MANUAL_FEED", "MANUAL_RETRACT"
STATE_LOADING_PULL, STATE_LOADING_PUSH = "LOAD_PHASE_1", "LOAD_PHASE_3"
STATE_UNLOADING, STATE_OVERFLOW = "UNLOAD_PHASE_3", "OVERFLOW"
STATE_RUNOUT, STATE_JAM = "RUNOUT", "JAM"
# LOAD/UNLOAD is active -- override commands must refuse.
BUSY_PHASE_STATES = {STATE_INITIAL_GRIP, STATE_LOADING_PULL, STATE_LOADING_PUSH, STATE_UNLOADING}
# States where the main_tick chunk pump may run. STATE_LOADING_PUSH is excluded on
# purpose: _load_phase3_tick owns submission there (HALL1 hold, MAX_DISTANCE count).
CONTINUOUS_FEED_STATES = {STATE_AUTO, STATE_MANUAL_FEED, STATE_MANUAL_RETRACT, STATE_INITIAL_GRIP}
JAM_WATCH_STATES = {STATE_AUTO, STATE_LOADING_PUSH}

MAIN_TICK_INTERVAL = 0.02   # 50 Hz sensor polling / bang-bang
JAM_TICK_INTERVAL = 1.0     # 1 Hz
STABLE_DROP_GRACE = 0.5     # s of sensor flicker tolerated by Phase 3 stable tracking
ANCHOR_NUDGE_MM = 0.05      # stepcompress cursor refresh step
REPRIME_GAP_S = 5.0         # idle gap that requires an anchor before submitting
MAX_T0_LOOKAHEAD_S = 2.0    # submits further beyond mcu_now are dropped as stale
CLICK_SINGLE, CLICK_DOUBLE, CLICK_TRIPLE = 1, 2, 3
BUTTON_FEED, BUTTON_RETRACT = "feed", "retract"


def cartesian_stepper_args(ffi, lib):
    """Klipper f7e0207c replaced the axis character with a direction vector."""
    args = ffi.typeof(lib.cartesian_stepper_alloc).args
    if len(args) == 1:
        return (b'x',)
    if len(args) == 3:
        return (1., 0., 0.)
    raise ValueError("Unsupported Klipper cartesian_stepper_alloc signature: %s" % (args,))


class Hall1Context(Enum):
    SENSOR_CALLBACK = "sensor_callback"
    MAIN_TICK = "main_tick"
    SUBMIT_MOVE = "submit_move"
    AUTO_ON = "auto_on"
    PHASE3_ENTRY = "phase3_entry"

    @classmethod
    def coerce(cls, value):
        if isinstance(value, cls):
            return value
        try:
            return cls(value)
        except ValueError:
            raise ValueError("Unknown HALL1 context: %s" % (value,))


class SubmitResult(Enum):
    QUEUED = 'queued'
    SKIPPED = 'skipped'


@dataclass(frozen=True)
class CleanupOptions:
    label: str
    full: bool = False
    sticky_auto_off: bool = False
    preserve_lockout: bool = False
    set_halt_requested: bool = True


@dataclass(frozen=True)
class TuningParameter:
    gcode_key: str
    attribute: str
    config_default: object
    bounds: tuple = (("above", 0.0),)
    kind: str = "float"
    unit: str = ""
    status_key: str = None
    precision: int = 3
    audit_gap: str = " "
    dump_width: int = 24

    def read_config(self, config):
        # Config booleans accept words; runtime flags accept only 0/1.
        if self.kind == "bool":
            return config.getboolean(self.attribute, self.config_default)
        if self.kind == "string":
            return config.get(self.attribute, self.config_default).strip()
        return config.getfloat(self.attribute, self.config_default, **dict(self.bounds))

    def read_runtime(self, gcmd):
        if self.kind == "string":
            return gcmd.get(self.gcode_key, None)
        parser = gcmd.get_int if self.kind == "bool" else gcmd.get_float
        return parser(self.gcode_key, None, **dict(self.bounds))

    def value_format(self):
        return {"bool": "%s", "string": "%r"}.get(self.kind, "%%.%df" % self.precision)

    def suffix(self):
        return " " + self.unit if self.unit else ""

    def audit(self, old, new):
        fmt = self.value_format()
        template = "BUFFER_SET: " + self.attribute + self.audit_gap + fmt + " -> " + fmt
        return (template + self.suffix()) % (old, new)

    def current_value(self, owner):
        template = "  " + self.attribute.ljust(self.dump_width) + "= " + self.value_format()
        return (template + self.suffix()) % getattr(owner, self.attribute)


_P, _GAP = TuningParameter, "  "
_ZERO, _GAIN, _FLAG = (("minval", 0.0),), (("minval", 1.0),), (("minval", 0), ("maxval", 1))


def _flag(key, attribute, default, gap=" "):
    return _P(key, attribute, default, _FLAG, "bool", status_key=attribute, audit_gap=gap)


def _live(key, attribute, default, unit="mm"):
    return _P(key, attribute, default, unit=unit, status_key=attribute, audit_gap=_GAP)


# Historical BUFFER_SET parser/dump order. Config fallbacks, not the lll.cfg profile.
TUNING_PARAMETERS = (
    _live("CHUNK_MM", "flush_callback_chunk_mm", 15.0),
    _live("SPEED", "feed_speed", 30.0, "mm/s"),
    _live("ACCEL", "accel", 1000.0, "mm/s^2"),
    _live("INTERRUPT_CHUNK_MM", "interrupt_chunk_mm", 9.0),
    _P("LEAD_TIME", "lead_time", 0.3, unit="s", precision=4, audit_gap=_GAP),
    _live("MAX_MOVE_CHUNK_MM", "max_move_chunk_mm", 50.0),
    _P("FEED_SPEED_GAIN", "feed_speed_gain", 1.10, _GAIN),
    _P("HALL3_DEMAND_GAIN", "hall3_demand_gain", 1.5, _GAIN, status_key="hall3_demand_gain"),
    _P("JAM_ACTION", "jam_action", "PAUSE", (), "string", status_key="jam_action"),
    _P("MIN_FEED_FLOOR", "min_feed_floor", 15.0, unit="mm/s"),
    _P("FILAMENT_DIAMETER", "filament_diameter", 1.75, unit="mm"),
    _flag("SENSOR_MESSAGES", "buffer_sensor_messages", False, _GAP),
    _flag("DEBUG_EVENTS", "buffer_debug_events", False, _GAP),
    _flag("DEBUG_METRICS", "buffer_debug_metrics", False),
    _flag("STRICT_START_GUARD", "strict_print_start_guard", True),
    _P("CRITICAL_GUARD_S", "critical_action_guard_s", 0.35, _ZERO, unit="s",
       status_key="critical_action_guard_s"),
    _flag("CONSERVATIVE_MODE", "buffer_conservative_mode", False),
    _P("HIGH_FLOW_MM3S", "high_flow_mm3s_threshold", 24.0, _ZERO, unit="mm3/s", dump_width=25),
)
_BY_ATTRIBUTE = {p.attribute: p for p in TUNING_PARAMETERS}


def read_tuning_config(config, attribute):
    return _BY_ATTRIBUTE[attribute].read_config(config)


def tuning_status(owner):
    return {p.status_key: getattr(owner, p.attribute)
            for p in TUNING_PARAMETERS if p.status_key is not None}


def apply_runtime_tuning(owner, gcmd):
    # Parse every argument before mutating, including arguments applied last.
    values = {p.attribute: p.read_runtime(gcmd) for p in TUNING_PARAMETERS}
    gc = owner.printer.lookup_object("gcode")
    changed = False
    # The new maximum must precede the interrupt cap, even when raising both.
    first = ("max_move_chunk_mm", "interrupt_chunk_mm")
    for parameter in sorted(TUNING_PARAMETERS, key=lambda p: first.index(p.attribute)
                            if p.attribute in first else len(first)):
        attribute = parameter.attribute
        value = values[attribute]
        if value is None:
            continue
        old = getattr(owner, attribute)
        if attribute == "interrupt_chunk_mm" and value > owner.max_move_chunk_mm:
            gc.respond_info("BUFFER_SET: INTERRUPT_CHUNK_MM=%.3f exceeds max_move_chunk_mm=%.3f "
                            "— capping" % (value, owner.max_move_chunk_mm))
            value = owner.max_move_chunk_mm
        elif attribute == "jam_action":
            # Config only strips whitespace. NONE/DISABLED are runtime aliases.
            value = (value or "").strip()
            value = "" if value.upper() in ("NONE", "DISABLED") else value
        elif parameter.kind == "bool":
            value = bool(value)
        setattr(owner, attribute, value)
        if attribute == "filament_diameter":
            owner.velocity_tracker.set_filament_diameter(value)
        gc.respond_info(parameter.audit(old, value))
        if (attribute == "max_move_chunk_mm"
                and owner.interrupt_chunk_mm > owner.max_move_chunk_mm):
            old = owner.interrupt_chunk_mm
            owner.interrupt_chunk_mm = owner.max_move_chunk_mm
            gc.respond_info("BUFFER_SET: interrupt_chunk_mm capped %.3f -> %.3f mm "
                            "(<= max_move_chunk_mm=%.3f)"
                            % (old, owner.interrupt_chunk_mm, owner.max_move_chunk_mm))
        elif attribute == "lead_time" and (value > 1.0 or value < 0.05):
            gc.respond_info("BUFFER_SET: WARNING lead_time=%.4f outside typical hardware range "
                            "0.05..1.0 s — proceed with caution" % value)
        changed = True
    if not changed:
        gc.respond_info("BUFFER_SET: no args — current values:")
        for parameter in TUNING_PARAMETERS:
            gc.respond_info(parameter.current_value(owner))


def _validated_idle_anchor_mode(config):
    """'move' (default): periodic 0.05mm watchdog anchor (hardware-proven).
    'silent': no watchdog anchor moves -- an idle stepper with an empty queue
    cannot crash on flush and the first step after silence takes the far path
    (queue_append_far); idle motor disable stays as a one-shot."""
    mode = str(config.get('idle_anchor_mode', 'move')).strip().lower()
    if mode not in ('move', 'silent'):
        raise config.error("buffer_feeder: idle_anchor_mode must be 'move' or 'silent' (got %r)"
                           % (mode,))
    return mode


# getfloat(above=0.) options. idle_anchor_speed applies only to idle watchdog
# anchors; boot/sync/P7-78 anchors stay at 10 mm/s.
_POSITIVE = dict(
    manual_speed=15., burst_speed=50., load_fast_speed=50., load_slow_speed=5., grip_speed=55.,
    manual_chunk_distance=10., burst_distance=1300., grip_duration=10., grip_follow_speed=30.,
    load_fast_distance=1000., load_slow_distance=180., load_buffer_max=2000.,
    unload_sync_distance=400., unload_fast_max=5000., max_feed_time=60., max_feed_distance=3000.,
    hall1_persist_timeout=2.0, idle_anchor_gap=10.0, idle_anchor_speed=2.0,
    park_full_max_mm=150.0, jam_clog_dwell_time=60., jam_clog_extrude_min=30.,
    jam_supply_dwell_time=120., triple_click_window=1.5)
_NON_NEGATIVE = dict(  # getfloat(minval=0.)
    grip_follow_distance=0., load_sensor_to_extruder=10., runout_follow_mm=100.,
    reenable_cooldown=1.0, reenable_cooldown_fast=0.5, min_temp=180.)
# feed_on_manual_extrusion: AUTO also feeds on manual extrusion outside a print.
_BOOLEAN = dict(
    idle_motor_disable=False, feed_on_manual_extrusion=True, park_full_on_print_end=True,
    jam_detection_enabled=True, runout_pause=False, feed_burst_enabled=False,
    auto_load_after_follow=False, auto_engage_on_print_start=True, auto_engage_on_boot=True,
    use_flush_callback_bang_bang=False)


class BufferConfigValues(SimpleNamespace):
    """Parsed startup snapshot; BufferFeeder owns the live tuning attributes."""

    @classmethod
    def from_config(cls, config):
        values = {name: read_tuning_config(config, name) for name in _BY_ATTRIBUTE}
        values['interrupt_chunk_mm'] = min(values['interrupt_chunk_mm'],
                                           values['max_move_chunk_mm'])
        for name, default in _POSITIVE.items():
            values[name] = config.getfloat(name, default, above=0.)
        for name, default in _NON_NEGATIVE.items():
            values[name] = config.getfloat(name, default, minval=0.)
        for name, default in _BOOLEAN.items():
            values[name] = config.getboolean(name, default)
        unload_fast_speed = config.getfloat('unload_fast_speed', 50., above=0.)
        max_feed_speed = config.getfloat('max_feed_speed', 100.0, above=0.)
        if max_feed_speed < values['feed_speed']:
            raise config.error("max_feed_speed (%.1f) must be >= feed_speed (%.1f)"
                               % (max_feed_speed, values['feed_speed']))
        values.update(
            extruder_name=config.get('extruder', 'extruder'),
            unload_fast_speed=unload_fast_speed,
            unload_phase3_speed=config.getfloat(
                'unload_phase3_speed', unload_fast_speed, above=0.),
            max_feed_speed=max_feed_speed,
            load_endstop_sensor=config.get('load_endstop_sensor', '').strip(),
            hall_debounce_ms=config.getint('hall_debounce_ms', 50, minval=0),
            feed_hysteresis_stop_factor=config.getfloat(
                'feed_hysteresis_stop_factor', 0.7, minval=0.1, maxval=1.0),
            idle_anchor_mode=_validated_idle_anchor_mode(config),
            use_overflow_overlay=config.getboolean('use_fault_overlay', False))
        return cls(**values)

    def apply(self, owner):
        """Copy onto the owner once at construction (no live binding)."""
        for key, value in vars(self).items():
            setattr(owner, key, value)


# _last_extruder_motion_time: secondary print detection for the watchdog hard block
# (serial prints report 'standby'). _silent_idle_disabled: one-shot idle disable
# latch, re-armed in _enable_stepper. _*_msg_shown: message dedupe latches.
_RUNTIME_DEFAULTS = dict(
    dict.fromkeys("""
        _stepper_synced_to _hall2_start_time _hall3_start_time _hall3_drop_since
        _overflow_interrupted_state _current_move _stepper_enable _guarded_stepper_enable
        _raw_motor_disable _initial_grip_end_time _load_phase3_hall_full_since
        _load_phase3_hall_overflow_since _load_phase3_hall_full_drop_since
        _load_phase3_hall_overflow_drop_since _pending_submit_chunk_cap _auto_between_since
        _hall1_active_since _post_full_h3_since _feed_deadline_time _runout_filament_ref
        _cooldown_deadline _main_timer _jam_timer _override_since""".split()),
    **dict.fromkeys("""
        _jam_active _overflow_interrupted_follow _stepcompress_primed _stepper_disable_in_progress
        _global_disable_in_progress _bang_bang_suspended _grip_follow_active
        _load_phase3_overflow_ok _continuous_feed _pending_disable _silent_idle_disabled
        _modulator_feeding _high_flow_active_latched _post_full_bias_clamp _needs_overflow_prime
        _measure_load_active _measure_feeding _print_running _pause_msg_shown
        _print_end_msg_shown _print_extrusion_seen _fault_overflow _post_load_overflow_grace
        _runout_follow_active _runout_recovery_pending _park_full_attempted _park_full_active
        _auto_off_by_user _retract_burst_done _startup_grace_done _entrance_was_empty
        _macro_state_saved _halt_requested""".split(), False),
    **dict.fromkeys("""
        _hall2_start_extruder_pos _overflow_resume_mm _overflow_resume_spd _commanded_pos
        _last_move_end_time _feed_distance_accumulator _accumulated_feed_distance
        _last_enable_schedule_time _load_phase3_distance _load_phase3_max_distance
        _load_phase3_speed _load_phase3_stable_timeout _measure_load_distance
        _pending_remaining_mm _pending_direction _pending_speed _continuous_feed_speed
        _last_idle_anchor_time _last_mcu_flush_time _last_metrics_log_time
        _high_flow_carry_armed_until _post_full_recovery_until _last_msg_latch_maint
        _benchmark_mode_until _print_phase_since _critical_action_guard_until
        _override_last_log_time""".split(), 0.0),
    _overflow_resume_dir=0, _continuous_feed_direction=0, _override_ticks=0, _state=STATE_INIT,
    _load_phase3_chunk_distance=10.0, _last_extruder_motion_time=-1e9, _benchmark_mode_reason="",
    _print_phase="inactive", _critical_action_guard_reason="", _startup_grace_seconds=2.0)


class BufferRuntimeState(SimpleNamespace):
    """Startup snapshot of runtime defaults; the feeder owns the live state."""

    def __init__(self, **overrides):
        super().__init__(**dict(_RUNTIME_DEFAULTS, **overrides))

    def apply(self, owner):
        for key, value in vars(self).items():
            setattr(owner, key, value)
