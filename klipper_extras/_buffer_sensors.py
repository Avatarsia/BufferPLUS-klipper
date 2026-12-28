"""HALL/entrance/button monitoring, faults, print-session lifecycle, and idle watchdog."""
from collections import deque
import logging

from ._buffer_config import (
    BUSY_PHASE_STATES, BUTTON_FEED, BUTTON_RETRACT, CLICK_DOUBLE, CLICK_SINGLE,
    CLICK_TRIPLE, MAX_T0_LOOKAHEAD_S, STATE_AUTO, STATE_IDLE, STATE_INITIAL_GRIP,
    STATE_JAM, STATE_LOADING_PULL, STATE_LOADING_PUSH, STATE_MANUAL_FEED,
    STATE_MANUAL_RETRACT, STATE_OVERFLOW, STATE_RUNOUT, STATE_UNLOADING, Hall1Context)

BUTTON_DEBOUNCE_S = 0.010
BUTTON_HOLD_S = 0.350
SENSOR_CONSOLE_LABELS = {
    'hall_overflow': 'HALL1 (Ueberfuellung)', 'hall_full': 'HALL2 (voll)',
    'hall_empty': 'HALL3 (leer)', 'entrance': 'Filamentsensor am Buffer-Eingang'}
_HALL1_TIMEOUT_ERR = 'HALL1 laenger als 30 Sekunden aktiv; Filamentweg/PTFE pruefen'
_LOAD_UNLOAD_HINT = " — wait for LOAD/UNLOAD to finish, or BUFFER_HALT"
_BUTTON_BLOCK_HINTS = {
    STATE_JAM: " — fix the cause, then BUFFER_CLEAR_JAM",
    STATE_OVERFLOW: " — clear HALL1 (lockout releases automatically); retract button is allowed",
    STATE_LOADING_PULL: _LOAD_UNLOAD_HINT, STATE_LOADING_PUSH: _LOAD_UNLOAD_HINT,
    STATE_UNLOADING: _LOAD_UNLOAD_HINT,
    STATE_INITIAL_GRIP: " — wait for grip to finish, or STOP_BUFFER_FILL"}


def _sensor_prop(name):
    return property(lambda self: self.semantic_state(name))


class LoadEndstopMonitor:
    """Track executed nominal distance, excluding queued lookahead moves."""
    def __init__(self, owner, sensor, distance, minimum_ratio=0.9, overflow_timeout=0.):
        self.owner, self.sensor = owner, sensor
        self.minimum, self.maximum = distance * minimum_ratio, distance * 1.1
        self.deadline = owner.reactor.monotonic() + owner.max_feed_time
        self.moves, self.completed = deque(), 0.0
        self.detected_distance = self.error = self.overflow_since = None
        self.overflow_timeout, self.resume_needed = overflow_timeout, False

    def pause_overflow(self, eventtime):
        self.overflow_since = eventtime if self.overflow_since is None else self.overflow_since
        self.resume_needed = True
    def end_overflow(self, eventtime):
        if self.overflow_since is not None:
            elapsed = eventtime - self.overflow_since
            if elapsed > self.overflow_timeout:
                self.error = _HALL1_TIMEOUT_ERR
            self.deadline, self.overflow_since = self.deadline + elapsed, None
    def remaining_distance(self):
        return max(0., self.maximum - self.completed - sum(m[1] for m in self.moves))
    def record(self, t0, distance, speed, accel_time, cruise_time, accel):
        self.moves.append((t0, distance, speed, accel_time, cruise_time, accel))

    def distance_at(self, print_time):
        while (self.moves and print_time >= self.moves[0][0]
               + 2.0 * self.moves[0][3] + self.moves[0][4]):
            self.completed += self.moves.popleft()[1]
        distance = self.completed
        for t0, length, speed, ta, tc, accel in self.moves:
            dt = max(0.0, print_time - t0)
            if dt < ta:
                distance += 0.5 * accel * dt * dt
            elif dt < ta + tc:
                distance += 0.5 * speed * ta + speed * (dt - ta)
            else:
                distance += length - 0.5 * accel * max(0.0, 2.0 * ta + tc - dt) ** 2
        return distance

    def poll(self, eventtime):
        if (self.overflow_since is not None
                and eventtime - self.overflow_since > self.overflow_timeout):
            self.error = _HALL1_TIMEOUT_ERR
        if self.error is None and self.detected_distance is None:
            try:
                status = self.sensor.get_status(eventtime)
                if not status['enabled']:
                    self.error = 'load endstop sensor disabled'
                elif status['filament_detected']:
                    pt = self.owner.stepper.get_mcu().estimated_print_time(eventtime)
                    d = self.detected_distance = self.distance_at(pt)
                    if d + 1.e-6 < self.minimum:
                        self.error = ('load endstop triggered too early at %.2f mm '
                                      '(expected %.2f..%.2f mm)' % (d, self.minimum, self.maximum))
                elif self.overflow_since is None and eventtime >= self.deadline:
                    self.error = 'load endstop timeout (max_feed_time)'
            except Exception as exc:
                self.error = 'load endstop sensor read failed: %s' % exc
        if self.error is not None or self.detected_distance is not None:
            self.owner.pending_stream.finish()  # preserve cursor: queued steps drain
            return True
        return False


