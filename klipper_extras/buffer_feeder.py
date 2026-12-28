"""buffer_feeder.py — Klipper extension for the Mellow LLL Plus Filament Buffer."""
import inspect
import logging
import os
import stepper

# Moonraker updates the checkout without rerunning install.sh. Resolve private
# modules beside the real entry point even when only its symlink is installed.
if os.path.islink(__file__):
    __path__ = [os.path.dirname(os.path.realpath(__file__))]
    __spec__.submodule_search_locations = __path__
    __package__ = __name__

from ._buffer_config import (
    ANCHOR_NUDGE_MM, BUSY_PHASE_STATES, BUTTON_FEED, BUTTON_RETRACT, CLICK_DOUBLE, CLICK_SINGLE,
    CLICK_TRIPLE, CONTINUOUS_FEED_STATES, JAM_TICK_INTERVAL, JAM_WATCH_STATES, MAIN_TICK_INTERVAL,
    MAX_T0_LOOKAHEAD_S, REPRIME_GAP_S, STABLE_DROP_GRACE, STATE_AUTO, STATE_IDLE, STATE_INIT,
    STATE_INITIAL_GRIP, STATE_JAM, STATE_LOADING_PULL, STATE_LOADING_PUSH, STATE_MANUAL_FEED,
    STATE_MANUAL_RETRACT, STATE_OVERFLOW, STATE_RUNOUT, STATE_UNLOADING, BufferConfigValues,
    BufferRuntimeState, CleanupOptions, Hall1Context, SubmitResult, apply_runtime_tuning,
    cartesian_stepper_args, tuning_status)
from ._buffer_motion import (
    HIGH_FLOW_CARRY_GRACE_S, HIGH_FLOW_EXIT_HYSTERESIS_MM3S, POST_FULL_H3_DWELL_S,
    POST_FULL_RECOVERY_CHUNK_MM, POST_FULL_RECOVERY_S, AutoRefill, ExtruderVelocityTracker,
    FeedDemandSnapshot, FeedSpeedController, FeedSpeedSettings, MotionMixin, PendingStreamLifecycle,
    SyncCoordinator)
from ._buffer_sensors import FaultManager, HallSensorMonitor, SessionWatchdogMixin
from ._buffer_workflows import (
    DEFAULT_BENCHMARK_MODE_S, LOAD_OVERFLOW_TIMEOUT, BaselineLogfile, CleanupCoordinator, CleanupPolicy,
    ToolheadSensorWorkflow, WorkflowsMixin)

_sensor_prop = lambda name: property(lambda self: getattr(self.sensors, name))
_proxy_prop = lambda sub, attr: property(
    lambda self: getattr(getattr(self, sub), attr),
    lambda self, v: setattr(getattr(self, sub), attr, v))
_delegate = lambda sub, method: lambda self, *a, **kw: getattr(getattr(self, sub), method)(*a, **kw)

_MIXIN_COMMANDS = (
    'BUFFER_LOAD_PHASE1 BUFFER_LOAD_PHASE3 BUFFER_UNLOAD_FILAMENT BUFFER_LOAD_FILAMENT '
    'BUFFER_LOAD_SYNCED BUFFER_UNLOAD_PHASE3 BUFFER_STATE_DUMP BUFFER_SET '
    'BUFFER_BENCHMARK_MARK BUFFER_BENCH_MODE BUFFER_PREP_BASELINE').split()
_CMD_HELP = {
    'BUFFER_FEED': "Feed filament forward. DISTANCE=mm SPEED=mm/s TIMEOUT=s",
    'BUFFER_RETRACT': "Retract filament. DISTANCE=mm SPEED=mm/s TIMEOUT=s",
    'BUFFER_HALT': "Immediately stop any feeder motion (sticky — aborts active workflow)",
    'BUFFER_AUTO_ON': "Enable bang-bang auto mode",
    'BUFFER_AUTO_ON_IF_READY': "Enable bang-bang auto mode if ready; otherwise skip",
    'BUFFER_AUTO_OFF': "Disable bang-bang auto mode (clears JAM/runout-follow/pause-suspend)",
    'BUFFER_WAIT_IDLE': "Block until move completes and state exits busy-phase",
    'BUFFER_SYNC_TO_EXTRUDER': "Sync buffer-feeder stepper to extruder trapq (EXTRUDER=)",
    'BUFFER_UNSYNC': "Unsync buffer-feeder stepper back to its own trapq",
    'FORCE_BUFFER_FILL': "Manually trigger initial grip + fill cycle",
    'STOP_BUFFER_FILL': "Abort any ongoing fill/grip/manual and return to IDLE",
    'CALIBRATE_FEEDER_SYNC': "No-op under python-ansatz — use MEASURE_LOAD_START",
    'MEASURE_LOAD_START': "Start MEASURE_LOAD toggle mode — feed button toggles feeder",
    'MEASURE_LOAD_STOP': "Stop MEASURE_LOAD mode and print distance",
    'ENABLE_RUNOUT_SENSOR': "Set print_running=1 — enable runout PAUSE",
    'DISABLE_RUNOUT_SENSOR': "Set print_running=0 — disable runout PAUSE",
    'BUFFER_CLEAR_JAM': "Clear JAM state after operator intervention",
    'BUFFER_RESTORE_STATE': "Best-effort restore of gcode-state saved by failed LOAD/UNLOAD",
    'BUFFER_SAVE_MACRO_STATE': "Internal: mark gcode-state as saved (_SAVE_E_MODE)",
    'BUFFER_RESTORE_MACRO_STATE': "Internal: restore + clear gcode-state save (_RESTORE_E_MODE)"}
