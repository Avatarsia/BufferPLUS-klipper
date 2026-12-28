"""Cleanup scopes, baseline logfile, LOAD/UNLOAD, bench and diagnostics workflows."""
import logging
import math
import os
from contextlib import ExitStack, contextmanager
from datetime import datetime
from enum import Enum

from ._buffer_config import (
    BUSY_PHASE_STATES, BUTTON_FEED, BUTTON_RETRACT, STABLE_DROP_GRACE, STATE_AUTO, STATE_IDLE,
    STATE_INIT, STATE_JAM, STATE_LOADING_PULL, STATE_LOADING_PUSH, STATE_MANUAL_FEED,
    STATE_MANUAL_RETRACT, STATE_OVERFLOW, STATE_RUNOUT, STATE_UNLOADING, Hall1Context)
from ._buffer_sensors import LoadEndstopMonitor

DEFAULT_BENCHMARK_MODE_S = 900.0
LOAD_OVERFLOW_TIMEOUT = 30.


class CleanupPolicy(Enum):
    STRICT = 'strict'
    BEST_EFFORT = 'best_effort'


class CleanupCoordinator:
    def __init__(self, owner):
        self.owner = owner

    def run_cleanup(self, actions, *, policy):
        """Attempt every cleanup; strict reports the first failure afterwards."""
        first_error = None
        for action in actions:
            try:
                action()
            except Exception as exc:
                logging.exception("buffer_feeder: operation cleanup failed")
                if first_error is None:
                    first_error = exc
        if first_error is not None and policy is CleanupPolicy.STRICT:
            raise first_error
        return first_error is None

    @contextmanager
    def on_exit(self, actions, *, policy):
        try:
            yield
        except BaseException:
            # The original exception remains primary even if cleanup fails.
            self.run_cleanup(actions, policy=CleanupPolicy.BEST_EFFORT)
            raise
        else:
            self.run_cleanup(actions, policy=policy)

    def save_gcode_state(self, from_command=False):
        self.owner._gcode_run_script_checked(
            "SAVE_GCODE_STATE NAME=buffer_feeder_op_%s" % self.owner.name,
            from_command=from_command)
        self.owner._macro_state_saved = True

    def restore_gcode_state(self, from_command=False):
        owner = self.owner
        if not owner._macro_state_saved:
            return False
        owner._gcode_run_script_checked(
            "RESTORE_GCODE_STATE NAME=buffer_feeder_op_%s MOVE=0" % owner.name,
            from_command=from_command)
        owner._macro_state_saved = False  # only after a confirmed restore
        return True

    def try_restore_gcode_state(self, from_command=False):
        if not self.owner._macro_state_saved:
            return False
        return self.run_cleanup([lambda: self.restore_gcode_state(from_command=from_command)],
                                policy=CleanupPolicy.BEST_EFFORT)

    @contextmanager
    def gcode_state_scope(self, *, policy, adopt_existing=False):
        # Adoption preserves the original E-mode saved by an enclosing LOAD.
        state_saved = False

        def restore():
            if state_saved:
                self.restore_gcode_state(from_command=True)

        with self.on_exit([restore], policy=policy):
            if not (adopt_existing and self.owner._macro_state_saved):
                self.save_gcode_state(from_command=True)
            state_saved = True
            self.owner._gcode_run_script_checked("M83", from_command=True)
            yield

    @contextmanager
    def sync_scope(self, sync_action=None, *, policy):
        # Install cleanup before SYNC can partially mutate the queue binding.
        with self.on_exit([self.owner._unsync_if_synced], policy=policy):
            if sync_action is not None:
                sync_action()
            yield

    def full_reset_to_idle(self, options):
        owner = self.owner
        if owner._unsync_if_synced():
            owner._respond(options.label + " — also unsynced from extruder")
        owner._continuous_feed = False
        owner._halt_motion()
        if options.full:
            owner.pending_stream.finish()
            owner._clear_recovery_flags()
        owner._runout_follow_active = False
        owner._runout_filament_ref = None
        owner._measure_load_active = False
        owner._measure_feeding = False
        owner._cooldown_deadline = None
        if options.full:
            owner._bang_bang_suspended = False
        if options.sticky_auto_off:
            owner._auto_off_by_user = True
        owner._runout_recovery_pending = False
        owner._halt_requested = options.set_halt_requested
        owner._post_load_overflow_grace = False
        if options.preserve_lockout and owner._state in (STATE_OVERFLOW, STATE_JAM):
            return
        owner._set_state(STATE_IDLE)
        if options.full:
            self.try_restore_gcode_state(from_command=True)

    def clear_jam(self):
        owner = self.owner
        # A latched _jam_active without STATE_JAM (aborted PHASE1/UNLOAD paths)
        # must stay clearable through this documented recovery command.
        if owner._state != STATE_JAM and not owner._jam_active:
            raise owner._cmd_error("Not in JAM state (state=%s)" % owner._state)
        owner._clear_recovery_flags()
        owner._prepare_post_jam_recovery()
        owner._halt_requested = False
        self.try_restore_gcode_state(from_command=True)
        target = STATE_IDLE
        if owner.entrance_detected:
            block_reason = owner._check_auto_ready(allow_jam=True)
            if block_reason is None and not owner._auto_off_by_user:
                target = STATE_AUTO
            elif block_reason is not None:
                owner._respond("JAM cleared — staying IDLE: " + block_reason)
        owner._set_state(target)
        owner._respond("JAM cleared — state=%s" % owner._state)


PREFIX_FILTERS = ("buffer_event[", "buffer_metrics:", "buffer_benchmark:",
                  "buffer_baseline_session:", "buffer_feeder:", "BufferFeeder:")


class _PrefixFilter(logging.Filter):
    """Pass only records whose rendered message has a buffer-related prefix."""

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:
            return False
        return message.startswith(PREFIX_FILTERS)