class HallSensorMonitor:
    """Debounced HALL/entrance/button state and click dispatch."""
    def __init__(self, owner, config):
        self.owner, self.printer, self.reactor = owner, owner.printer, owner.reactor
        # Boot safety-first: raw/stable=False -> flipped HALL pins start active (OVERFLOW lockout).
        pins = self._pin_polarity_flip = {
            'hall_empty': True, 'hall_full': True, 'hall_overflow': True,
            'entrance': False, 'feed_button': False, 'retract_button': False}
        dk, btns = dict.fromkeys, (BUTTON_FEED, BUTTON_RETRACT)
        self._pin_raw_state, self._pin_stable_state = dk(pins, False), dk(pins, False)
        self._pin_change_time, self._click_settle_timer = dk(pins, 0.0), dk(btns, None)
        self._click_count, self._last_click_time = dk(btns, 0), dk(btns, 0.0)
        self._button_held, self._pending_click_msg = dk(btns, False), dk(btns, None)
        self._button_press_time, self._click_origin_state = dk(btns, None), dk(btns, None)
        self._button_hold_started = dk(btns, False)
        buttons = self.printer.load_object(config, 'buttons')
        for name in pins:
            self.register_pin(buttons, config, name + '_pin', name)

    def register_pin(self, buttons, config, config_key, logical_name):
        cb = lambda et, raw, _ln=logical_name: self.on_pin_raw_change(et, _ln, bool(raw))
        buttons.register_buttons([config.get(config_key)], cb)
    def on_pin_raw_change(self, eventtime, name, raw_state):
        if raw_state != self._pin_raw_state[name]:
            self._pin_raw_state[name], self._pin_change_time[name] = raw_state, eventtime

    def check_debounce(self, eventtime):
        for name, raw in self._pin_raw_state.items():
            threshold = (BUTTON_DEBOUNCE_S if name in ('feed_button', 'retract_button')
                         else self.owner.hall_debounce_ms / 1000.0)
            if (self._pin_stable_state[name] != raw
                    and (eventtime - self._pin_change_time[name]) >= threshold):
                self._pin_stable_state[name] = raw
                self.on_stable_sensor_change(eventtime, name, raw)
                label = SENSOR_CONSOLE_LABELS.get(name)
                if label and self.owner._startup_grace_done:
                    state = 'ausgeloest' if self.semantic_state(name) else 'freigegeben'
                    if self.owner.buffer_sensor_messages:
                        self.owner._respond("Buffer [%s] %s: %s" % (self.owner.name, label, state))
                    else:
                        self.owner._debug_event('sensor', "Buffer [%s] %s: %s",
                                                self.owner.name, label, state, min_interval=0)
        self.check_button_holds(eventtime)

    def semantic_state(self, name):
        raw = self._pin_stable_state[name]
        return (not raw) if self._pin_polarity_flip[name] else raw
    hall_empty, hall_full, hall_overflow = map(
        _sensor_prop, ('hall_empty', 'hall_full', 'hall_overflow'))
    entrance_detected, feed_button_pressed, retract_button_pressed = map(
        _sensor_prop, ('entrance', 'feed_button', 'retract_button'))

    def on_stable_sensor_change(self, eventtime, name, raw_state):
        o = self.owner
        if not o._startup_grace_done:
            return
        if name == 'hall_overflow' and o.hall_overflow:
            # Stamp rising edge unconditionally so persist escalation works after UNSYNC.
            if o._hall1_active_since is None:
                o._hall1_active_since = o.reactor.monotonic()
            if o._is_hall1_active(Hall1Context.SENSOR_CALLBACK):
                (o._mark_hall1_active if o._state == STATE_AUTO else o._enter_overflow)()
        elif name == 'hall_overflow':
            o._post_load_overflow_grace = False
            o._mark_hall1_cleared()
            o._exit_overflow()
        elif name == 'hall_full' and o.hall_full:
            o._feed_distance_accumulator = 0.0
        elif name == 'entrance':
            (o._on_entrance_insert if o.entrance_detected else o._on_entrance_runout)(eventtime)
        elif name in ('feed_button', 'retract_button'):
            btn = BUTTON_FEED if name == 'feed_button' else BUTTON_RETRACT
            o._on_button_change(btn, getattr(o, name + '_pressed'), eventtime)

    def on_entrance_insert(self, eventtime):
        o = self.owner
        o._respond("Filament at entrance detected")
        if o._runout_follow_active:
            o._runout_follow_active, o._runout_filament_ref = False, None
            o._respond("Runout-follow cancelled (filament re-inserted)")
        o._clear_stale_suspend_if_print_inactive(eventtime)
        was_empty, o._entrance_was_empty = o._entrance_was_empty, False
        if o._state == STATE_RUNOUT:
            o._set_state(STATE_IDLE)
            o._runout_recovery_pending = True
            o._respond("Reinsert during RUNOUT — cleared. Call RESUME to continue "
                       "(grip + fill runs automatically), or BUFFER_AUTO_OFF + "
                       "FORCE_BUFFER_FILL for manual refill first.")
        elif o._bang_bang_suspended:
            o._respond("Reinsert during paused print — auto-grip suppressed. "
                       "Use FORCE_BUFFER_FILL to trigger manually after RESUME.")
        elif o._auto_off_by_user:
            o._respond("Reinsert while AUTO is off (operator-disabled) — "
                       "auto-grip suppressed. Use FORCE_BUFFER_FILL to trigger.")
        elif o._state == STATE_IDLE and was_empty and not o._halt_requested:
            o._start_initial_grip(eventtime)
        else:
            o._respond("Entrance already had filament at boot — no auto-grip. "
                       "Use FORCE_BUFFER_FILL to fill the buffer manually.")

    def on_entrance_runout(self, eventtime):
        o = self.owner
        o._entrance_was_empty = True
        if o._state in (STATE_LOADING_PULL, STATE_LOADING_PUSH, STATE_UNLOADING,
                        STATE_MANUAL_FEED, STATE_MANUAL_RETRACT):
            return
        benchmark = o._benchmark_mode_active(eventtime)
        if benchmark or not o._print_running or o.runout_pause:
            pause = not benchmark and o._print_running
            if benchmark:
                o._set_benchmark_mode(False, reason='benchmark_entrance_runout', notify=False)
            o._respond("Runout during print — PAUSE (runout_pause=1)" if pause else
                       "Entrance runout %s — stepper off"
                       % ("during benchmark" if benchmark else "outside print"))
            o._continuous_feed = False
            o._halt_motion()
            if pause:
                o._schedule_stepper_disable()
            o._set_state(STATE_RUNOUT if pause else STATE_IDLE)
            if pause:
                o._schedule_gcode_script("PAUSE")
        else:
            o._respond("Runout — external sensor mode, %dmm follow" % int(o.runout_follow_mm))
            o.velocity_tracker.tick(eventtime)
            o._runout_filament_ref = o.velocity_tracker.get_extruded_distance()
            o._runout_follow_active = True

    def on_button_change(self, button_name, pressed, eventtime):
        was_held, self._button_held[button_name] = self._button_held[button_name], bool(pressed)
        if pressed:
            self.on_button_press(button_name, eventtime)
        elif was_held:
            self.on_button_release(button_name, eventtime)

    def cancel_gesture(self, button_name):
        self._click_count[button_name] = 0
        self._click_origin_state[button_name] = None
        self._pending_click_msg[button_name] = None
        self._button_press_time[button_name] = None
        self._button_hold_started[button_name] = False

    def cancel_pending_gestures(self):
        for button in (BUTTON_FEED, BUTTON_RETRACT):
            self.cancel_gesture(button)

    def button_blocked(self, button_name):
        o = self.owner
        if button_name == BUTTON_RETRACT and o._state == STATE_OVERFLOW:
            return False
        return o._state in _BUTTON_BLOCK_HINTS or (button_name == BUTTON_FEED and o.hall_overflow)

    def gesture_allowed(self, button_name):
        o = self.owner
        return (not o._jam_active and not self.button_blocked(button_name)
                and o._stepper_synced_to is None and not o._halt_requested and not o._measure_load_active
                and o._state == self._click_origin_state[button_name])

    def check_button_holds(self, eventtime):
        for button, start in self._button_press_time.items():
            if start is None or eventtime - start < BUTTON_HOLD_S:
                continue
            allowed = self.gesture_allowed(button)
            self.cancel_gesture(button)
            if allowed:
                self._button_hold_started[button] = True
                self.owner._action_manual_start(button)

    def ensure_click_settle_timer(self, button_name):
        if self._click_settle_timer[button_name] is None:
            cb = lambda et, b=button_name: self.click_settle_fire(b, et)
            self._click_settle_timer[button_name] = self.reactor.register_timer(cb)
    def set_pending_click_msg(self, button_name, msg):
        self._pending_click_msg[button_name] = msg
        self.ensure_click_settle_timer(button_name)
        self.reactor.update_timer(self._click_settle_timer[button_name],
                                  self.reactor.monotonic() + self.owner.triple_click_window)
    def click_settle_fire(self, button_name, eventtime):
        if self._button_press_time[button_name] is not None:
            return eventtime + BUTTON_DEBOUNCE_S
        count = self._click_count[button_name]
        if count:
            allowed = self.gesture_allowed(button_name)
            self.cancel_gesture(button_name)
            if allowed and count == CLICK_DOUBLE:
                self.owner._halt_motion()
                self.owner._action_manual_pulse(button_name)
            elif allowed and count == CLICK_SINGLE:
                self._pending_click_msg[button_name] = "%s: short click - no action" % button_name
        msg, self._pending_click_msg[button_name] = self._pending_click_msg[button_name], None
        if msg is not None:
            self.owner._respond(msg)
        return self.reactor.NEVER

    def on_button_press(self, button_name, eventtime):
        o = self.owner
        hint = _BUTTON_BLOCK_HINTS.get(o._state)
        if self.button_blocked(button_name):
            self.cancel_gesture(button_name)
            msg = ("Button ignored — state=%s%s" % (o._state, hint) if hint is not None else
                   "Button ignored — HALL1 overflow physically active "
                   "(retract button still works to recover)")
            return self.set_pending_click_msg(button_name, msg)
        if button_name == BUTTON_FEED and o._measure_load_active:
            if o._measure_feeding:
                o._measure_feeding = o._continuous_feed = o._measure_load_active = False
                o._halt_motion()
                o._measure_report()
                o._set_state(STATE_IDLE)
            else:
                o._measure_feeding, o._measure_load_distance = True, 0.0
                o._submit_move(o.max_feed_distance, o.manual_speed)
                o._set_state(STATE_MANUAL_FEED)
                o._respond("MEASURE_LOAD: feeder running — click again to stop")
            return
        if (not self._click_count[button_name]
                or eventtime - self._last_click_time[button_name] > o.triple_click_window):
            self.cancel_gesture(button_name)
            self._click_origin_state[button_name] = o._state
        if self.gesture_allowed(button_name):
            self._button_press_time[button_name] = eventtime
        else:
            self.cancel_gesture(button_name)

    def on_button_release(self, button_name, eventtime):
        o = self.owner
        if self._button_hold_started[button_name]:
            self._button_hold_started[button_name] = False
            if (o._continuous_feed and not o._measure_load_active
                    and o._continuous_feed_direction == (+1 if button_name == BUTTON_FEED else -1)):
                o._halt_motion()
                if o._state in (STATE_MANUAL_FEED, STATE_MANUAL_RETRACT):
                    o._start_cooldown()
            return
        if self._button_press_time[button_name] is None:
            return
        self._button_press_time[button_name] = None
        self._last_click_time[button_name] = eventtime
        self._click_count[button_name] += 1
        if self._click_count[button_name] == CLICK_TRIPLE:
            allowed = self.gesture_allowed(button_name)
            self.cancel_gesture(button_name)
            if not allowed:
                return
            if button_name == BUTTON_FEED and not o.feed_burst_enabled:
                self.set_pending_click_msg(button_name, "feed: Triple-Burst disabled - no action")
            else:
                o._halt_motion()
                o._action_burst(button_name)
            return
        self.ensure_click_settle_timer(button_name)
        self.reactor.update_timer(self._click_settle_timer[button_name],
                                  eventtime + o.triple_click_window)