_STATUS_ATTR_KEYS = (
    'hall_empty hall_full hall_overflow entrance_detected feed_button_pressed retract_button_pressed '
    'manual_speed burst_speed load_fast_speed load_slow_speed unload_fast_speed unload_phase3_speed '
    'load_fast_distance load_endstop_sensor load_sensor_to_extruder load_slow_distance '
    'load_buffer_max unload_sync_distance unload_fast_max min_temp use_fault_overlay').split()
_STATUS_PRIVATE_KEYS = (
    'state continuous_feed print_running jam_active fault_overflow post_load_overflow_grace '
    'bang_bang_suspended halt_requested runout_follow_active runout_recovery_pending '
    'measure_load_active macro_state_saved print_extrusion_seen critical_action_guard_reason').split()
_SENSOR_ALIASES = (
    '_pin_raw_state _pin_change_time _pin_stable_state _pin_polarity_flip _click_count '
    '_last_click_time _button_held _pending_click_msg _click_settle_timer').split()


class BufferFeeder(MotionMixin, SessionWatchdogMixin, WorkflowsMixin):
    # Class-level defaults for BufferFeeder.__new__ callers (NOT-TO-DO #8).
    auto_refill = None
    _stepper_disable_in_progress = _global_disable_in_progress = False
    cmd_BUFFER_SET_help = (
        "Live-tune buffer parameters (no restart/persistence): CHUNK_MM, SPEED, ACCEL, "
        "INTERRUPT_CHUNK_MM, LEAD_TIME, MAX_MOVE_CHUNK_MM, FEED_SPEED_GAIN, HALL3_DEMAND_GAIN, "
        "MIN_FEED_FLOOR, FILAMENT_DIAMETER, SENSOR_MESSAGES, DEBUG_EVENTS, DEBUG_METRICS, STRICT_START_GUARD, "
        "CRITICAL_GUARD_S, CONSERVATIVE_MODE, HIGH_FLOW_MM3S, JAM_ACTION.")

    for _s in ('hall_empty', 'hall_full', 'hall_overflow', 'entrance_detected',
               'feed_button_pressed', 'retract_button_pressed'):
        locals()[_s] = _sensor_prop(_s)
    for _p in ('_modulator_feeding', '_high_flow_active_latched', '_high_flow_carry_armed_until',
               '_post_full_bias_clamp', '_post_full_h3_since', '_post_full_recovery_until'):
        locals()[_p] = _proxy_prop('feed_controller', _p)
    for _sub, _names in (
        ('sensors', 'check_debounce on_stable_sensor_change on_entrance_insert on_entrance_runout '
                    'on_button_change ensure_click_settle_timer set_pending_click_msg '
                    'click_settle_fire on_button_press on_button_release'.split()),
        ('fault', 'enter_overflow exit_overflow resume_after_overflow clear_recovery_flags check_auto_ready'.split()),
        ('sync', ('setup_trapq', 'anchor_step', 'unsync_if_synced')),
        ('cleanup', ('try_restore_gcode_state',))):
        for _m in _names: locals()['_' + _m] = _delegate(_sub, _m)
    for _m in ('_arm_high_flow_carry', '_disarm_high_flow_carry', '_is_high_flow_carry_armed',
               '_arm_post_full_bias_clamp', '_post_full_recovery_active'):
        locals()[_m] = _delegate('feed_controller', _m)
    del _s, _p, _sub, _names, _m

    def __init__(self, config):
        self.printer, self._config_error = config.get_printer(), config.error
        self.reactor, self.name = self.printer.get_reactor(), config.get_name().split()[1]
        self.initial_settings = self.settings = BufferConfigValues.from_config(config)
        self.initial_settings.apply(self)
        self._load_endstop_sensor = self._load_endstop_move = None
        if self.load_endstop_sensor:
            if not self.load_endstop_sensor.startswith('filament_switch_sensor '):
                raise config.error('load_endstop_sensor must name a filament_switch_sensor')
            try: self._load_endstop_sensor = self.printer.load_object(config, self.load_endstop_sensor)
            except Exception as exc:
                raise config.error("Druckkopfsensor '%s' konnte nicht geladen werden. Section [%s] mit "
                    "switch_pin pruefen oder load_endstop_sensor entfernen. Ursache: %s"
                    % (self.load_endstop_sensor, self.load_endstop_sensor, exc))
        self.toolhead_sensor, self.feed_controller = ToolheadSensorWorkflow(self), FeedSpeedController(self._debug_event)
        self.initial_runtime_state = self.runtime_state = BufferRuntimeState()
        self.initial_runtime_state.apply(self)
        self.pending_stream, self._debug_event_last = PendingStreamLifecycle(self), {}
        self._baseline_logfile = BaselineLogfile(config.get('baseline_log_path', BaselineLogfile.DEFAULT_PATH))
        self.sync = SyncCoordinator(self)
        self._setup_trapq(config)
        self.motion_queuing, self.trapq, self.trapq_append = (
            self.sync.motion_queuing, self.sync.trapq, self.sync.trapq_append)
        self.stepper = stepper.PrinterStepper(config, units_in_radians=False)
        self.stepper.setup_itersolve('cartesian_stepper_alloc',
                                     *cartesian_stepper_args(*stepper.chelper.get_ffi()))
        self.stepper.set_trapq(self.trapq)
        self.motion_queuing.check_step_generation_scan_windows()
        self.sensors = HallSensorMonitor(self, config)
        self.auto_refill = AutoRefill.from_config(self, config)
        for attr in _SENSOR_ALIASES: setattr(self, attr, getattr(self.sensors, attr))
        self.fault, self.cleanup = FaultManager(self), CleanupCoordinator(self)
        self.velocity_tracker = ExtruderVelocityTracker(
            owner=self, printer=self.printer, extruder_name=self.extruder_name,
            sample_interval=MAIN_TICK_INTERVAL, window_size=0.3, filament_diameter=self.filament_diameter)
        for ev, cb in (('klippy:connect', self._handle_connect), ('klippy:ready', self._handle_ready),
                       ('klippy:shutdown', self._handle_shutdown)):
            self.printer.register_event_handler(ev, cb)
        self._register_flush_callback_if_supported(config)
        self._register_gcode_commands()
        logging.info("buffer_feeder '%s' initialised", self.name)

    @property
    def use_fault_overlay(self): return self.use_overflow_overlay
    @use_fault_overlay.setter
    def use_fault_overlay(self, value): self.use_overflow_overlay = bool(value)

    def _register_flush_callback_if_supported(self, config):
        reg = getattr(self.motion_queuing, 'register_flush_callback', None)
        api, why = "motion_queuing.register_flush_callback() API", "motion_queuing has no register_flush_callback"
        if reg is not None:
            try:
                params = inspect.signature(reg).parameters
                can_add = 'can_add_trapq' in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            except (TypeError, ValueError): can_add = None
            if can_add is not False:
                try: reg(self._on_mcu_flush, can_add_trapq=True); return
                except TypeError as exc:
                    msg = str(exc)
                    if not (("can_add_trapq" in msg and "keyword" in msg) or "takes no keyword arguments" in msg): raise
            api, why = "register_flush_callback(..., can_add_trapq=True)", "register_flush_callback lacks can_add_trapq support"
        if self.use_flush_callback_bang_bang:
            raise config.error("use_flush_callback_bang_bang requires Klipper's %s. Update to a recent mainline Klipper build." % api)
        logging.info("buffer_feeder: %s; flush-driven bang-bang unavailable, legacy reactor-tick path stays active", why)

    def _register_gcode_commands(self):
        gcode = self.printer.lookup_object('gcode')
        cmds = [(n, getattr(self, 'cmd_' + n), getattr(self, 'cmd_' + n + '_help', None)) for n in _MIXIN_COMMANDS]
        cmds.append(('BUFFER_RUN_BASELINE', self.cmd_BUFFER_BASELINE_RUN, self.cmd_BUFFER_RUN_BASELINE_help))
        cmds.extend((n, getattr(self, 'cmd_' + n), desc) for n, desc in _CMD_HELP.items())
        self._command_table = cmds
        for name, handler, desc in cmds: gcode.register_mux_command(name, 'BUFFER', self.name, handler, desc=desc)

    def _register_default_mux_if_only_instance(self):
        if len([o for n, o in self.printer.lookup_objects() if n.startswith('buffer_feeder ')]) != 1: return
        gcode = self.printer.lookup_object('gcode')
        for name, handler, desc in self._command_table:
            try: gcode.register_mux_command(name, 'BUFFER', None, handler, desc=desc)
            except Exception: logging.exception("buffer_feeder: default-mux register failed for %s", name)

    # --- Klipper lifecycle --------------------------------------------------

    def _handle_connect(self):
        try:
            ext = self.printer.lookup_object(self.extruder_name)
            if not (callable(getattr(ext, 'get_heater', None)) and callable(getattr(ext, 'get_trapq', None))):
                raise ValueError('not an extruder')
        except Exception as exc:
            raise self._config_error("buffer_feeder %s: invalid extruder '%s': %s" % (self.name, self.extruder_name, exc))
        try:
            se = self.printer.lookup_object('stepper_enable')
            self._stepper_enable = se.lookup_enable(self.stepper.get_name())
            self._install_stepper_disable_guard(se)
        except Exception: logging.exception("buffer_feeder: could not look up stepper_enable")
        try:
            for ev, cb in (('idle_timeout:printing', self._on_idle_printing),
                           ('idle_timeout:ready', self._on_idle_ready), ('idle_timeout:idle', self._on_idle_ready)):
                self.printer.register_event_handler(ev, cb)
        except Exception: logging.exception("buffer_feeder: could not register idle events")

    def _handle_ready(self):
        self._register_default_mux_if_only_instance()
        self._last_move_end_time = self.printer.lookup_object('toolhead').get_last_move_time() + self.lead_time
        self._main_timer = self.reactor.register_timer(self._main_tick, self.reactor.NOW)
        self._jam_timer = self.reactor.register_timer(self._jam_tick, self.reactor.NOW)
        if self.auto_refill is not None: self.auto_refill.start_timer()
        self.reactor.register_callback(self._end_startup_grace, self.reactor.monotonic() + self._startup_grace_seconds)
        self._respond("BufferFeeder: ready — entering %.1fs sensor-settle grace" % self._startup_grace_seconds)

    def _end_startup_grace(self, eventtime):
        self._startup_grace_done = True
        if not self.entrance_detected: self._entrance_was_empty = True
        self._respond("Startup grace done — hall_empty=%s hall_full=%s hall_overflow=%s entrance=%s"
                      % (self.hall_empty, self.hall_full, self.hall_overflow, self.entrance_detected))
        try: self._anchor_step()
        except Exception: logging.exception("buffer_feeder: boot anchor failed")
        if self.auto_engage_on_boot and self.entrance_detected and not self._is_hall1_active(Hall1Context.AUTO_ON):
            self._set_state(STATE_AUTO)
            self._respond("AUTO engaged on boot — filament at entrance, buffer follows extruder demand")
        else: self._set_state(STATE_IDLE)

    def _handle_shutdown(self):
        if self.auto_refill is not None: self.auto_refill.stop_timer()
        self._set_benchmark_mode(False, reason='shutdown', notify=False)
        for attr in ('_main_timer', '_jam_timer'):
            timer = getattr(self, attr)
            if timer is not None:
                try: self.reactor.unregister_timer(timer)
                except Exception: pass
                setattr(self, attr, None)
        self._continuous_feed = False
        try: self._disable_stepper()
        except Exception: logging.exception("buffer_feeder: shutdown stepper disable failed")

    # --- Tick loops ---------------------------------------------------------

    def _main_tick(self, eventtime):
        try:
            self._tick_velocity_observation(eventtime)
            self._check_debounce(eventtime)
            if not self._startup_grace_done: return eventtime + MAIN_TICK_INTERVAL
            self._tick_message_latches(eventtime)
            if self._tick_hall1_priority(eventtime): return eventtime + MAIN_TICK_INTERVAL
            self._tick_safety_timeouts(eventtime)
            self._tick_deferred_disable()
            for fn in (self._tick_idle_watchdog, self._tick_cooldown_end, self._tick_grip_completion,
                       self._tick_auto_feed, self._tick_runout_follow):
                fn(eventtime)
            if self._state == STATE_LOADING_PUSH: self._load_phase3_tick(eventtime)
            self._tick_continuous_feed()
            self._tick_pending_chunk(eventtime)
            self._tick_debug_metrics(eventtime)
        except Exception: logging.exception("buffer_feeder main_tick error")
        return eventtime + MAIN_TICK_INTERVAL

    def _tick_velocity_observation(self, eventtime):
        self.velocity_tracker.tick(eventtime)
        ready, vel = self._get_tracker_velocity()
        if ready and vel > 1e-3: self._last_extruder_motion_time = eventtime
    def _tick_message_latches(self, eventtime):
        if eventtime >= self._last_msg_latch_maint + 1.0:
            self._last_msg_latch_maint = eventtime
            self._maintain_msg_latches(self._get_print_stats_state(eventtime))
    def _tick_hall1_priority(self, eventtime):
        if self._state == STATE_AUTO and self._hall1_active_since is not None:
            persist = self.reactor.monotonic() - self._hall1_active_since
            if persist >= self.hall1_persist_timeout and self._is_hall1_active(Hall1Context.MAIN_TICK):
                if self.buffer_debug_metrics:
                    logging.info("buffer_feeder: HALL1-Persist %.2fs >= %.2fs threshold — entering OVERFLOW state (C-cont T6)",
                                 persist, self.hall1_persist_timeout)
                self._enter_overflow(); return True
        if self._state != STATE_AUTO and self._is_hall1_active(Hall1Context.MAIN_TICK):
            self._enter_overflow(); return True
        return False
    def _tick_deferred_disable(self):
        if self._pending_disable and self._stepper_synced_to is None and not self._move_in_flight():
            self._pending_disable = False; self._disable_stepper()
    def _tick_auto_feed(self, eventtime):
        if self._state == STATE_AUTO:
            if self._needs_overflow_prime and not self.use_flush_callback_bang_bang:
                self._needs_overflow_prime = False
                self._submit_move(ANCHOR_NUDGE_MM, self.feed_speed,
                                  forced_t0=None, retain_skipped_distance=False)
            self._bang_bang_tick(eventtime)
    def _tick_continuous_feed(self):
        if (self._continuous_feed and self._state in CONTINUOUS_FEED_STATES
                and not (self.use_flush_callback_bang_bang and self._state == STATE_AUTO)
                and not self._move_in_flight()):
            chunk = max(self.manual_chunk_distance, self._continuous_feed_speed * 0.5)
            self._submit_move(self._continuous_feed_direction * chunk, self._continuous_feed_speed)
    def _tick_safety_timeouts(self, eventtime):
        if self._feed_deadline_time is not None and not self._continuous_feed:
            self._feed_deadline_time = None
        if self._feed_deadline_time is not None and eventtime >= self._feed_deadline_time:
            self._feed_deadline_time = None
            self._trigger_jam("SAFETY_TIMEOUT", "max_feed_time %ds reached without HALL2 — motor stall, "
                "empty spool, or value too low for setup (typical 2m bowden+buffer fill at %dmm/s needs "
                "~90s; bump max_feed_time in lll.cfg if first-fill is legit)" % (int(self.max_feed_time), int(self.feed_speed)))
        if (self._continuous_feed and self._continuous_feed_direction == 1
                and not (self.use_flush_callback_bang_bang and self._state == STATE_AUTO)
                and self._feed_distance_accumulator >= self.max_feed_distance):
            self._trigger_jam("SAFETY_DISTANCE", "max_feed_distance %dmm reached without HALL2 — slipping "
                "drive gear, kinked filament, or value too low for setup (bowden+buffer path; bump "
                "max_feed_distance in lll.cfg if first-fill is legit)" % int(self.max_feed_distance))
    def _tick_cooldown_end(self, eventtime):
        if self._cooldown_deadline is None or eventtime < self._cooldown_deadline: return
        if self._state not in (STATE_MANUAL_FEED, STATE_MANUAL_RETRACT, STATE_INITIAL_GRIP):
            self._cooldown_deadline = None; return
        if self._move_in_flight() or self._pending_remaining_mm > 0:
            self._cooldown_deadline = eventtime + 0.05; return
        self._cooldown_deadline = None
        if (self.entrance_detected and not self._is_hall1_active(Hall1Context.AUTO_ON)
                and not self._auto_off_by_user and not self._bang_bang_suspended and not self._retract_burst_done):
            self._set_state(STATE_AUTO)
        else:
            self._retract_burst_done = False; self._set_state(STATE_IDLE)
    def _tick_grip_completion(self, eventtime):
        if (self._state == STATE_INITIAL_GRIP and self._initial_grip_end_time is not None
                and self.stepper.get_mcu().estimated_print_time(eventtime) >= self._initial_grip_end_time):
            self._initial_grip_end_time = None
            if self._auto_off_by_user or self._bang_bang_suspended:
                self._set_state(STATE_IDLE)
                self._respond("Initial grip done — staying IDLE (AUTO off by operator or print paused)")
            elif self.grip_follow_distance > 0:
                self._grip_follow_active = True
                self._respond("Initial grip done — follow feed: %.0f mm @ %.0f mm/s" % (self.grip_follow_distance, self.grip_follow_speed))
                self._submit_move(self.grip_follow_distance, self.grip_follow_speed)
            else:
                self._set_state(STATE_IDLE); self._respond("Initial grip done — IDLE"); self._maybe_auto_load()
        if (self._state == STATE_INITIAL_GRIP and self._grip_follow_active and self._initial_grip_end_time is None
                and not self._move_in_flight() and self._pending_remaining_mm <= 0):
            self._grip_follow_active = False
            self._set_state(STATE_IDLE); self._respond("Grip follow done — IDLE"); self._maybe_auto_load()
    def _tick_runout_follow(self, eventtime):
        if not (self._runout_follow_active and self._runout_filament_ref is not None): return
        try:
            if self.velocity_tracker.get_extruded_distance() - self._runout_filament_ref >= self.runout_follow_mm:
                self._respond("Runout-follow %dmm reached — stepper off" % int(self.runout_follow_mm))
                self._continuous_feed = self._runout_follow_active = False
                self._runout_filament_ref = None
                self._halt_motion(); self._set_state(STATE_IDLE)
        except Exception: pass
    def _bang_bang_tick(self, eventtime):
        if self._bang_bang_suspended or self._stepper_synced_to is not None or self.use_flush_callback_bang_bang: return
        if self.hall_full and self._continuous_feed:
            self._continuous_feed = False; self._halt_motion()
        elif not self.hall_full and self.hall_empty and not self._continuous_feed:
            self._start_continuous_motion(+1, self.feed_speed, self.max_feed_time)
    def _compute_target_feed_speed(self):
        if self.auto_refill is not None: return self.auto_refill.target_speed()
        eventtime, hall_overflow, hall_full = self.reactor.monotonic(), self.hall_overflow, self.hall_full
        ready = self.velocity_tracker.is_ready() if not hall_overflow and not hall_full else False
        snapshot = FeedDemandSnapshot(
            eventtime, hall_overflow, hall_full, self.hall_empty, ready,
            self.velocity_tracker.get_velocity() if ready else 0.0,
            self.velocity_tracker.get_volumetric_flow() if ready else 0.0)
        settings = FeedSpeedSettings(
            self.min_feed_floor, self.feed_hysteresis_stop_factor, self.feed_speed,
            self.hall3_demand_gain, self.feed_speed_gain, self.high_flow_mm3s_threshold)
        return self.feed_controller.compute_target_speed(snapshot, settings, recovery_time=self.reactor.monotonic)
    def _jam_tick(self, eventtime):
        try:
            if not self.jam_detection_enabled or self._jam_active: return eventtime + JAM_TICK_INTERVAL
            if self._benchmark_mode_active(eventtime) or not self._print_running or self._state not in JAM_WATCH_STATES:
                self._hall2_start_time = self._hall3_start_time = self._hall3_drop_since = None
                return eventtime + JAM_TICK_INTERVAL
            if self.hall_full and not self.hall_empty:
                if self._hall2_start_time is None:
                    self._hall2_start_time, self._hall2_start_extruder_pos = eventtime, self._read_extruder_position()
                else:
                    dwell, progress = eventtime - self._hall2_start_time, self._read_extruder_position() - self._hall2_start_extruder_pos
                    if dwell >= self.jam_clog_dwell_time and progress >= self.jam_clog_extrude_min:
                        self._trigger_jam("CLOG", "HALL2 active %.0fs, extruder +%.1fmm — nozzle clog suspected" % (dwell, progress))
            else: self._hall2_start_time = None
            if self.auto_refill is not None:
                self.auto_refill.check_jam(eventtime); return eventtime + JAM_TICK_INTERVAL
            dwell = self._update_dwell_timer(
                self.hall_empty and self._continuous_feed and self._continuous_feed_direction == 1,
                '_hall3_start_time', '_hall3_drop_since', eventtime)
            if dwell is not None and dwell >= self.jam_supply_dwell_time:
                self._trigger_jam("SUPPLY", "HALL3 active %.0fs with feeder running — spool/supply jam suspected" % dwell)
        except Exception: logging.exception("buffer_feeder jam_tick error")
        return eventtime + JAM_TICK_INTERVAL
    def _trigger_jam(self, kind, message):
        if self._jam_active: return
        self._set_benchmark_mode(False, reason='jam_%s' % kind.lower(), notify=False)
        self._jam_active, self._continuous_feed = True, False
        self._respond("*** JAM %s: %s ***" % (kind, message))
        self._halt_motion(); self._set_state(STATE_JAM)
        if self.jam_action: self._schedule_gcode_script(self.jam_action)
    def _read_extruder_position(self):
        try: return self.printer.lookup_object(self.extruder_name).last_position
        except Exception: return 0.0

    # --- Motion wait, state & action helpers --------------------------------

    def _abort_signalled(self):
        return self._halt_requested or self._state in (STATE_OVERFLOW, STATE_JAM) or self._jam_active or self.hall_overflow
    def _wait_motion(self, gcmd=None, direction=+1, allow_overflow=False,
                     wait_overflow=False, wait_busy=False, allow_lockout=False):
        interval = 0.1 if wait_overflow else 0.05
        overflow_since = None
        while (self._move_in_flight() or self._pending_remaining_mm > 0
               or (wait_overflow and (self.hall_overflow or self._state == STATE_OVERFLOW))
               or (wait_busy and self._state in BUSY_PHASE_STATES)):
            if (self._halt_requested if (allow_lockout or direction < 0)
                    else (self._halt_requested or self._jam_active or self._state == STATE_JAM) if wait_overflow
                    else self._abort_signalled()):
                break
            now = self.reactor.monotonic()
            if wait_overflow and (self.hall_overflow or self._state == STATE_OVERFLOW):
                # Rapid release/retrigger can fall between two wait polls.
                if self._hall1_active_since is not None:
                    overflow_since = self._hall1_active_since
                elif overflow_since is None:
                    overflow_since = now
                if now - overflow_since >= LOAD_OVERFLOW_TIMEOUT:
                    raise self._cmd_error("LOAD_PHASE1: HALL1 active for 30 seconds, load aborted")
            else:
                overflow_since = None
            self.reactor.pause(now + interval)
        if allow_lockout:
            if self._halt_requested:
                self._halt_requested = False
                raise self._cmd_error("BufferFeeder: HALT requested — aborting workflow")
        elif gcmd is not None or wait_busy:
            self._raise_if_jam() if allow_overflow else self._raise_if_locked_out(gcmd, direction=direction)
    def _wait_for_move_done(self, gcmd=None, direction=+1, allow_overflow=False):
        self._wait_motion(gcmd=gcmd, direction=direction, allow_overflow=allow_overflow)
    def _wait_for_move_done_resume_on_overflow(self, gcmd=None): self._wait_motion(gcmd=gcmd, wait_overflow=True)
    def _wait_for_move_drain_allowing_lockout(self): self._wait_motion(allow_lockout=True)
    def cmd_BUFFER_WAIT_IDLE(self, gcmd): self._wait_motion(gcmd=gcmd, wait_busy=True)

    def _set_state(self, new_state):
        if new_state == self._state: return
        old, self._state = self._state, new_state
        logging.info("buffer_feeder: %s -> %s", old, new_state)
        if old in JAM_WATCH_STATES and new_state not in JAM_WATCH_STATES:
            self._hall2_start_time = self._hall3_start_time = self._hall3_drop_since = None
        if new_state == STATE_IDLE:
            self._halt_motion(); self._schedule_stepper_disable(); self._fault_overflow = False
    def _schedule_gcode_script(self, script):
        def _cb(eventtime): self._gcode_run_script(script); return self.reactor.NEVER
        self.reactor.register_timer(_cb, self.reactor.monotonic() + 0.001)
    def _gcode_run_script(self, script, from_command=False):
        try: self._gcode_run_script_checked(script, from_command=from_command)
        except Exception: logging.exception("buffer_feeder: gcode run_script failed (%s)", script)
    def _gcode_run_script_checked(self, script, from_command=False):
        gc = self.printer.lookup_object('gcode')
        (gc.run_script_from_command if from_command else gc.run_script)(script)
    def _hotend_temp(self, extruder_name=None):
        try: return self.printer.lookup_object(extruder_name or self.extruder_name).get_heater().get_temp(self.reactor.monotonic())[0]
        except Exception: return 0.0
    def _hotend_warm(self): return self._hotend_temp() >= self.min_temp
    def _maybe_auto_load(self):
        if not self.auto_load_after_follow: return
        if self._hotend_warm(): self._schedule_gcode_script("LOAD_FILAMENT BUFFER=%s" % self.name)
        else: self._respond("Auto-Load übersprungen: Hotend zu kalt (%.0f/%.0f °C)" % (self._hotend_temp(), self.min_temp))
    def _full_reset_to_idle(self, *, label, full=False, sticky_auto_off=False, preserve_lockout=False, set_halt_requested=True):
        return self.cleanup.full_reset_to_idle(CleanupOptions(label, full, sticky_auto_off, preserve_lockout, set_halt_requested))
    def _measure_report(self): self._respond("MEASURE_LOAD result: %.1f mm" % self._measure_load_distance)
    def _pending_duration(self):
        return (self._estimate_sequence_duration(self._pending_remaining_mm, self._pending_speed)
                if self._pending_remaining_mm > 0 and self._pending_speed > 0 else 0.0)
    def _action_manual_start(self, button_name):
        d = +1 if button_name == BUTTON_FEED else -1
        self._start_continuous_motion(d, self.manual_speed, None)
        self._set_state(STATE_MANUAL_FEED if d > 0 else STATE_MANUAL_RETRACT)
        self._set_pending_click_msg(button_name, "%s: Dauerlauf" % button_name)
    def _action_manual_pulse(self, button_name):
        d = +1 if button_name == BUTTON_FEED else -1
        self._set_state(STATE_MANUAL_FEED if d > 0 else STATE_MANUAL_RETRACT)
        self._submit_move(d * self.manual_chunk_distance, self.manual_speed)
        self._schedule_return_to_auto_after_move()
        self._set_pending_click_msg(button_name, "%s: %d mm Puls" % (button_name, self.manual_chunk_distance))
    def _action_burst(self, button_name):
        d = +1 if button_name == BUTTON_FEED else -1
        self._set_state(STATE_MANUAL_FEED if d > 0 else STATE_MANUAL_RETRACT)
        self._submit_move(d * self.burst_distance, self.burst_speed)
        if d < 0: self._retract_burst_done = True
        self._schedule_return_to_auto_after_move(cooldown=self.reenable_cooldown_fast)
        self._set_pending_click_msg(button_name, "%s: Triple-Burst %d mm @ %d mm/s" % (button_name, self.burst_distance, self.burst_speed))
    def _start_initial_grip(self, eventtime):
        self._enable_stepper(); self._set_state(STATE_INITIAL_GRIP)
        distance = self.grip_speed * self.grip_duration
        self._respond("Initial grip: %.0f mm @ %.0f mm/s" % (distance, self.grip_speed))
        self._submit_move(distance, self.grip_speed)
        self._initial_grip_end_time = self._last_move_end_time + self._pending_duration()
    def _schedule_return_to_auto_after_move(self, cooldown=None):
        cooldown = self.reenable_cooldown if cooldown is None else cooldown
        delay = 0.1 + cooldown
        if self._current_move is not None:
            now_pt = self.stepper.get_mcu().estimated_print_time(self.reactor.monotonic())
            delay = max(0.0, self._current_move['end_time'] - now_pt) + self._pending_duration() + cooldown
        self._cooldown_deadline = self.reactor.monotonic() + delay
    def _start_cooldown(self): self._cooldown_deadline = self.reactor.monotonic() + self.reenable_cooldown

    # --- GCode commands -----------------------------------------------------

    def _cmd_feed_gcmd(self, direction, gcmd):
        self._cmd_feed_common(direction, gcmd.get_float('DISTANCE', 0., minval=0.),
                              gcmd.get_float('SPEED', self.manual_speed, above=0.),
                              gcmd.get_float('TIMEOUT', self.max_feed_time, above=0.))
    def cmd_BUFFER_FEED(self, gcmd): self._cmd_feed_gcmd(+1, gcmd)
    def cmd_BUFFER_RETRACT(self, gcmd): self._cmd_feed_gcmd(-1, gcmd)
    def _cmd_feed_common(self, direction, distance, speed, timeout):
        if self._state in (STATE_OVERFLOW, STATE_JAM): raise self._cmd_error("BufferFeeder: state=%s blocks feed" % self._state)
        if self.hall_overflow: raise self._cmd_error("BufferFeeder: HALL1 overflow physically active — blocked")
        if self._state in BUSY_PHASE_STATES:
            raise self._cmd_error("BufferFeeder: busy (state=%s) — call STOP_BUFFER_FILL or wait for LOAD/UNLOAD to finish" % self._state)
        self._halt_requested = self._runout_recovery_pending = self._continuous_feed = False
        target = STATE_MANUAL_FEED if direction > 0 else STATE_MANUAL_RETRACT
        if distance > 0:
            if distance > self.max_feed_distance:
                raise self._cmd_error("DISTANCE exceeds max_feed_distance=%.0f" % self.max_feed_distance)
            self._set_state(target); self._submit_move(direction * distance, speed)
            self._schedule_return_to_auto_after_move()
        else:
            self._set_state(target); self._start_continuous_motion(direction, speed, timeout)
    def cmd_BUFFER_HALT(self, gcmd):
        self._set_benchmark_mode(False, reason='halt', notify=False)
        self._full_reset_to_idle(label="HALT", preserve_lockout=True)
        self._respond("HALT — workflow will abort at next wait")
    def _engage_auto(self):
        self._halt_requested = self._auto_off_by_user = self._runout_recovery_pending = False
        self._enable_stepper(); self._set_state(STATE_AUTO); self._respond("AUTO engaged")
    def cmd_BUFFER_AUTO_ON(self, gcmd):
        reason = self._check_auto_ready()
        if reason is not None: raise self._cmd_error("Cannot enable AUTO while " + reason)
        self._engage_auto()
    def cmd_BUFFER_AUTO_ON_IF_READY(self, gcmd):
        reason = self._check_auto_ready()
        if reason is not None and "HALL1 overflow active" in reason and self._post_load_overflow_grace: reason = None
        if reason is not None: self._respond("AUTO not engaged: " + reason); return
        self._engage_auto()
    def cmd_BUFFER_AUTO_OFF(self, gcmd):
        abort = 1 if gcmd is None else gcmd.get_int('ABORT_WORKFLOW', 1, minval=0, maxval=1)
        self._full_reset_to_idle(label="AUTO_OFF", full=True, sticky_auto_off=True, set_halt_requested=bool(abort))
        self._respond("AUTO off — workflow will abort at next wait; recovery flags cleared"
                      if abort else "AUTO off — state=IDLE, workflow abort suppressed")
    def cmd_BUFFER_SYNC_TO_EXTRUDER(self, gcmd): self._sync_to_extruder(gcmd.get('EXTRUDER', self.extruder_name))
    def cmd_BUFFER_UNSYNC(self, gcmd):
        self._respond("Buffer-Feeder unsynced — own trapq active" if self._unsync_if_synced() else "Buffer-Feeder is not synced — no-op")
    def cmd_FORCE_BUFFER_FILL(self, gcmd):
        for blocked, reason in (
            (not self.entrance_detected, "no filament at entrance"),
            (self.hall_overflow or self._state == STATE_OVERFLOW, "HALL1 overflow active"),
            (self._state == STATE_JAM or self._jam_active, "JAM active. Use BUFFER_CLEAR_JAM first."),
            (self._bang_bang_suspended, "print is paused (bang-bang suspended). RESUME the print first, or use AUTO_OFF + AUTO_ON to take manual control."),
            (self._state not in (STATE_IDLE, STATE_RUNOUT), "feeder busy (state=%s). Call STOP_BUFFER_FILL or BUFFER_AUTO_OFF first." % self._state)):
            if blocked: raise self._cmd_error("FORCE_BUFFER_FILL aborted: " + reason)
        self._halt_requested = self._auto_off_by_user = self._runout_recovery_pending = False
        self._wait_for_move_done(gcmd); self._start_initial_grip(self.reactor.monotonic())
    def cmd_STOP_BUFFER_FILL(self, gcmd):
        self._full_reset_to_idle(label="STOP_BUFFER_FILL", full=True, sticky_auto_off=True)
        self._initial_grip_end_time, self._grip_follow_active, self._load_phase3_distance = None, False, 0.0
        self._respond("All feed loops stopped (workflow will abort at next wait)")
    def cmd_BUFFER_SET(self, gcmd): return apply_runtime_tuning(self, gcmd)
    def cmd_CALIBRATE_FEEDER_SYNC(self, gcmd):
        self.printer.lookup_object('gcode').respond_info(
            "CALIBRATE_FEEDER_SYNC: not applicable in python-ansatz.\n"
            "The feeder is decoupled from the extruder — no rotation_distance\n"
            "modulation to calibrate. For distance-per-revolution accuracy,\n"
            "use MEASURE_LOAD_START, feed a known amount, verify at the feeder.")
    def cmd_MEASURE_LOAD_START(self, gcmd):
        if self._state not in (STATE_IDLE, STATE_AUTO): raise self._cmd_error("MEASURE_LOAD_START requires IDLE or AUTO state")
        self._continuous_feed = self._runout_recovery_pending = False
        self._halt_motion(); self._set_state(STATE_IDLE)
        self._measure_load_active, self._measure_feeding, self._measure_load_distance = True, False, 0.0
        self._respond("MEASURE_LOAD active — press feed button to start/stop")
    def cmd_MEASURE_LOAD_STOP(self, gcmd):
        self._continuous_feed = False; self._halt_motion(); self._measure_report()
        self._measure_load_active = self._measure_feeding = False; self._set_state(STATE_IDLE)
    def cmd_ENABLE_RUNOUT_SENSOR(self, gcmd):
        self._print_running, self._print_end_msg_shown = True, False
        self._respond("print_running=1 (runout PAUSE will fire)")
    def cmd_DISABLE_RUNOUT_SENSOR(self, gcmd):
        self._print_running = False; self._respond("print_running=0 (runout PAUSE suppressed)")
    def cmd_BUFFER_RESTORE_STATE(self, gcmd):
        self._respond(("Restored gcode-state from 'buffer_feeder_op_%s'" if self._try_restore_gcode_state(from_command=True)
                       else "No 'buffer_feeder_op_%s' gcode-state to restore") % self.name)
    def cmd_BUFFER_SAVE_MACRO_STATE(self, gcmd): self.cleanup.save_gcode_state(from_command=True)
    def cmd_BUFFER_RESTORE_MACRO_STATE(self, gcmd): self.cleanup.try_restore_gcode_state(from_command=True)
    def cmd_BUFFER_CLEAR_JAM(self, gcmd): return self.cleanup.clear_jam()

    # --- Guards, specialized delegators & status ----------------------------

    def _check_phase_entry(self, cmd_name, allowed_states):
        if self._state not in allowed_states:
            raise self._cmd_error("%s rejected — wrong state (state=%s, expected one of %s). "
                "Use BUFFER_HALT or BUFFER_CLEAR_JAM/BUFFER_AUTO_OFF to clear, or BUFFER_STATE_DUMP to inspect."
                % (cmd_name, self._state, sorted(allowed_states)))
    def _cmd_error(self, msg): return self.printer.lookup_object('gcode').error(msg)
    def _raise_if_jam(self):
        if self._state == STATE_JAM or self._jam_active:
            raise self._cmd_error("BufferFeeder: JAM active — aborting. Use BUFFER_CLEAR_JAM after inspection. (UNLOAD is allowed.)")
    def _raise_if_locked_out(self, gcmd=None, direction=+1):
        if self._halt_requested:
            self._halt_requested = False; raise self._cmd_error("BufferFeeder: HALT requested — aborting workflow")
        if direction > 0:
            if self._state == STATE_OVERFLOW or self.hall_overflow:
                raise self._cmd_error("BufferFeeder: HALL1 OVERFLOW active — aborting. Clear overflow, then retry. (UNLOAD is allowed.)")
            self._raise_if_jam()
    def _is_hall1_active(self, context): return self.fault.is_hall1_active(Hall1Context.coerce(context))
    def _is_high_flow_active(self, flow_mm3_s): return self.feed_controller._is_high_flow_active(flow_mm3_s, self.high_flow_mm3s_threshold)
    def _clear_post_full_bias_clamp(self, reason):
        return self.feed_controller._clear_post_full_bias_clamp(reason, 0.0, recovery_time=self.reactor.monotonic)
    def _effective_interrupt_chunk_mm(self, eventtime):
        return self.feed_controller.effective_interrupt_chunk_mm(eventtime, self.interrupt_chunk_mm)
    def _sync_to_extruder(self, extruder_name):
        if self.auto_refill is not None and self.auto_refill.owns_motion:
            raise self._cmd_error('Buffer AUTO HALL2 guard is still active')
        return self.sync.sync_to_extruder(extruder_name)

    def get_status(self, eventtime):
        print_phase = self._refresh_print_phase(eventtime)
        return {
            **{k: getattr(self, '_' + k) for k in _STATUS_PRIVATE_KEYS},
            **{k: getattr(self, k) for k in _STATUS_ATTR_KEYS},
            'feed_direction': self._continuous_feed_direction, 'feed_distance_acc_mm': self._feed_distance_accumulator,
            'total_accumulated_mm': self._accumulated_feed_distance, 'commanded_pos_mm': self._commanded_pos,
            'benchmark_mode_active': self._benchmark_mode_active(eventtime),
            'benchmark_mode_left_s': self._benchmark_mode_remaining(eventtime),
            'overflow_overlay_enabled': self.use_overflow_overlay, 'measure_load_distance_mm': self._measure_load_distance,
            'extruder': self.extruder_name, 'synced_to_extruder': self._stepper_synced_to,
            'print_phase': print_phase, 'critical_action_guard_remaining_s': self._critical_action_guard_remaining(eventtime),
            **tuning_status(self)}


def load_config_prefix(config): return BufferFeeder(config)