class BaselineLogfile:
    """FileHandler lifecycle for one baseline run; IO errors never block bench mode."""

    DEFAULT_PATH = "~/printer_data/logs/buffer_baseline.log"

    def __init__(self, path=None):
        self.path = os.path.expanduser(path or self.DEFAULT_PATH)
        self._handler = None
        self._formatter = logging.Formatter(fmt="%(asctime)s.%(msecs)03d %(message)s",
                                            datefmt="%Y-%m-%d %H:%M:%S")

    def _make_parent(self):
        parent = os.path.dirname(self.path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)

    def attach(self, reason=""):
        """Open the file and hook into the root logger. Idempotent."""
        if self._handler is not None:
            return True
        try:
            self._make_parent()
            handler = logging.FileHandler(self.path, mode="a", encoding="utf-8", delay=False)
            handler.setLevel(logging.INFO)
            handler.setFormatter(self._formatter)
            handler.addFilter(_PrefixFilter())
            logging.getLogger().addHandler(handler)
            self._handler = handler
            # write_one lands even if the handler attach is incomplete.
            self.write_one("buffer_baseline_session: SESSION_START reason=%s path=%s"
                           % (reason or "unknown", self.path))
            logging.info("buffer_feeder: baseline logfile attached -> %s", self.path)
            return True
        except (OSError, IOError, ValueError):
            self._handler = None
            return False

    def detach(self, reason=""):
        """Write SESSION_END, unhook and close. Idempotent."""
        if self._handler is None:
            return
        handler, self._handler = self._handler, None
        try:  # before removal, so the marker flows through the live handler
            logging.info("buffer_baseline_session: SESSION_END reason=%s", reason or "unknown")
        except Exception:
            pass
        try:
            logging.getLogger().removeHandler(handler)
        finally:
            try:
                handler.close()
            except Exception:
                pass
        logging.info("buffer_feeder: baseline logfile detached <- %s", self.path)

    def is_attached(self):
        return self._handler is not None

    def write_one(self, message):
        """Append one line even when not attached (markers outside bench mode)."""
        try:
            self._make_parent()
            now = datetime.now()  # single call: seconds and millis must agree
            stamp = now.strftime("%Y-%m-%d %H:%M:%S.") + "%03d" % (now.microsecond // 1000)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (stamp, message))
        except (OSError, IOError, ValueError):
            pass


class ToolheadSensorWorkflow:
    """Sensor-controlled toolhead loading and unloading with scoped cleanup."""

    def __init__(self, owner):
        self.owner = owner
        self.active = False

    def _error(self, message):
        name = self.owner.load_endstop_sensor or '(nicht konfiguriert)'
        return self.owner._cmd_error(
            "Druckkopfsensor '%s' (load_endstop_sensor): %s" % (name, message))

    def _present(self):
        try:
            status = self.owner._load_endstop_sensor.get_status(self.owner.reactor.monotonic())
            if not status['enabled']:
                raise ValueError('Sensor wurde waehrend des Ablaufs deaktiviert')
            return bool(status['filament_detected'])
        except Exception as exc:
            raise self._error('nicht auswertbar; Sensor-Konfiguration und '
                              'Verkabelung pruefen: %s' % exc)

    @contextmanager
    def _operation(self, gcmd, unload=False):
        o = self.owner
        if self.active:
            raise self._error('LOAD/UNLOAD laeuft bereits')
        if o._stepper_synced_to is not None:
            raise self._error('Buffer bereits synchronisiert; zuerst BUFFER_UNSYNC')
        sensor = o._load_endstop_sensor
        helper = getattr(sensor, 'runout_helper', None)
        if (sensor is None or not callable(getattr(sensor, 'get_status', None))
                or helper is None or not hasattr(helper, 'sensor_enabled')
                or not hasattr(helper, 'min_event_systime')):
            raise self._error('kein kompatibler filament_switch_sensor vorhanden; '
                              'Klipper-Sensor-Section und Namen pruefen. Ohne '
                              'Druckkopfsensor load_endstop_sensor weglassen '
                              'und LOAD_FILAMENT/UNLOAD_FILAMENT verwenden.')
        if not o._startup_grace_done:
            raise self._error('startup grace nicht abgeschlossen; erneut versuchen')
        allowed = {STATE_IDLE, STATE_AUTO, STATE_RUNOUT}
        if unload:
            allowed.update((STATE_INIT, STATE_UNLOADING, STATE_OVERFLOW, STATE_JAM))
        o._check_phase_entry('SENSOR_UNLOAD' if unload else 'SENSOR_LOAD', allowed)
        o._raise_if_locked_out(gcmd, direction=-1 if unload else 1)
        saved = (helper.sensor_enabled, helper.min_event_systime)
        self.active = True

        def finish_state():
            self.active = False
            if o._state in (STATE_LOADING_PULL, STATE_UNLOADING):
                o._set_state(STATE_IDLE)

        # Each restoration runs even if another restoration raises.
        with o.cleanup.on_exit([
                lambda: setattr(helper, 'sensor_enabled', saved[0]),
                lambda: setattr(helper, 'min_event_systime', saved[1]),
                finish_state], policy=CleanupPolicy.STRICT):
            with ExitStack() as scopes:
                try:
                    helper.min_event_systime = o.reactor.NEVER
                    helper.sensor_enabled = True
                    self._present()
                    if o._state not in (STATE_JAM, STATE_OVERFLOW):
                        o._set_state(STATE_UNLOADING if unload else STATE_LOADING_PULL)
                    # Stop inherited work before handing over either trapq.
                    o._halt_motion()
                    o.pending_stream.discard_overflow_resume(clear_interrupted_state=True)
                    self._wait(gcmd, -1 if unload else 1)
                    scopes.enter_context(o.cleanup.gcode_state_scope(policy=CleanupPolicy.STRICT))
                    scopes.enter_context(o.cleanup.sync_scope(policy=CleanupPolicy.STRICT))
                    yield
                except Exception:
                    # Stop before the scopes release SYNC; retain the original error.
                    o.cleanup.run_cleanup([
                        o._halt_motion,
                        lambda: o.pending_stream.discard_overflow_resume(
                            clear_interrupted_state=True)], policy=CleanupPolicy.BEST_EFFORT)
                    raise

    def _wait(self, gcmd, direction=1):
        o = self.owner
        deadline = o.reactor.monotonic() + o.max_feed_time
        while o._move_in_flight() or o._pending_remaining_mm > 0:
            o._raise_if_locked_out(gcmd, direction=direction)
            if o.reactor.monotonic() >= deadline:
                raise self._error('max_feed_time beim Foerdern erreicht; '
                                  'Filamentweg und Verkabelung pruefen')
            o.reactor.pause(o.reactor.monotonic() + .01)
        o._raise_if_locked_out(gcmd, direction=direction)

    def _run(self, script):
        self.owner._gcode_run_script_checked(script, from_command=True)

    def _heat(self, gcmd):
        o = self.owner
        name = gcmd.get('EXTRUDER', o.extruder_name)
        active = o.printer.lookup_object('toolhead').get_extruder().get_name()
        if name != active:
            raise self._error('EXTRUDER=%s stimmt nicht mit dem aktiven Extruder '
                              '%s ueberein; gewuenschten Extruder zuerst '
                              'aktivieren' % (name, active))
        extruder = o.printer.lookup_object(name)
        need = max(o.min_temp, extruder.get_heater().min_extrude_temp)
        target = max(need, gcmd.get_float('AUTO_HEAT_TARGET', 250., above=0.))
        window = gcmd.get_float('TEMP_WINDOW', 5., minval=0.)
        if extruder.get_status(o.reactor.monotonic())['temperature'] < need:
            self._run('SET_HEATER_TEMPERATURE HEATER=%s TARGET=%g\n'
                      'TEMPERATURE_WAIT SENSOR=%s MINIMUM=%g'
                      % (name, target, name, max(need, target - window)))
        return name, need

    def load(self, gcmd):
        o = self.owner
        with self._operation(gcmd):
            extruder, _ = self._heat(gcmd)
            if not self._present():
                try:
                    overrun = o._load_to_endstop(gcmd, o.load_fast_distance, o.load_fast_speed,
                        minimum_ratio=0., overflow_timeout=LOAD_OVERFLOW_TIMEOUT)
                except Exception as exc:
                    raise self._error('Ankunft nicht bestaetigt: %s; Filamentweg, switch_pin '
                                      'und load_fast_distance pruefen' % exc)
                offset = max(0., o.load_sensor_to_extruder - overrun)
                if overrun > o.load_sensor_to_extruder:
                    o._respond('LOAD: nominaler Sensor-Nachlauf %.2f mm uebersteigt '
                               'load_sensor_to_extruder %.2f mm'
                               % (overrun, o.load_sensor_to_extruder))
                if offset:
                    o._raise_if_locked_out(gcmd)
                    o._set_state(STATE_LOADING_PULL)
                    o._enable_stepper()
                    o._submit_move(offset, o.load_slow_speed, submit_chunk_cap=min(
                        1., o.interrupt_chunk_mm, o.max_move_chunk_mm))
                    self._wait(gcmd)
            if not self._present():
                raise self._error('Signal vor Extruder-Sync verloren; '
                                  'Filamentweg und Verkabelung pruefen')
            o._raise_if_locked_out(gcmd)
            o._set_state(STATE_LOADING_PULL)
            o.sync.sync_to_extruder(extruder)
            # Completed short moves keep HALT/HALL/JAM checks responsive.
            remaining = o.load_slow_distance
            deadline = o.reactor.monotonic() + o.max_feed_time
            while remaining > 1.e-8:
                o._raise_if_locked_out(gcmd)
                if not self._present():
                    raise self._error('Signal beim synchronen Laden verloren; '
                                      'Filamentweg und Verkabelung pruefen')
                if o.reactor.monotonic() >= deadline:
                    raise self._error('max_feed_time beim synchronen Laden erreicht')
                chunk = min(1., remaining)
                self._run('G1 E%g F%g\nM400' % (chunk, o.load_slow_speed * 60.))
                remaining -= chunk
            o._raise_if_locked_out(gcmd)
            if not self._present():
                raise self._error('Signal nach synchronem Laden verloren; '
                                  'Filamentweg und Verkabelung pruefen')
        self._run('BUFFER_AUTO_ON_IF_READY BUFFER=%s' % o.name)

    def unload(self, gcmd):
        o = self.owner
        recovery = o._state in (STATE_JAM, STATE_OVERFLOW)
        with self._operation(gcmd, unload=True):
            if self._present():
                extruder, need = self._heat(gcmd)
                o._raise_if_locked_out(gcmd, direction=-1)
                o.sync.sync_to_extruder(extruder)
                limit = gcmd.get_float('SYNC_DIST', o.unload_sync_distance, above=0.)
                retracted = elapsed = 0.

                def move(distance, speed):
                    nonlocal retracted, elapsed
                    while abs(distance) > 1.e-8:
                        o._raise_if_locked_out(gcmd, direction=-1)
                        if not self._present():
                            return False
                        if elapsed >= o.max_feed_time:
                            raise self._error('max_feed_time beim Entladen erreicht; '
                                              'Filamentweg und switch_pin pruefen')
                        chunk = min(1., abs(distance))
                        if distance < 0:
                            chunk = min(chunk, limit - retracted)
                            if chunk <= 1.e-8:
                                raise self._error(
                                    'Sensor nach SYNC_DIST=%g mm Rueckzug noch belegt; '
                                    'Filamentweg, switch_pin/Polaritaet und Verkabelung '
                                    'pruefen' % limit)
                            chunk = -chunk
                            retracted -= chunk
                        else:
                            o._raise_if_locked_out(gcmd)
                        started = o.reactor.monotonic()
                        self._run('G1 E%g F%g\nM400' % (chunk, speed * 60.))
                        elapsed += o.reactor.monotonic() - started
                        distance -= chunk
                    o._raise_if_locked_out(gcmd, direction=-1)
                    return self._present()

                cycles = gcmd.get_int('TIP_CYCLES', 6, minval=0)
                if recovery:
                    cycles = 0
                speed = gcmd.get_float('TIP_SPEED', 20., above=0.)
                for _ in range(cycles):
                    if not move(gcmd.get_float('TIP_PUSH', 8., above=0.), speed):
                        break
                    if not move(-gcmd.get_float('TIP_PULL', 14., above=0.), speed):
                        break
                if self._present() and gcmd.get_int('USE_COOLING_MOVE', 1, minval=0, maxval=1):
                    cool = max(need, gcmd.get_float('COOL_TEMP', 170., above=0.))
                    maximum = max(cool + 1., gcmd.get_float('COOL_TEMP_MAX', cool + 10., above=0.))
                    self._run('SET_HEATER_TEMPERATURE HEATER=%s TARGET=%g\n'
                              'TEMPERATURE_WAIT SENSOR=%s MINIMUM=%g MAXIMUM=%g'
                              % (extruder, cool, extruder, need, maximum))
                if self._present():
                    move(-gcmd.get_float('TIP_FINAL_RETRACT', 50., above=0.),
                         gcmd.get_float('TIP_FINAL_SPEED', 50., above=0.))
                if self._present():
                    move(-limit, gcmd.get_float('FAST_SPD', o.unload_fast_speed, above=0.))
                o._unsync_if_synced()
            o._raise_if_locked_out(gcmd, direction=-1)
            self._run('BUFFER_UNLOAD_PHASE3 BUFFER=%s MAX_DISTANCE=%g SPEED=%g' % (
                o.name, gcmd.get_float('MAX_DISTANCE', o.unload_fast_max, above=0.),
                o.unload_phase3_speed))
        o._respond('UNLOAD abgeschlossen (Druckkopfsensor frei)')


class WorkflowsMixin:
    """Operator workflows and diagnostics inherited by BufferFeeder."""

    def _respond(self, message):
        # No M117: run_script would re-acquire the gcode mutex and deadlock when
        # called from a command handler.
        logging.info("buffer_feeder: %s", message)
        try:
            self.printer.lookup_object('gcode').respond_info("BufferFeeder: %s" % message)
        except Exception:
            pass

    def _run_command(self, script):
        self._gcode_run_script_checked(script, from_command=True)

    def _active_extruder_name(self):
        return self.printer.lookup_object('toolhead').get_extruder().get_name()

    def _selected_extruder(self, gcmd):
        """EXTRUDER= (default: assigned), refused unless it is the active one."""
        name = gcmd.get('EXTRUDER', self.extruder_name)
        active = self._active_extruder_name()
        if name != active:
            raise self._cmd_error("EXTRUDER=%s differs from active extruder %s" % (name, active))
        return name

    def _debug_event(self, key, message, *args, level=logging.INFO, min_interval=1.0):
        """Rate-limited event tracing controlled by buffer_debug_events."""
        if not self.buffer_debug_events:
            return
        try:
            now = self.reactor.monotonic()
        except Exception:
            now = None
        if min_interval and now is not None:
            last = self._debug_event_last.get(key)
            if last is not None and (now - last) < min_interval:
                return
            self._debug_event_last[key] = now
        logging.log(level, "buffer_event[%s]: " + message, key, *args)

    def _tick_debug_metrics(self, eventtime):
        if not self.buffer_debug_metrics or (eventtime - self._last_metrics_log_time) < 1.0:
            return
        target_speed = self._compute_target_feed_speed()
        flow = self.velocity_tracker.get_volumetric_flow()
        hall1_persist = ("%.2fs" % (self.reactor.monotonic() - self._hall1_active_since)
                         if self._hall1_active_since is not None else "off")
        logging.info(
            "buffer_metrics: state=%s hall=[H3:%s H2:%s H1:%s] tracker_vel=%.1fmm/s "
            "flow=%.1fmm3/s high_flow=%s ready=%s target_speed=%.1fmm/s "
            "pending_remaining=%.1fmm hall1_persist=%s", self._state,
            'on' if self.hall_empty else 'off', 'on' if self.hall_full else 'off',
            'on' if self.hall_overflow else 'off', self.velocity_tracker.get_velocity(), flow,
            self._is_high_flow_active(flow), self.velocity_tracker.is_ready(),
            target_speed, self._pending_remaining_mm, hall1_persist)
        self._last_metrics_log_time = eventtime

    cmd_BUFFER_STATE_DUMP_help = "Dump full buffer_feeder state to console"

    def cmd_BUFFER_STATE_DUMP(self, gcmd):
        lines = ["---- BUFFER STATE ----", "state              = %s" % self._state,
            "hall_empty (HALL3) = %s" % self.hall_empty, "hall_full  (HALL2) = %s" % self.hall_full,
            "hall_overflow(HALL1)= %s" % self.hall_overflow,
            "entrance_detected  = %s" % self.entrance_detected,
            "feed_button        = %s" % self.feed_button_pressed,
            "retract_button     = %s" % self.retract_button_pressed,
            "continuous_feed    = %s dir=%d" % (self._continuous_feed,
                                                self._continuous_feed_direction),
            "pending_remaining  = %.1f mm" % self._pending_remaining_mm,
            "feed_distance_acc  = %.1f mm" % self._feed_distance_accumulator,
            "accumulated total  = %.1f mm" % self._accumulated_feed_distance,
            "commanded_pos      = %.1f mm" % self._commanded_pos,
            "print_running      = %s" % self._print_running,
            "bang_bang_suspended= %s" % self._bang_bang_suspended,
            "auto_off_by_user   = %s" % self._auto_off_by_user,
            "cooldown_deadline  = %s" % (self._cooldown_deadline,),
            "halt_requested     = %s" % self._halt_requested,
            "jam_active         = %s" % self._jam_active,
            "overflow overlay  = active=%s enabled=%s" % (
                self._fault_overflow, self.use_overflow_overlay),
            "runout_follow      = %s ref=%s" % (self._runout_follow_active,
                                                self._runout_filament_ref),
            "runout_recov_pending= %s (RESUME will grip+fill if armed)"
            % self._runout_recovery_pending,
            "macro_state_saved  = %s (buffer_feeder_op_%s slot consumable)"
            % (self._macro_state_saved, self.name),
            "synced_to_extruder = %s" % self._stepper_synced_to,
            "debug_flags        = events=%s metrics=%s" % (
                self.buffer_debug_events, self.buffer_debug_metrics),
            "post_full_bias_clamp= %s" % self._post_full_bias_clamp,
            "post_full_h3_since = %s" % (self._post_full_h3_since,),
            "post_full_recovery = %.3fs" % max(
                0.0, self._post_full_recovery_until - self.reactor.monotonic()),
            "benchmark_mode     = active=%s left=%.1fs reason=%s" % (
                self._benchmark_mode_active(), self._benchmark_mode_remaining(),
                self._benchmark_mode_reason or '-'),
            "print_phase        = %s seen_extrusion=%s guard_left=%.3fs reason=%s" % (
                self._refresh_print_phase(self.reactor.monotonic()), self._print_extrusion_seen,
                self._critical_action_guard_remaining(self.reactor.monotonic()),
                (self._critical_action_guard_reason or '-')),
            "guard_config       = strict_start=%s critical_action=%.3fs conservative=%s" % (
                self.strict_print_start_guard, self.critical_action_guard_s,
                self.buffer_conservative_mode),
            "measure_load       = active=%s feeding=%s dist=%.1f mm" % (
                self._measure_load_active, self._measure_feeding, self._measure_load_distance),
            "click_count        = feed=%d retract=%d" % (
                self._click_count[BUTTON_FEED], self._click_count[BUTTON_RETRACT]),
            "---- END STATE ----"]
        respond = self.printer.lookup_object('gcode').respond_info
        for line in lines:
            respond(line)

    # --- Benchmark mode -----------------------------------------------------

    def _benchmark_mode_remaining(self, eventtime=None):
        if eventtime is None:
            eventtime = self.reactor.monotonic()
        return max(0.0, self._benchmark_mode_until - eventtime)

    def _benchmark_mode_active(self, eventtime=None):
        if eventtime is None:
            eventtime = self.reactor.monotonic()
        if self._benchmark_mode_until <= 0.0:
            return False
        if eventtime < self._benchmark_mode_until:
            return True
        expired_reason = self._benchmark_mode_reason or "timer_expired"
        self._benchmark_mode_until = 0.0
        self._benchmark_mode_reason = ""
        self._baseline_logfile.detach(reason="expired_was_%s" % expired_reason)
        self._debug_event('bench_mode_off', "benchmark mode expired (was: %s)",
                          expired_reason, min_interval=0.0)
        return False

    def _set_benchmark_mode(self, enabled, duration_s=None, reason="", notify=True):
        now = self.reactor.monotonic()
        was_active = self._benchmark_mode_until > 0.0
        if enabled:
            duration_s = max(float(DEFAULT_BENCHMARK_MODE_S if duration_s is None
                                   else duration_s), 0.0)
        self._benchmark_mode_until = now + duration_s if enabled else 0.0
        self._benchmark_mode_reason = (reason or "manual") if enabled else ""
        self._hall2_start_time = None
        self._hall3_start_time = None
        self._hall3_drop_since = None
        if enabled:
            self._baseline_logfile.attach(reason=self._benchmark_mode_reason)
            self._debug_event('bench_mode_on', "benchmark mode enabled for %.1fs reason=%s",
                              duration_s, self._benchmark_mode_reason, min_interval=0.0)
            if notify:
                self._respond("Benchmark mode enabled for %.0fs — JAM/CLOG detection "
                              "suppressed" % duration_s)
        elif was_active:
            off_reason = reason or "manual"
            self._debug_event('bench_mode_off', "benchmark mode disabled reason=%s",
                              off_reason, min_interval=0.0)
            self._baseline_logfile.detach(reason=off_reason)
            if notify:
                self._respond("Benchmark mode disabled — JAM/CLOG detection restored")

    cmd_BUFFER_BENCH_MODE_help = ("Enable/disable benchmark mode with auto-expiry. "
                                  "Suppresses JAM/CLOG detection for bench runs.")

    def cmd_BUFFER_BENCH_MODE(self, gcmd):
        enable = bool(gcmd.get_int('ENABLE', 1, minval=0, maxval=1))
        duration_s = (gcmd.get_float('DURATION', DEFAULT_BENCHMARK_MODE_S, above=0.0)
                      if enable else None)
        reason = gcmd.get('REASON', None)
        self._set_benchmark_mode(
            enabled=enable, duration_s=duration_s,
            reason=reason or ('gcode_enable' if enable else 'gcode_disable'), notify=True)

    cmd_BUFFER_BENCHMARK_MARK_help = (
        "Write a stable benchmark marker into klippy.log. "
        "EVENT={SUITE_START|SUITE_END|CASE_START|CASE_END|MEASURE_START|MEASURE_END}")

    def cmd_BUFFER_BENCHMARK_MARK(self, gcmd):
        event = (gcmd.get('EVENT', '') or '').upper()
        if event not in ('SUITE_START', 'SUITE_END', 'CASE_START', 'CASE_END',
                         'MEASURE_START', 'MEASURE_END'):
            raise self._cmd_error("BUFFER_BENCHMARK_MARK: invalid EVENT=%r" % event)
        parts = ['BFX_' + event]
        for param, key in (('CASE_ID', 'id'), ('FLOW', 'flow'), ('DURATION', 'duration'),
                           ('SPEED', 'speed'), ('GAIN', 'gain'), ('FLOOR', 'floor'),
                           ('HIGHFLOW', 'highflow'), ('CASES', 'cases')):
            value = gcmd.get(param, None)
            if value is not None:
                parts.append("%s=%s" % (key, value))
        rendered = " ".join(parts)
        logging.info("buffer_benchmark: %s", rendered)
        # SUITE/CASE markers fire outside bench mode: write them to the file directly.
        if not self._baseline_logfile.is_attached():
            self._baseline_logfile.write_one("buffer_benchmark: " + rendered)

    def _baseline_prep_direction(self):
        if self.hall_overflow or self.hall_full:
            return -1
        return 1 if self.hall_empty else 0

    cmd_BUFFER_PREP_BASELINE_help = (
        "Bring buffer into neutral sensor zone for bench tests. "
        "Feeds from H3 or retracts from H2/H1 in small chunks until all halls are off.")

    def cmd_BUFFER_PREP_BASELINE(self, gcmd):
        chunk_mm = gcmd.get_float('CHUNK_MM', 5.0, above=0.0)
        speed = gcmd.get_float('SPEED', self.manual_speed, above=0.0)
        max_distance = gcmd.get_float('MAX_DISTANCE', 200.0, above=0.0)
        settle_s = gcmd.get_int('SETTLE_MS', 150, minval=0) / 1000.0
        if self._state in BUSY_PHASE_STATES:
            raise self._cmd_error("BUFFER_PREP_BASELINE rejected — feeder busy "
                                  "(state=%s)" % self._state)
        self._raise_if_jam()
        self._continuous_feed = False  # no stale auto/manual continuation
        self.pending_stream.finish()
        moved = 0.0
        while moved < max_distance:
            direction = self._baseline_prep_direction()
            if direction == 0:
                self._set_state(STATE_IDLE)
                self._respond("BASELINE_PREP: neutral zone reached after %.1f mm "
                              "(H3=%s H2=%s H1=%s)" % (
                                  moved, self.hall_empty, self.hall_full, self.hall_overflow))
                return
            self._set_state(STATE_MANUAL_FEED if direction > 0 else STATE_MANUAL_RETRACT)
            # stepcompress c=21 race: watchdog anchors keep lme slightly ahead, so
            # clamp it to mcu_now when nothing is genuinely in flight. No
            # submit_chunk_cap: split pending streams hang in MANUAL_FEED here.
            mcu_now = self.stepper.get_mcu().estimated_print_time(self.reactor.monotonic())
            if not self._move_in_flight() and self._last_move_end_time > mcu_now:
                self._last_move_end_time = mcu_now
            self._submit_move(direction * chunk_mm, speed)
            self._wait_for_move_drain_allowing_lockout()
            moved += chunk_mm
            if settle_s > 0:
                self.reactor.pause(self.reactor.monotonic() + settle_s)
        self._set_state(STATE_IDLE)
        raise self._cmd_error(
            "BUFFER_PREP_BASELINE failed — no neutral zone after %.1f mm (H3=%s H2=%s H1=%s)"
            % (moved, self.hall_empty, self.hall_full, self.hall_overflow))

    cmd_BUFFER_BASELINE_RUN_help = (
        "Constant-flow buffer baseline (home, heat, park, timed extrusion) "
        "with guaranteed restore of JAM_ACTION, gain, debug flags and bench mode")
    cmd_BUFFER_RUN_BASELINE_help = cmd_BUFFER_BASELINE_RUN_help

    def cmd_BUFFER_BASELINE_RUN(self, gcmd):
        # A generated baseline suite is itself a virtual SD job.
        state = self._get_print_stats_state()
        if state in ('printing', 'paused'):
            sd = self.printer.lookup_object('virtual_sdcard', False)
            if state == 'paused' or not sd or not sd.is_cmd_from_sd():
                raise self._cmd_error("BUFFER_BASELINE_RUN: finish or cancel the print first")
        active = self._active_extruder_name()
        if active != self.extruder_name:
            raise self._cmd_error(
                "BUFFER_BASELINE_RUN: gewuenschten Extruder zuerst aktivieren: %s (aktiv: %s)"
                % (self.extruder_name, active))
        case_id = gcmd.get('CASE_ID', 'adhoc')
        temp = gcmd.get_float('TEMP', 250.)
        flow = gcmd.get_float('FLOW', 30., above=0.)
        duration = gcmd.get_float('DURATION', 60., above=0.)
        x, y, z = (gcmd.get_float(axis, default)
                   for axis, default in (('X', 160.), ('Y', 160.), ('Z', 200.)))
        chunk_e = gcmd.get_float('CHUNK_E', 100., above=0.)
        travel_f = gcmd.get_float('TRAVEL_F', 12000.)
        default_diameter = gcmd.get_float('DEFAULT_FILAMENT_DIAMETER', 1.75, above=0.)
        diameter = gcmd.get_float('FILAMENT_DIAMETER', default_diameter, above=0.)
        prep = (gcmd.get_float('PREP_CHUNK_MM', 5.), gcmd.get_float('PREP_SPEED', 15.),
                gcmd.get_float('PREP_MAX_DISTANCE', 200.), gcmd.get_int('PREP_SETTLE_MS', 150))
        tail_duration = gcmd.get_float('TAIL_DURATION', 2.0)
        gain = gcmd.get_float('HALL3_DEMAND_GAIN', 1.5)
        e_rate = flow / (math.pi * (diameter / 2.0) ** 2)
        total_e = e_rate * duration
        tail_e = e_rate * tail_duration
        feedrate = e_rate * 60.0
        if not all(math.isfinite(v) for v in (
                temp, flow, duration, x, y, z, chunk_e, travel_f, diameter,
                prep[0], prep[1], prep[2], tail_duration, gain,
                e_rate, total_e, tail_e, feedrate)):
            raise self._cmd_error("BUFFER_BASELINE_RUN: numeric parameters must be finite")
        overrides = ["%s=%s" % (key, gcmd.get(key, None)) for key in (
            'SPEED', 'ACCEL', 'FEED_SPEED_GAIN', 'MIN_FEED_FLOOR', 'HIGH_FLOW_MM3S',
                'INTERRUPT_CHUNK_MM', 'CHUNK_MM', 'LEAD_TIME', 'FILAMENT_DIAMETER')
            if gcmd.get(key, None) is not None]
        prev_jam = self.jam_action
        prev_print_running = self._print_running
        prev_diameter = self.filament_diameter
        prev_gain = self.hall3_demand_gain
        prev_debug = (int(bool(self.buffer_debug_events)), int(bool(self.buffer_debug_metrics)))

        run = self._run_command

        def buffer_cmd(command, args=''):
            run("%s BUFFER=%s%s" % (command, self.name, ' ' + args if args else ''))

        def extrude(total):
            full = int(total // chunk_e)
            remainder = total - full * chunk_e
            for length in [chunk_e] * full + ([remainder] if remainder > 0.001 else []):
                run("G1 E%g F%g" % (length, feedrate))

        def restore(command):
            return lambda: self.printer.lookup_object('gcode').run_script_from_command(command)

        def restore_runout_and_diameter():
            self._print_running = prev_print_running
            if gcmd.get('FILAMENT_DIAMETER', None) is not None:
                self.filament_diameter = prev_diameter
                self.velocity_tracker.set_filament_diameter(prev_diameter)

        auto_pending = False

        def stop_interrupted_auto():
            if auto_pending:
                # AUTO_OFF clears recovery flags. Preserve a new JAM or OVERFLOW.
                self._full_reset_to_idle(label="BASELINE", sticky_auto_off=True,
                                         preserve_lockout=True)

        run("SAVE_GCODE_STATE NAME=buffer_baseline_run")
        try:
            run("G90")
            run("M83")
            self._respond("BASELINE: start flow=%.1fmm^3/s duration=%.0fs e_rate=%.2fmm/s "
                          "hall3_demand_gain=%.3f" % (flow, duration, e_rate, gain))
            buffer_cmd("BUFFER_SET", "DEBUG_EVENTS=1 DEBUG_METRICS=1")
            buffer_cmd("BUFFER_BENCH_MODE",
                       "ENABLE=1 DURATION=%g REASON=baseline_run" % (duration + 900.0))
            # A spurious JAM would PAUSE and tear down bench mode mid-suite.
            buffer_cmd("BUFFER_SET", "JAM_ACTION=NONE")
            buffer_cmd("BUFFER_SET", "HALL3_DEMAND_GAIN=%.3f" % gain)
            if self._jam_active:
                buffer_cmd("BUFFER_CLEAR_JAM")
            buffer_cmd("DISABLE_RUNOUT_SENSOR")  # no print-only JAM/runout guards
            if overrides:
                buffer_cmd("BUFFER_SET", " ".join(overrides))
            toolhead = self.printer.lookup_object('toolhead')
            status = toolhead.get_status(self.reactor.monotonic())
            if 'xyz' not in status.get('homed_axes', '').lower():
                run("G28")
            run("M109 S%g" % temp)
            run("G1 X%g Y%g Z%g F%g" % (x, y, z, travel_f))
            buffer_cmd("BUFFER_PREP_BASELINE",
                       "CHUNK_MM=%g SPEED=%g MAX_DISTANCE=%g SETTLE_MS=%d" % prep)
            buffer_cmd("BUFFER_STATE_DUMP")
            auto_pending = True
            buffer_cmd("BUFFER_AUTO_ON_IF_READY")
            buffer_cmd("BUFFER_STATE_DUMP")
            buffer_cmd("BUFFER_BENCHMARK_MARK", "EVENT=MEASURE_START CASE_ID=%s" % case_id)
            extrude(total_e)
            run("M400")
            buffer_cmd("BUFFER_BENCHMARK_MARK", "EVENT=MEASURE_END CASE_ID=%s" % case_id)
            buffer_cmd("BUFFER_AUTO_OFF", "ABORT_WORKFLOW=0")
            auto_pending = False
            if tail_duration > 0 and tail_e > 0.001:
                extrude(tail_e)
            run("M400")
            buffer_cmd("BUFFER_WAIT_IDLE")
            buffer_cmd("BUFFER_STATE_DUMP")
        finally:
            jam_restore = (
                (lambda: setattr(self, 'jam_action', prev_jam))
                if ' ' in prev_jam
                else restore("BUFFER_SET BUFFER=%s JAM_ACTION=%s" % (self.name, prev_jam or 'NONE')))
            # Best-effort: every restore runs and none masks the original error.
            if not self.cleanup.run_cleanup([
                    stop_interrupted_auto,
                    restore_runout_and_diameter,
                    jam_restore,
                    restore("BUFFER_SET BUFFER=%s HALL3_DEMAND_GAIN=%.3f" % (self.name, prev_gain)),
                    restore("BUFFER_SET BUFFER=%s DEBUG_EVENTS=%d DEBUG_METRICS=%d"
                            % ((self.name,) + prev_debug)),
                    restore("BUFFER_BENCH_MODE BUFFER=%s ENABLE=0" % self.name),
                    restore("RESTORE_GCODE_STATE NAME=buffer_baseline_run")],
                    policy=CleanupPolicy.BEST_EFFORT):
                self._respond("BASELINE: Restore unvollstaendig — klippy.log pruefen")
        self._respond("BASELINE: fertig flow=%.1fmm^3/s duration=%.0fs" % (flow, duration))

    # --- LOAD ---------------------------------------------------------------

    def _min_extrude_temp(self, extruder_name):
        try:
            heater = self.printer.lookup_object(extruder_name).get_heater()
            min_extrude = float(heater.min_extrude_temp)
        except Exception:
            try:
                settings = self.printer.lookup_object('configfile').get_status(
                    self.reactor.monotonic())['settings']
                min_extrude = float(settings[extruder_name].get('min_extrude_temp', 170.))
            except Exception:
                min_extrude = 170.
        return min_extrude

    def _ensure_hotend_heated(self, extruder_name, heat_to, temp_window):
        """Heat to satisfy both min_temp and Klipper's min_extrude_temp."""
        need = max(self.min_temp, self._min_extrude_temp(extruder_name))
        temp = self._hotend_temp(extruder_name)
        if temp >= need:
            return
        # "Warm enough" (target - window) instead of M109's exact settling.
        target = max(heat_to, need)
        wait_min = max(need, target - temp_window)
        self._gcode_run_script_checked(
            "M118 Hotend zu kalt (%d/%d C) - heize automatisch auf %d C (weiter ab %d C)\n"
            "SET_HEATER_TEMPERATURE HEATER=%s TARGET=%g\n"
            "TEMPERATURE_WAIT SENSOR=%s MINIMUM=%g"
            % (temp, need, target, wait_min, extruder_name, target, extruder_name, wait_min),
            from_command=True)

    cmd_BUFFER_LOAD_FILAMENT_help = "LOAD_FILAMENT workflow. EXTRUDER= AUTO_HEAT_TARGET= ALLOW_DISTANCE=1"

    def cmd_BUFFER_LOAD_FILAMENT(self, gcmd):
        if self._load_endstop_sensor is not None:
            return self.toolhead_sensor.load(gcmd)
        extruder_name = gcmd.get('EXTRUDER', self.extruder_name)
        if extruder_name != self._active_extruder_name():
            raise self._cmd_error(
                'LOAD: gewuenschten Extruder zuerst aktivieren: %s' % extruder_name)
        if not gcmd.get_int('ALLOW_DISTANCE', 0, minval=0, maxval=1):
            raise self._cmd_error('LOAD: no load_endstop_sensor. Use LOAD_FILAMENT for distance mode.')
        if not self._startup_grace_done:
            raise self._cmd_error('LOAD: sensors still settling, retry after startup')
        if self._stepper_synced_to is not None:
            raise self._cmd_error('LOAD: call BUFFER_UNSYNC first')
        self._raise_if_jam()
        self._check_phase_entry('LOAD', {STATE_IDLE, STATE_AUTO, STATE_RUNOUT, STATE_OVERFLOW})
        heat_to = gcmd.get_float('AUTO_HEAT_TARGET', 250., above=0.)
        temp_window = gcmd.get_float('TEMP_WINDOW', 5., minval=0.)
        self._ensure_hotend_heated(extruder_name, heat_to, temp_window)
        if self.load_fast_distance == 1000.0:
            self._respond("⚠ load_fast_distance ist noch Default 1000mm — vor erstem LOAD "
                          "bitte mit MEASURE_LOAD_START kalibrieren (siehe README).")

        run = self._run_command
        with self.cleanup.gcode_state_scope(policy=CleanupPolicy.STRICT):
            if self.hall_overflow:
                self._respond("LOAD: Buffer ueberfuellt (HALL1 aktiv) — skip Phase 1")
            elif self.hall_full:
                self._respond("LOAD: Buffer voll (HALL2 aktiv) — skip Phase 1")
            else:
                self._respond("LOAD Phase 1/3: Feeder schiebt Filament bis kurz vor den "
                              "Toolhead (%d mm @ %d mm/s)"
                              % (self.load_fast_distance, self.load_fast_speed))
                run("BUFFER_LOAD_PHASE1 BUFFER=%s" % self.name)
            self._respond("LOAD Phase 2/3: Feeder fuellt Buffer bis HALL2 (max %d mm)"
                          % self.load_buffer_max)
            # 1s stable HALL2 (or HALL1) filters bowden spikes on repeated LOAD.
            run("BUFFER_LOAD_PHASE3 BUFFER=%s STABLE_TIMEOUT=1 OVERFLOW_OK=1 "
                "CHUNK_DISTANCE=50" % self.name)
            self._respond("LOAD Phase 3/3: Extruder + Buffer-Stepper synchron — %d mm @ %g mm/s"
                          % (self.load_slow_distance, self.load_slow_speed))
            run("BUFFER_LOAD_SYNCED BUFFER=%s EXTRUDER=%s DISTANCE=%g SPEED=%g" % (
                self.name, extruder_name, self.load_slow_distance, self.load_slow_speed))
            # IF_READY: live sensor check, never raises on HALL1.
            run("BUFFER_AUTO_ON_IF_READY BUFFER=%s" % self.name)
        self._respond("LOAD abgeschlossen — Filament ist im Hotend, Buffer-Sync entkoppelt")

    cmd_BUFFER_LOAD_PHASE1_help = "LOAD Phase 1 — feeder alone fast to toolhead. DISTANCE=mm"

    def cmd_BUFFER_LOAD_PHASE1(self, gcmd):
        if self._stepper_synced_to is not None:
            raise self._cmd_error(
                "LOAD_PHASE1 rejected: buffer synced to '%s'; call BUFFER_UNSYNC first"
                % self._stepper_synced_to)
        self._halt_requested = False  # ack any stale console HALT
        allowed = {STATE_IDLE, STATE_AUTO, STATE_RUNOUT, STATE_LOADING_PULL}
        if self._load_endstop_sensor is not None and self._load_endstop_present():
            # Repeated LOAD may start with endstop and HALL1 active: skip without
            # motion or releasing the lockout. Must precede _raise_if_locked_out.
            self._raise_if_jam()
            self._check_phase_entry('LOAD_PHASE1', allowed | {STATE_OVERFLOW})
            self._halt_motion()
            self.pending_stream.discard_overflow_resume(clear_interrupted_state=True)
            self._wait_for_move_drain_allowing_lockout()
            self._respond('LOAD: endstop already active - skip fast load')
            return
        self._raise_if_locked_out(gcmd)
        self._check_phase_entry('LOAD_PHASE1', allowed)
        distance = gcmd.get_float('DISTANCE', self.load_fast_distance, above=0.)
        speed = gcmd.get_float('SPEED', self.load_fast_speed, above=0.)
        # Drain inherited feed so residual motion does not extend Phase 1.
        self._continuous_feed = False
        self._wait_for_move_done(gcmd)
        if self._load_endstop_sensor is not None:
            self._load_to_endstop(gcmd, distance, speed)
            return
        self._set_state(STATE_LOADING_PULL)
        self._enable_stepper()
        try:
            self._submit_move(+distance, speed)
            # Pause-and-resume on HALL1 instead of aborting.
            self._wait_for_move_done_resume_on_overflow(gcmd)
        except Exception:
            self.pending_stream.discard_overflow_resume(clear_interrupted_state=True)
            self._halt_motion()
            # Release only our own phase state; never stomp JAM/OVERFLOW.
            if self._state == STATE_LOADING_PULL:
                self._set_state(STATE_IDLE)
            raise
        self._set_state(STATE_IDLE)

    def _load_endstop_present(self):
        try:
            status = self._load_endstop_sensor.get_status(self.reactor.monotonic())
            if not status['enabled']:
                raise self._cmd_error('load endstop sensor disabled')
            return status['filament_detected']
        except Exception as exc:
            raise self._cmd_error('load endstop sensor unavailable: %s' % exc)

    def _load_to_endstop(self, gcmd, distance, speed, minimum_ratio=0.9, overflow_timeout=0.):
        if self._load_endstop_present():
            self._respond('LOAD: endstop already active - skip fast load')
            return 0.0
        monitor = LoadEndstopMonitor(self, self._load_endstop_sensor, distance,
                                     minimum_ratio=minimum_ratio, overflow_timeout=overflow_timeout)
        self._set_state(STATE_LOADING_PULL)
        self._load_endstop_move = monitor

        def submit(length):
            # Cap first and resumed chunks.
            self._submit_move(length, speed, submit_chunk_cap=min(3., self.interrupt_chunk_mm))

        def pause():
            self.reactor.pause(self.reactor.monotonic() + 0.01)

        try:
            submit(monitor.maximum)
            while True:
                # Only the sensor workflow permits a bounded HALL1 pause.
                if overflow_timeout:
                    self._raise_if_locked_out(gcmd, direction=-1)
                    self._raise_if_jam()
                    if self.hall_overflow and monitor.overflow_since is None:
                        self._enter_overflow()
                    if not self.hall_overflow and monitor.overflow_since is not None:
                        self._exit_overflow()
                    monitor.poll(self.reactor.monotonic())
                    if monitor.error is not None:
                        raise self._cmd_error(monitor.error)
                    if monitor.overflow_since is not None:
                        pause()
                        continue
                    if monitor.resume_needed:
                        if self._move_in_flight():
                            pause()
                            continue
                        monitor.resume_needed = False
                        remaining = monitor.remaining_distance()
                        if monitor.detected_distance is None and remaining > 0:
                            self._stepcompress_primed = False
                            self._needs_overflow_prime = False
                            self._enable_stepper()
                            self._set_state(STATE_LOADING_PULL)
                            self._respond('LOAD: HALL1 frei — Schnellladen wird fortgesetzt')
                            submit(remaining)
                self._raise_if_locked_out(gcmd)
                monitor.poll(self.reactor.monotonic())
                if not self._move_in_flight() and self._pending_remaining_mm <= 0:
                    break
                pause()
            if monitor.error is not None:
                raise self._cmd_error(monitor.error)
            if monitor.detected_distance is None:
                raise self._cmd_error('load endstop not reached within %.2f mm' % monitor.maximum)
            self._respond('LOAD: endstop reached at %.2f mm (expected %.2f..%.2f)' % (
                monitor.detected_distance, monitor.minimum, monitor.maximum))
            mcu_now = self.stepper.get_mcu().estimated_print_time(self.reactor.monotonic())
            return max(0.0, monitor.distance_at(mcu_now) - monitor.detected_distance)
        except Exception:
            self._halt_motion()
            # An aborted sensor load must never resume on a later HALL1-clear.
            self.pending_stream.discard_overflow_resume(clear_interrupted_state=True)
            raise
        finally:
            self._load_endstop_move = None
            if self._state == STATE_LOADING_PULL:
                self._set_state(STATE_IDLE)

    cmd_BUFFER_LOAD_PHASE3_help = (
        "LOAD Phase 3 — feed until HALL2 or MAX_DISTANCE. Optional: STABLE_TIMEOUT "
        "(s, 0=instant), OVERFLOW_OK (0/1, treat stable HALL1 as success), "
        "CHUNK_DISTANCE (mm per tick chunk).")

    def cmd_BUFFER_LOAD_PHASE3(self, gcmd):
        self._halt_requested = False
        # Parse first: OVERFLOW_OK decides the lockout check (P7-8/9).
        max_distance = gcmd.get_float('MAX_DISTANCE', self.load_buffer_max, above=0.)
        speed = gcmd.get_float('SPEED', self.feed_speed, above=0.)
        stable_timeout = gcmd.get_float('STABLE_TIMEOUT', 0.0, minval=0.)
        overflow_ok = bool(gcmd.get_int('OVERFLOW_OK', 0, minval=0, maxval=1))
        chunk_distance = gcmd.get_float('CHUNK_DISTANCE', 10.0, above=0.)
        self._raise_if_jam()  # JAM is absolute
        if not overflow_ok and (self._state == STATE_OVERFLOW
                                or self._is_hall1_active(Hall1Context.PHASE3_ENTRY)):
            raise self._cmd_error(
                "BufferFeeder: HALL1 OVERFLOW active — aborting. Clear overflow, then retry. "
                "(UNLOAD is allowed; use OVERFLOW_OK=1 for stable-exit semantics.)")
        allowed = {STATE_IDLE, STATE_AUTO, STATE_RUNOUT, STATE_LOADING_PUSH}
        if overflow_ok:
            allowed.add(STATE_OVERFLOW)
        self._check_phase_entry('LOAD_PHASE3', allowed)
        self._continuous_feed = False
        self._wait_for_move_done(gcmd, allow_overflow=overflow_ok)
        self._load_phase3_distance = 0.0
        self._load_phase3_max_distance = max_distance
        self._load_phase3_speed = speed
        self._load_phase3_stable_timeout = stable_timeout
        self._load_phase3_overflow_ok = overflow_ok
        self._load_phase3_chunk_distance = chunk_distance
        self._clear_phase3_trackers()
        if overflow_ok:
            # Drop interrupted-move state so _exit_overflow cannot resume it.
            self.pending_stream.discard_overflow_resume(
                clear_interrupted_state=True, clear_motion_details=True, clear_follow=True)
            # A stale overlay flag would end the wait below as a silent success.
            self._fault_overflow = False
        logging.info("buffer_feeder: P3 start threshold=%.1fs overflow_ok=%s "
                     "chunk=%.1f hall1=%s hall2=%s state=%s", stable_timeout, overflow_ok,
                     chunk_distance, self.hall_overflow, self.hall_full, self._state)
        self._enable_stepper()
        self._set_state(STATE_LOADING_PUSH)
        self._start_continuous_motion(+1, speed, self.max_feed_time)
        # Overlay mode keeps the state on HALL1, so the flag also ends the wait.
        while (self._state == STATE_LOADING_PUSH
               and not (self.use_overflow_overlay and self._fault_overflow)):
            self.reactor.pause(self.reactor.monotonic() + 0.1)
        # Convert an overlay abort to lockout, else the tick keeps feeding (zombie).
        if (self.use_overflow_overlay and self._fault_overflow
                and self._state == STATE_LOADING_PUSH):
            self._set_state(STATE_OVERFLOW)
        if self._halt_requested:  # HALT and JAM stay absolute with overflow_ok
            self._halt_requested = False
            raise self._cmd_error("BufferFeeder: HALT requested — aborting workflow")
        self._raise_if_jam()
        if not overflow_ok:
            self._raise_if_locked_out(gcmd)

    def _clear_phase3_trackers(self):
        self._load_phase3_hall_full_since = self._load_phase3_hall_full_drop_since = None
        self._load_phase3_hall_overflow_since = self._load_phase3_hall_overflow_drop_since = None

    def _update_dwell_timer(self, active, since_attr, drop_attr, eventtime):
        """Return the stable dwell while active, else None. Dropouts shorter than
        STABLE_DROP_GRACE (bowden spring flicker) keep the clock running."""
        since = getattr(self, since_attr)
        if active:
            setattr(self, drop_attr, None)
            if since is None:
                since = eventtime
                setattr(self, since_attr, since)
            return eventtime - since
        if since is not None:
            dropped = getattr(self, drop_attr)
            if dropped is None:
                setattr(self, drop_attr, eventtime)
            elif eventtime - dropped >= STABLE_DROP_GRACE:
                setattr(self, since_attr, None)
                setattr(self, drop_attr, None)
        return None

    def _load_phase3_tick(self, eventtime):
        threshold = self._load_phase3_stable_timeout
        dwell = self._update_dwell_timer(
            self.hall_full, '_load_phase3_hall_full_since',
            '_load_phase3_hall_full_drop_since', eventtime)
        if dwell is not None and dwell >= threshold:
            self._exit_phase3_stable(set_grace=False, respond_text=(
                "LOAD Phase 3: HALL2 stable %.1fs, buffer full" % dwell
                if threshold > 0 else "LOAD Phase 3: HALL2 reached, buffer full"))
            return
        # HALL1 is a legitimate exit only with OVERFLOW_OK=1.
        if self._load_phase3_overflow_ok:
            dwell = self._update_dwell_timer(
                self.hall_overflow, '_load_phase3_hall_overflow_since',
                '_load_phase3_hall_overflow_drop_since', eventtime)
            if dwell is not None and dwell >= threshold:
                # Grace stops _main_tick re-entering OVERFLOW while HALL1 stays on.
                self._exit_phase3_stable(set_grace=True, respond_text=(
                    "LOAD Phase 3: HALL1 stable %.1fs, "
                    "buffer overfilled (treating as full)" % dwell))
                return
        if self._load_phase3_distance >= self._load_phase3_max_distance:
            self._continuous_feed = False
            self._halt_motion()
            # JAM so the blocking command raises and aborts LOAD_FILAMENT.
            self._trigger_jam(
                "LOAD_TIMEOUT",
                "LOAD Phase 3: max_distance %dmm reached without HALL2 — check sensor/buffer"
                % int(self._load_phase3_max_distance))
            return
        if self._move_in_flight():
            return
        # Hold on overlay fault or HALL1: more push would force filament into the
        # nozzle through the extruder clamp while the stable timer elapses.
        if (self.use_overflow_overlay and self._fault_overflow) or self.hall_overflow:
            return
        # MAX_DISTANCE is a hard cap.
        chunk = min(self._load_phase3_chunk_distance,
                    self._load_phase3_max_distance - self._load_phase3_distance)
        if chunk > 0:
            self._submit_move(chunk, self._load_phase3_speed)
            self._load_phase3_distance += chunk

    def _exit_phase3_stable(self, *, set_grace, respond_text):
        self._continuous_feed = False
        self._halt_motion()
        self._clear_phase3_trackers()
        self._respond(respond_text)
        if set_grace:
            self._post_load_overflow_grace = True
        ready = (self.entrance_detected and not self._auto_off_by_user and not self._halt_requested)
        self._set_state(STATE_AUTO if ready else STATE_IDLE)

    cmd_BUFFER_LOAD_SYNCED_help = ("Final LOAD push with guaranteed UNSYNC/RESTORE. "
                                   "DISTANCE=mm SPEED=mm/s EXTRUDER=name")

    def cmd_BUFFER_LOAD_SYNCED(self, gcmd):
        if not self._startup_grace_done:
            raise self._cmd_error("BufferFeeder: startup grace not finished")
        self._check_phase_entry('LOAD_SYNCED', {
            STATE_IDLE, STATE_AUTO, STATE_RUNOUT, STATE_OVERFLOW})
        self._raise_if_jam()
        if self._halt_requested:
            raise self._cmd_error("BufferFeeder: HALT requested")
        if self._stepper_synced_to is not None:
            raise self._cmd_error("Buffer already synced; call BUFFER_UNSYNC first")
        extruder = self._selected_extruder(gcmd)
        distance = gcmd.get_float('DISTANCE', self.load_slow_distance, above=0.)
        speed = gcmd.get_float('SPEED', self.load_slow_speed, above=0.)
        with self.cleanup.gcode_state_scope(policy=CleanupPolicy.STRICT, adopt_existing=True):
            with self.cleanup.sync_scope(
                    lambda: self._run_command("BUFFER_SYNC_TO_EXTRUDER BUFFER=%s EXTRUDER=%s"
                                              % (self.name, extruder)),
                    policy=CleanupPolicy.STRICT):
                self._run_command("G1 E%g F%d\nM400" % (distance, int(speed * 60)))

    # --- UNLOAD -------------------------------------------------------------

    cmd_BUFFER_UNLOAD_FILAMENT_help = (
        "UNLOAD_FILAMENT als Python-Workflow mit garantiertem Cleanup")

    def cmd_BUFFER_UNLOAD_FILAMENT(self, gcmd):
        if self._load_endstop_sensor is not None:
            return self.toolhead_sensor.unload(gcmd)
        # Guard before any trapq swap; boot grace means unsettled sensors.
        if not self._startup_grace_done:
            raise self._cmd_error("BufferFeeder: startup grace not finished — sensors "
                                  "settling, retry in a moment")
        # OVERFLOW/JAM allowed: UNLOAD is their recovery path.
        self._check_phase_entry('UNLOAD_FILAMENT', {
            STATE_INIT, STATE_IDLE, STATE_AUTO, STATE_RUNOUT,
            STATE_UNLOADING, STATE_OVERFLOW, STATE_JAM})

        def positive(key, default):
            return gcmd.get_float(key, default, above=0.)

        # Parse everything before heating or motion.
        tip_cycles = gcmd.get_int('TIP_CYCLES', 6, minval=0)
        tip_push, tip_pull = positive('TIP_PUSH', 8.0), positive('TIP_PULL', 14.0)
        tip_speed = positive('TIP_SPEED', 20.0)
        final_retract = positive('TIP_FINAL_RETRACT', 50.0)
        final_speed = positive('TIP_FINAL_SPEED', 50.0)
        cooling = gcmd.get_int('USE_COOLING_MOVE', 1, minval=0, maxval=1)
        cool_temp = positive('COOL_TEMP', 170.0)
        cool_max = gcmd.get_float('COOL_TEMP_MAX', cool_temp + 10.0, above=cool_temp)
        sync_dist = positive('SYNC_DIST', self.unload_sync_distance)
        fast_speed = positive('FAST_SPD', self.unload_fast_speed)
        max_distance = positive('MAX_DISTANCE', self.unload_fast_max)
        heat_to = positive('AUTO_HEAT_TARGET', 250.0)
        temp_window = gcmd.get_float('TEMP_WINDOW', 5.0, minval=0.)
        extruder_name = self._selected_extruder(gcmd)
        if cooling:
            # Post-cooling G1 E retracts still require the selected extruder.
            if not math.isfinite(cool_temp) or not math.isfinite(cool_max):
                raise self._cmd_error("UNLOAD: cooling temperatures must be finite")
            minimum = self._min_extrude_temp(extruder_name)
            cool_temp = max(cool_temp, minimum)
            if cool_max <= cool_temp:
                cool_max = cool_temp + 10.
        self._ensure_hotend_heated(extruder_name, heat_to, temp_window)

        run = self._run_command
        with self.cleanup.gcode_state_scope(policy=CleanupPolicy.STRICT):
            with self.cleanup.sync_scope(
                    lambda: run("BUFFER_SYNC_TO_EXTRUDER BUFFER=%s EXTRUDER=%s"
                                % (self.name, extruder_name)),
                    policy=CleanupPolicy.STRICT):
                tip_f = int(tip_speed * 60)
                tip_moves = ["G1 E%g F%d" % (tip_push, tip_f),
                             "G1 E-%g F%d" % (tip_pull, tip_f)] * tip_cycles
                if tip_moves:
                    run("\n".join(tip_moves))
                if cooling:  # hardens the tip so it passes the extruder gears
                    run("M118 UNLOAD Cooling-Move: heize runter auf %g C\n"
                        "SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.15g\n"
                        "TEMPERATURE_WAIT SENSOR=%s MINIMUM=%.15g MAXIMUM=%.15g"
                        % (cool_temp, extruder_name, cool_temp, extruder_name, minimum, cool_max))
                run("G1 E-%g F%d\nG1 E-%g F%d\nM400" % (
                    final_retract, int(final_speed * 60), sync_dist, int(fast_speed * 60)))
            run("BUFFER_UNLOAD_PHASE3 BUFFER=%s MAX_DISTANCE=%g SPEED=%g"
                % (self.name, max_distance, self.unload_phase3_speed))
        self._respond("UNLOAD abgeschlossen (Python workflow)")

    cmd_BUFFER_UNLOAD_PHASE3_help = "UNLOAD Phase 3 — chunked retract until entrance free"

    def cmd_BUFFER_UNLOAD_PHASE3(self, gcmd):
        if self._stepper_synced_to is not None:
            raise self._cmd_error("UNLOAD_PHASE3 rejected: call BUFFER_UNSYNC first")
        self._halt_requested = False
        self._raise_if_locked_out(gcmd, direction=-1)
        self._check_phase_entry('UNLOAD_PHASE3', {
            STATE_IDLE, STATE_AUTO, STATE_RUNOUT, STATE_UNLOADING, STATE_OVERFLOW, STATE_JAM})
        max_distance = gcmd.get_float('MAX_DISTANCE', self.unload_fast_max, above=0.)
        speed = gcmd.get_float('SPEED', self.unload_phase3_speed, above=0.)
        nominal_chunk = self.max_move_chunk_mm
        self._continuous_feed = False
        self._wait_for_move_done(gcmd, direction=-1)
        self._set_state(STATE_UNLOADING)
        self._enable_stepper()
        retracted = 0.0
        while True:
            self._raise_if_locked_out(gcmd, direction=-1)  # only HALT aborts
            overshoot = self.entrance_detected
            if not overshoot:
                self._respond("UNLOAD Phase 3: entrance clear after %.0f mm" % retracted)
                break
            # Clip the last chunk: MAX_DISTANCE is a hard cap.
            chunk = min(nominal_chunk, max_distance - retracted)
            if chunk <= 0:
                break
            self._submit_move(-chunk, speed)
            retracted += chunk
            self._wait_for_move_done(gcmd, direction=-1)
        self._disable_stepper()
        if overshoot:
            # Release only our own phase state; never stomp JAM/OVERFLOW.
            if self._state == STATE_UNLOADING:
                self._set_state(STATE_IDLE)
            raise self._cmd_error(
                "UNLOAD Phase 3: MAX_DISTANCE %dmm reached without "
                "entrance clear — check buffer / filament path" % int(max_distance))
        self._set_state(STATE_IDLE)
        # Successful UNLOAD is the JAM/OVERFLOW recovery: clear sticky flags.
        self._clear_recovery_flags()