class FaultManager:
    """Overflow/JAM policy and recovery transitions; state lives on owner."""
    def __init__(self, owner):
        self.owner, self.printer, self.reactor = owner, owner.printer, owner.reactor
    def clear_recovery_flags(self):
        o = self.owner
        o._jam_active = False
        o._hall2_start_time = o._hall3_start_time = o._hall3_drop_since = None

    def is_hall1_active(self, context):
        ctx, o = Hall1Context.coerce(context), self.owner
        if not o.hall_overflow:
            return False
        if ctx in (Hall1Context.AUTO_ON, Hall1Context.PHASE3_ENTRY):
            return True
        phase3_ok = o._state == STATE_LOADING_PUSH and o._load_phase3_overflow_ok
        if ctx is Hall1Context.SUBMIT_MOVE:
            return not phase3_ok
        base = (not phase3_ok and o._stepper_synced_to is None
                and o._state not in (STATE_UNLOADING, STATE_MANUAL_RETRACT))
        if ctx is Hall1Context.SENSOR_CALLBACK:
            return base
        if ctx is Hall1Context.MAIN_TICK:
            return (base and o._state != STATE_OVERFLOW and not o._post_load_overflow_grace
                    and not (o.use_overflow_overlay and o._fault_overflow))
        raise ValueError("Unknown HALL1 context: %s" % (ctx.value,))

    def enter_overflow(self):
        o = self.owner
        monitor = o._load_endstop_move
        load_pause = monitor is not None and bool(monitor.overflow_timeout)
        o._continuous_feed = False
        if load_pause:
            monitor.pause_overflow(o.reactor.monotonic())
            o._respond('LOAD: HALL1 aktiv — pausiert, Abbruch nach mehr als 30 Sekunden')
            o._halt_motion(preserve_load=True)
            o.pending_stream.discard_overflow_resume(clear_interrupted_state=True)
        else:
            o._set_benchmark_mode(False, reason='overflow', notify=False)
            o._respond("*** HALL1 OVERFLOW — Feeder disabled, lockout engaged ***")
            # Snapshot interrupted move BEFORE _halt_motion() zeroes pending fields.
            o._overflow_interrupted_state, o._overflow_resume_mm = o._state, o._pending_remaining_mm
            o._overflow_resume_dir, o._overflow_resume_spd = o._pending_direction, o._pending_speed
            o._halt_motion()
        o._schedule_stepper_disable()
        if not load_pause and o._grip_follow_active:
            o._overflow_interrupted_follow = True
            o._grip_follow_active, o._initial_grip_end_time = False, None
        o._fault_overflow = True
        if load_pause or not (o.use_overflow_overlay and o._state == STATE_LOADING_PUSH):
            o._set_state(STATE_OVERFLOW)

    def exit_overflow(self):
        o, monitor = self.owner, self.owner._load_endstop_move
        if monitor is not None and monitor.overflow_timeout and monitor.overflow_since is not None:
            monitor.end_overflow(o.reactor.monotonic())
            o._fault_overflow = False
            if o._state == STATE_OVERFLOW:
                o._set_state(STATE_LOADING_PULL)
            return
        if o._stepper_synced_to is not None:  # defer while SYNC owns stepper; unsync re-runs
            return
        overlay = o.use_overflow_overlay and o._fault_overflow and o._state == STATE_LOADING_PUSH
        if not overlay and o._state != STATE_OVERFLOW:
            return
        o._respond("HALL1 cleared — overflow lockout released" + (" (overlay)" if overlay else ""))
        if not overlay:
            o._needs_overflow_prime = True
            o._set_state(STATE_IDLE)
        o._fault_overflow = False
        o._resume_after_overflow()

    def resume_after_overflow(self):
        o = self.owner
        if o._stepper_synced_to is not None:
            return
        interrupted, o._overflow_interrupted_state = o._overflow_interrupted_state, None
        grip_follow = interrupted == STATE_INITIAL_GRIP and o._overflow_interrupted_follow
        if grip_follow:
            o._overflow_interrupted_follow = False
        if (grip_follow or interrupted == STATE_LOADING_PULL) and o._overflow_resume_mm > 0:
            # Force stepcompress reprime before resume submit across rapid HALL1 cycles.
            dist, spd = o._overflow_resume_dir * o._overflow_resume_mm, o._overflow_resume_spd
            o.pending_stream.discard_overflow_resume()
            o._stepcompress_primed = o._needs_overflow_prime = False
            if grip_follow:
                o._grip_follow_active = True
            o._enable_stepper()
            o._set_state(interrupted)
            o._submit_move(dist, spd)
            return
        o.pending_stream.discard_overflow_resume()
        if grip_follow:
            o._maybe_auto_load()
        elif (interrupted == STATE_LOADING_PUSH and o.use_overflow_overlay
              and o._state == STATE_LOADING_PUSH):
            o._enable_stepper()
        elif o._jam_active:
            o._set_state(STATE_JAM)
        elif (o.entrance_detected and not o._auto_off_by_user
              and not o._bang_bang_suspended and not o._halt_requested):
            if o._continuous_feed:
                logging.warning(
                    "buffer_feeder: stuck _continuous_feed cleared at OVERFLOW→AUTO transition")
                o._continuous_feed, o._continuous_feed_direction = False, 0
            o._enable_stepper()
            o._set_state(STATE_AUTO)

    def check_auto_ready(self, allow_jam=False):
        o = self.owner
        if self.is_hall1_active(Hall1Context.AUTO_ON) or o._state == STATE_OVERFLOW:
            return "HALL1 overflow active"
        if not allow_jam and (o._state == STATE_JAM or o._jam_active):
            return "JAM active — inspect and call BUFFER_CLEAR_JAM, or BUFFER_AUTO_OFF first."
        if o._state in BUSY_PHASE_STATES:
            return ("LOAD/UNLOAD in progress (state=%s) — call "
                    "STOP_BUFFER_FILL to abort first." % o._state)
        if o._bang_bang_suspended:
            o._clear_stale_suspend_if_print_inactive(o.reactor.monotonic())
            if o._bang_bang_suspended:
                return ("print is paused (bang-bang suspended). RESUME the print — "
                        "bang-bang re-engages automatically. If the print is already "
                        "finished, use BUFFER_AUTO_OFF first.")


class SessionWatchdogMixin:
    """Print-session lifecycle, idle watchdog, and HALL1/JAM helpers on self."""
    def _read_print_stats(self, eventtime=None, default=''):
        try:
            ps = self.printer.lookup_object('print_stats', None)
            if ps is not None:
                et = self.reactor.monotonic() if eventtime is None else eventtime
                return ps.get_status(et).get('state', default), True
        except Exception:
            pass
        return default, False
    def _mcu_now(self):
        return self.stepper.get_mcu().estimated_print_time(self.reactor.monotonic())

    def _on_idle_printing(self, *_args):
        ps_state, _ = self._read_print_stats()
        if ps_state in ('standby', 'complete', 'cancelled', 'error'):
            return
        if ps_state in ('printing', 'paused'):
            self._park_full_attempted = False
        self._print_running, self._print_extrusion_seen = True, False
        now = self.reactor.monotonic()
        self._arm_critical_action_guard('print_start', eventtime=now)
        self._set_print_phase('guarded', now, reason='idle_timeout_printing')
        self._bang_bang_suspended = False
        if self._state == STATE_JAM or self._jam_active:
            self._respond("RESUME: clearing JAM lockout")
            self._clear_recovery_flags()
            self._prepare_post_jam_recovery()
            self._try_restore_gcode_state()
            if self.hall_overflow:
                self._enter_overflow()
            else:
                if self.entrance_detected:
                    self._enable_stepper()
                self._set_state(STATE_AUTO if self.entrance_detected else STATE_IDLE)
        elif (self._state == STATE_IDLE and self.entrance_detected
              and not self._auto_off_by_user and not self._halt_requested):
            if self._runout_recovery_pending and not self.hall_overflow:
                self._runout_recovery_pending = False
                self._respond("RESUME after runout-reinsert — starting grip + fill")
                self._start_initial_grip(self.reactor.monotonic())
            elif (self.auto_engage_on_print_start
                  and not self._is_hall1_active(Hall1Context.AUTO_ON)):
                self._respond("Print start — engaging AUTO")
                self._enable_stepper()
                self._set_state(STATE_AUTO)

    def _on_idle_ready(self, *_args):
        if not self._startup_grace_done:
            self._print_running = False
            return
        now = self.reactor.monotonic()
        if self._print_running:
            ps_state, _ = self._read_print_stats(now, default=None)
            if ps_state == 'paused':
                self._bang_bang_suspended, self._print_extrusion_seen = True, False
                self._set_print_phase('paused', now, reason='idle_timeout_ready')
                if self._continuous_feed:
                    self._continuous_feed = False
                    self._halt_motion()
                if not self._pause_msg_shown:
                    self._respond("Print paused — bang-bang suspended until RESUME")
                    self._pause_msg_shown = True
            else:
                self._pause_msg_shown = self._print_extrusion_seen = False
                self._set_benchmark_mode(False, reason='print_ready', notify=False)
                self._critical_action_guard_until, self._critical_action_guard_reason = 0.0, ""
                self._set_print_phase('inactive', now, reason='idle_timeout_ready')
                self._continuous_feed, self._continuous_feed_direction = False, 0
                if not self._print_end_msg_shown:
                    self._respond("Print ended — buffer ready for next filament change or print")
                    self._print_end_msg_shown = True
                self._maybe_park_full_on_print_end(now, ps_state)
        self._print_running = False

    def _clear_stale_suspend_if_print_inactive(self, eventtime):
        if not self._bang_bang_suspended:
            return False
        ps_state, known = self._read_print_stats(eventtime, default=None)
        if not known or ps_state in ('printing', 'paused'):
            return False
        self._bang_bang_suspended = self._pause_msg_shown = False
        self._respond("Stale bang-bang-suspend cleared (print state=%s)" % ps_state)
        return True

    def _is_active_print_state(self, eventtime=None):
        return self._read_print_stats(eventtime)[0] == 'printing'
    def _get_print_stats_state(self, eventtime=None):
        return self._read_print_stats(eventtime)[0]
    def _get_tracker_velocity(self):
        ready = self.velocity_tracker.is_ready()
        return ready, (self.velocity_tracker.get_velocity() if ready else 0.0)
    def _critical_action_guard_remaining(self, eventtime=None):
        et = self.reactor.monotonic() if eventtime is None else eventtime
        return max(0.0, self._critical_action_guard_until - et)
    def _maintain_msg_latches(self, ps_state):
        if ps_state != 'paused':
            self._pause_msg_shown = False
        if ps_state in ('printing', 'paused'):
            self._print_end_msg_shown = False
    def _auto_submit_permission(self, eventtime=None):
        phase = self._refresh_print_phase(eventtime)
        return phase in ('active', 'manual'), phase

    def _arm_critical_action_guard(self, reason, duration=None, eventtime=None):
        dur = max(self.critical_action_guard_s if duration is None else duration,
                  0.75 if self.buffer_conservative_mode else 0.0)
        et = self.reactor.monotonic() if eventtime is None else eventtime
        self._critical_action_guard_until = max(self._critical_action_guard_until, et + dur)
        self._critical_action_guard_reason = reason
        self._debug_event('guard_arm', "guard armed reason=%s duration=%.3f until=%.3f",
                          reason, dur, self._critical_action_guard_until, min_interval=0.0)

    def _set_print_phase(self, phase, eventtime=None, reason=None):
        et = self.reactor.monotonic() if eventtime is None else eventtime
        if phase != self._print_phase:
            self._print_phase, self._print_phase_since = phase, et
            self._debug_event('print_phase', "phase=%s reason=%s print_state=%s", phase,
                              reason or '-', self._get_print_stats_state(et), min_interval=0.0)
        return phase

    def _refresh_print_phase(self, eventtime=None):
        et = self.reactor.monotonic() if eventtime is None else eventtime
        ps_state = self._get_print_stats_state(et)
        vel_ready, extruder_vel = self._get_tracker_velocity()
        active_ext = vel_ready and extruder_vel > 1e-6
        if ps_state == 'printing' and active_ext:
            self._print_extrusion_seen = True
        self._maintain_msg_latches(ps_state)
        guard_reason = self._critical_action_guard_reason or 'critical_action'
        if ps_state == 'paused':
            phase, reason = 'paused', 'print_stats_paused'
        elif ps_state != 'printing':
            if self.feed_on_manual_extrusion and active_ext and not self._bang_bang_suspended:
                phase, reason = (('guarded', guard_reason) if self._critical_action_guard_until > et
                                 else ('manual', 'manual_extrusion'))
            else:
                self._print_extrusion_seen = False
                self._critical_action_guard_until, self._critical_action_guard_reason = 0.0, ""
                phase, reason = 'inactive', 'print_stats_inactive'
        elif self._critical_action_guard_until > et:
            phase, reason = 'guarded', guard_reason
        elif self.strict_print_start_guard and not (self._print_extrusion_seen or active_ext):
            phase, reason = 'starting', 'awaiting_extrusion'
        else:
            self._critical_action_guard_reason = ""
            phase, reason = 'active', ('extrusion_active' if active_ext else 'print_running')
        return self._set_print_phase(phase, et, reason=reason)

    def _maybe_park_full_on_print_end(self, eventtime, ps_state):
        """One-shot fill to HALL2 after print end so idle anchors stay quiet."""
        if (not self.park_full_on_print_end or ps_state not in ('complete', 'cancelled')
                or self._park_full_attempted or self._stepper_synced_to is not None
                or (self.auto_refill is not None and self.auto_refill.owns_motion)
                or self._state not in (STATE_IDLE, STATE_AUTO)
                or self._move_in_flight() or self._pending_remaining_mm > 0.0
                or not self.entrance_detected or self.hall_full or self.hall_overflow
                or self._jam_active or self._auto_off_by_user or self._halt_requested):
            return
        if self._bang_bang_suspended:
            self._clear_stale_suspend_if_print_inactive(eventtime)
            if self._bang_bang_suspended:
                return
        # Latch one-shot BEFORE submit; arm _park_full_active AFTER submit.
        self._park_full_attempted = True
        self._respond("Print end — parking buffer at full (HALL2), idle anchor stays quiet")
        if self._state == STATE_IDLE:
            self._enable_stepper()
            self._set_state(STATE_AUTO)
        cap = self._effective_interrupt_chunk_mm(eventtime)
        self._submit_move(self.park_full_max_mm, self.feed_speed, submit_chunk_cap=cap)
        self._park_full_active = self._pending_remaining_mm > 0.0

    def _watchdog_hard_gates_clear(self):
        return (self._state in (STATE_IDLE, STATE_AUTO) and not self._stepper_synced_to
                and not self._pending_disable and not self._move_in_flight()
                and self._pending_remaining_mm == 0.0)
    def _can_idle_disable(self, print_blocked, print_state_known):
        return (self._state == STATE_IDLE or (
            self._state == STATE_AUTO and not print_blocked
            and print_state_known and self.idle_motor_disable))

    def _tick_idle_watchdog(self, eventtime):
        refill = getattr(self, 'auto_refill', None)
        if refill is not None and refill.owns_motion:
            return
        self._log_idle_watchdog_blockers(eventtime)
        print_active, state_known, p778 = self._idle_watchdog_print_activity(eventtime)
        if not self._watchdog_hard_gates_clear() or self._continuous_feed:
            return
        silent = self.idle_anchor_mode == 'silent'
        # A full buffer only permits standby anchors with skip_enable.
        if not silent and (print_active
                           or (self.hall_empty and not self.use_flush_callback_bang_bang)
                           or (self.hall_full and (not self.idle_motor_disable or p778))):
            return
        mcu_now = self._mcu_now()
        gap = mcu_now - self._last_move_end_time
        if gap <= self.idle_anchor_gap:
            return
        if silent:
            # IDLE must de-energize after UNSYNC even during a print.
            # AUTO needs known standby, including when P7-78 allows anchors.
            if (not self._silent_idle_disabled
                    and self._can_idle_disable(print_active or p778, state_known)):
                self._silent_idle_disabled = True
                self._schedule_stepper_disable()
                logging.info("buffer_feeder: silent idle-disable (state=%s gap=%.1fs, "
                             "no anchor move)", self._state.lower(), gap)
        elif mcu_now - self._last_idle_anchor_time > self.idle_anchor_gap:
            self._submit_idle_watchdog_anchor(mcu_now, gap, p778, state_known)

    def _log_idle_watchdog_blockers(self, eventtime):
        if not self._watchdog_hard_gates_clear():
            return
        mcu_now = self._mcu_now()
        gap = mcu_now - self._last_move_end_time
        if gap <= self.idle_anchor_gap * 1.5:
            return
        blocking = [n for n, on in (
            ("_continuous_feed", self._continuous_feed), ("hall_empty", self.hall_empty),
            ("hall_full", self.hall_full and not self.idle_motor_disable)) if on]
        last_log = getattr(self, '_last_watchdog_skip_log_time', 0.0)
        if blocking and mcu_now - last_log > self.idle_anchor_gap:
            logging.debug(
                "buffer_feeder: watchdog skip (state=%s gap=%.1fs > %.1fs threshold) "
                "blocked by: %s (P7-76 C diagnostic)",
                self._state, gap, self.idle_anchor_gap, ",".join(blocking))
            self._last_watchdog_skip_log_time = mcu_now

    def _idle_watchdog_print_activity(self, eventtime):
        ps_state, known = self._read_print_stats(eventtime, default=None)
        active = ((known and ps_state == 'printing')
                  or (eventtime - self._last_extruder_motion_time) < self.idle_anchor_gap)
        # P7-78 stale-flush override: allow forced_t0 anchor after prolonged silence.
        p778 = False
        if active and self._last_mcu_flush_time > 0.0:
            silence = self._mcu_now() - self._last_mcu_flush_time
            if silence > self.idle_anchor_gap:
                self._log_stale_override(eventtime, silence)
                active, p778 = False, True
        if not p778 and self._override_since is not None:
            logging.info("buffer_feeder: print-block stale override cleared "
                         "(duration=%.1fs ticks=%d, P7-78)",
                         eventtime - self._override_since, self._override_ticks)
            self._override_since, self._override_ticks = None, 0
        return active, known, p778

    def _log_stale_override(self, eventtime, silence):
        if self._override_since is None:
            self._override_since = self._override_last_log_time = eventtime
            logging.info("buffer_feeder: print-block stale override armed "
                         "(flush silent for %.1fs > %.1fs threshold, P7-78)",
                         silence, self.idle_anchor_gap)
        elif eventtime - self._override_last_log_time >= self.idle_anchor_gap:
            self._override_last_log_time = eventtime
            logging.info("buffer_feeder: print-block stale override still active "
                         "(flush silent for %.1fs, P7-78)", silence)
        self._override_ticks += 1

    def _submit_idle_watchdog_anchor(self, mcu_now, gap_moves, _p778_override, _print_state_known):
        if self._last_move_end_time > mcu_now:
            logging.debug("buffer_feeder: pre-anchor lme-clamp (was %.3fs ahead of mcu_now, "
                          "P7-77 C; ex-P7-76 D, scope reduced)", self._last_move_end_time - mcu_now)
            self._last_move_end_time = mcu_now
        lme_before = self._last_move_end_time
        try:
            if _p778_override:
                self.sync._submit_anchor_move(
                    forced_t0=mcu_now + min(self.lead_time, MAX_T0_LOOKAHEAD_S))
            else:
                kw = {'skip_enable': True} if self.idle_motor_disable else {}
                self.sync._submit_anchor_move(speed=self.idle_anchor_speed, **kw)
            self._last_idle_anchor_time = mcu_now
            if self._needs_overflow_prime and self._last_move_end_time != lme_before:
                self._needs_overflow_prime = False
            if self._can_idle_disable(_p778_override, _print_state_known):
                self._schedule_stepper_disable()
            logging.info("buffer_feeder: %s anchor fired (gap=%.1fs, threshold=%.1fs)",
                         self._state.lower(), gap_moves, self.idle_anchor_gap)
        except Exception:
            logging.exception("buffer_feeder: idle/auto anchor failed")

    def _mark_hall1_active(self):
        # HALL2+HALL1 simultaneously means mechanical end-stop -> instant overflow.
        if self.hall_full:
            self._enter_overflow()
        elif self._hall1_active_since is None:
            self._hall1_active_since = self.reactor.monotonic()
    def _mark_hall1_cleared(self):
        self._hall1_active_since = None
    def _prepare_post_jam_recovery(self):
        end = self._current_move['end_time'] if self._current_move is not None else 0.0
        self._last_move_end_time, self._stepcompress_primed = max(end, self._mcu_now()), False
        self._arm_critical_action_guard('jam_exit')
