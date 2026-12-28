"""Motion control for the buffer feeder."""
import collections
import configparser
from dataclasses import dataclass
import logging
import math
from typing import Optional

from ._buffer_config import (
    ANCHOR_NUDGE_MM, MAIN_TICK_INTERVAL, MAX_T0_LOOKAHEAD_S, REPRIME_GAP_S,
    STATE_AUTO, STATE_MANUAL_RETRACT, STATE_OVERFLOW, Hall1Context, SubmitResult)


HIGH_FLOW_EXIT_HYSTERESIS_MM3S = 1.0
HIGH_FLOW_CARRY_GRACE_S = 0.75
POST_FULL_H3_DWELL_S = 0.50
POST_FULL_RECOVERY_S = 1.00
POST_FULL_RECOVERY_CHUNK_MM = 3.0
FEED_SPEED_EPSILON = 1e-6


def hall3_refill_speed(velocity, floor, gain, speed_cap):
    if velocity < floor - FEED_SPEED_EPSILON:
        return min(floor, speed_cap)
    return min(max(velocity * gain, floor), speed_cap)


class ExtruderVelocityTracker:


    def __init__(self, owner, printer, *, extruder_name='extruder',
                 sample_interval=0.020, window_size=0.3, filament_diameter=1.75):
        self.owner, self.printer = owner, printer
        self.extruder_name = extruder_name
        self.sample_interval = sample_interval
        self.window_size = window_size
        self._cross_section = math.pi * (filament_diameter / 2.0) ** 2
        self._samples = collections.deque()
        self._extruder = self._mcu = None
        self._last_sample_time = self._forward_position = None
        self._extruded_distance = 0.0

    def _get_extruder(self):
        if self._extruder is None:
            self._extruder = self.printer.lookup_object(self.extruder_name, None)
        return self._extruder
    def _get_mcu(self):
        if self._mcu is None:
            try:
                self._mcu = self.printer.lookup_object('mcu', None)
            except (KeyError, AttributeError):
                self._mcu = None
        return self._mcu

    def _read_position(self, ext, eventtime):
        """Prefer MCU step history to the planned extruder position."""
        find_past = getattr(ext, 'find_past_position', None)
        if find_past is not None:
            mcu = self._get_mcu()
            try:
                print_time = eventtime if mcu is None else mcu.estimated_print_time(eventtime)
                return float(find_past(print_time))
            except (AttributeError, TypeError, ValueError):
                pass
        return float(getattr(ext, 'last_position', 0.0))

    def tick(self, eventtime):
        if (self._last_sample_time is not None
            and (eventtime - self._last_sample_time < self.sample_interval - 1e-6)):
            return
        ext = self._get_extruder()
        if ext is None:
            return
        try:
            position = self._read_position(ext, eventtime)
        except (AttributeError, TypeError):
            return
        if (self._last_sample_time is not None
                and eventtime - self._last_sample_time > self.window_size + 1e-6):
            self._samples.clear()
        self._samples.append((eventtime, position))
        cutoff = eventtime - self.window_size
        # Keep the sample preceding the cutoff for linear interpolation.
        while len(self._samples) > 1 and self._samples[1][0] <= cutoff:
            self._samples.popleft()
        if self._forward_position is None or position > self._forward_position:
            if self._forward_position is not None:
                self._extruded_distance += position - self._forward_position
            self._forward_position = position
        self._last_sample_time = eventtime

    def get_extruded_distance(self):
        return self._extruded_distance
    def get_velocity(self):
        if len(self._samples) < 2:
            return 0.0
        (t0, p0), (t1, p1) = self._samples[0], self._samples[-1]
        cutoff = t1 - self.window_size
        if t0 < cutoff:
            t_next, p_next = self._samples[1]
            p0 += (p_next - p0) * (cutoff - t0) / (t_next - t0)
            t0 = cutoff
        dt = t1 - t0
        return 0.0 if dt < 1e-6 else max(0.0, (p1 - p0) / dt)
    def get_volumetric_flow(self):
        return self.get_velocity() * self._cross_section
    def set_filament_diameter(self, filament_diameter):
        self._cross_section = math.pi * (filament_diameter / 2.0) ** 2
    def is_ready(self):
        return (len(self._samples) >= 2
                and self._samples[-1][0] - self._samples[0][0] >= self.window_size - 1e-6)
    def reset(self):
        self._samples.clear()
        self._last_sample_time = self._forward_position = None
        self._extruded_distance = 0.0


@dataclass(frozen=True)
class FeedDemandSnapshot:
    eventtime: float
    hall_overflow: bool
    hall_full: bool
    hall_empty: bool
    velocity_ready: bool
    extruder_velocity: float
    volumetric_flow: float

@dataclass(frozen=True)
class FeedSpeedSettings:
    min_feed_floor: float
    feed_hysteresis_stop_factor: float
    feed_speed: float
    hall3_demand_gain: float
    feed_speed_gain: float
    high_flow_mm3s_threshold: float


class FeedSpeedController:
    def __init__(self, debug_event=None):
        self._debug_event = debug_event or (lambda *args, **kwargs: None)
        self._modulator_feeding = self._high_flow_active_latched = False
        self._high_flow_carry_armed_until = 0.0
        self._post_full_bias_clamp, self._post_full_h3_since = False, None
        self._post_full_recovery_until = 0.0

    def _arm_high_flow_carry(self, eventtime, reason):
        """Extend a live feed episode while the velocity window catches up."""
        until = eventtime + HIGH_FLOW_CARRY_GRACE_S
        if until > self._high_flow_carry_armed_until + 1e-6:
            self._high_flow_carry_armed_until = until
            self._debug_event('high_flow_arm', "arm until %.3f reason=%s", until, reason,
                min_interval=0.25)
    def _disarm_high_flow_carry(self, reason):
        if self._high_flow_carry_armed_until <= 0.0:
            return
        self._high_flow_carry_armed_until = 0.0
        self._debug_event('high_flow_disarm', "disarm reason=%s", reason, min_interval=0.25)
    def _is_high_flow_carry_armed(self, eventtime):
        if self._high_flow_carry_armed_until <= 0.0:
            return False
        armed = eventtime < self._high_flow_carry_armed_until
        if not armed:
            self._disarm_high_flow_carry('grace_expired')
        return armed
    def _is_high_flow_active(self, flow_mm3_s, threshold):
        if threshold <= 0.0:
            active = False
        else:
            exit_threshold = (max(0.0, threshold - HIGH_FLOW_EXIT_HYSTERESIS_MM3S)
                              if self._high_flow_active_latched else threshold)
            active = flow_mm3_s >= exit_threshold
        if active != self._high_flow_active_latched:
            self._debug_event('high_flow_state', "active=%s flow=%.1f threshold=%.1f", active,
                flow_mm3_s, threshold, min_interval=0.0)
            self._high_flow_active_latched = active
        return active

    def _arm_post_full_bias_clamp(self, reason):
        """Suppress neutral-zone surplus until fresh HALL3 demand."""
        if self._post_full_bias_clamp:
            return
        self._post_full_bias_clamp, self._post_full_h3_since = True, None
        self._post_full_recovery_until = 0.0
        self._debug_event('post_full_bias_on', "clamp neutral bias reason=%s", reason,
            min_interval=0.25)
    def _clear_post_full_bias_clamp(self, reason, eventtime, recovery_time=None):
        if not self._post_full_bias_clamp:
            return
        self._post_full_bias_clamp, self._post_full_h3_since = False, None
        if reason == 'hall3_demand':
            # Start recovery after preceding demand reads and diagnostics.
            clear_time = recovery_time() if recovery_time is not None else eventtime
            self._post_full_recovery_until = clear_time + POST_FULL_RECOVERY_S
        self._debug_event('post_full_bias_off', "release neutral bias clamp reason=%s", reason,
            min_interval=0.25)
    def _post_full_recovery_active(self, eventtime):
        if self._post_full_recovery_until <= 0.0:
            return False
        recovering = eventtime < self._post_full_recovery_until
        if not recovering:
            self._post_full_recovery_until = 0.0
        return recovering
    def effective_interrupt_chunk_mm(self, eventtime, configured_chunk):
        recovering = self._post_full_bias_clamp or self._post_full_recovery_active(eventtime)
        return min(configured_chunk, POST_FULL_RECOVERY_CHUNK_MM) if recovering else configured_chunk

    def compute_target_speed(self, snapshot, settings, *, recovery_time=None):
        """HALL3 requires live demand; the idle arm can also sit at HALL3."""
        floor = settings.min_feed_floor
        epsilon, stop_floor = FEED_SPEED_EPSILON, floor * settings.feed_hysteresis_stop_factor
        eventtime = snapshot.eventtime
        overflow = snapshot.hall_overflow
        if overflow or snapshot.hall_full:
            self._modulator_feeding = self._high_flow_active_latched = False
            if overflow:
                self._disarm_high_flow_carry('hall_overflow')
                self._clear_post_full_bias_clamp('hall_overflow', eventtime)
            else:
                self._disarm_high_flow_carry('hall_full')
                self._arm_post_full_bias_clamp('hall_full')
            return 0.0
        vel_ready = snapshot.velocity_ready
        extruder_vel = snapshot.extruder_velocity if vel_ready else 0.0
        flow = snapshot.volumetric_flow if vel_ready else 0.0
        high_flow_active = self._is_high_flow_active(flow, settings.high_flow_mm3s_threshold)
        carry_armed = self._is_high_flow_carry_armed(eventtime)
        hall_empty = snapshot.hall_empty
        if not vel_ready or extruder_vel <= epsilon:
            self._modulator_feeding = False
            return 0.0
        if hall_empty:
            if self._post_full_bias_clamp:
                if self._post_full_h3_since is None:
                    self._post_full_h3_since = eventtime
                if (eventtime - self._post_full_h3_since) < POST_FULL_H3_DWELL_S:
                    self._debug_event('post_full_h3_hold',
                        "limit H3 boost after hall2 vel=%.3f dwell=%.3f/%.3f", extruder_vel,
                        eventtime - self._post_full_h3_since, POST_FULL_H3_DWELL_S, min_interval=0.25)
                    self._modulator_feeding = True
                    return min(max(extruder_vel, floor), settings.feed_speed)
            self._clear_post_full_bias_clamp('hall3_demand', eventtime, recovery_time=recovery_time)
            self._arm_high_flow_carry(eventtime, 'hall3_demand')
            self._modulator_feeding = True
            return hall3_refill_speed(
                extruder_vel, floor, settings.hall3_demand_gain, settings.feed_speed)
        if self._post_full_bias_clamp:
            self._post_full_h3_since = None
            below_floor = extruder_vel < floor - epsilon
            self._modulator_feeding = not below_floor
            return 0.0 if below_floor else min(extruder_vel, settings.feed_speed)
        proposed = extruder_vel * settings.feed_speed_gain
        if proposed >= floor - epsilon:
            self._arm_high_flow_carry(eventtime, 'betweenzone_above_floor')
            self._modulator_feeding = True
            return min(proposed, settings.feed_speed)
        if self._modulator_feeding and carry_armed and proposed >= stop_floor - epsilon:
            self._debug_event('high_flow_hysteresis_hold',
                'hold below-floor carry flow=%.1fmm3/s vel=%.3f target=%.3f stop_floor=%.3f', flow,
                extruder_vel, proposed, stop_floor, min_interval=1.0)
            return min(proposed, settings.feed_speed)
        # Keep the explicit below-floor comparison for unordered float values.
        if proposed < floor - epsilon and high_flow_active and carry_armed:
            self._arm_high_flow_carry(eventtime, 'high_flow_carry')
            self._debug_event('high_flow_carry', "allow below-floor carry flow=%.1fmm3/s vel=%.3f "
                "target=%.3f threshold=%.1f armed_left=%.3f", flow, extruder_vel, proposed,
                settings.high_flow_mm3s_threshold,
                max(0.0, self._high_flow_carry_armed_until - eventtime), min_interval=1.0)
            self._modulator_feeding = True
            return min(proposed, settings.feed_speed)
        if proposed < floor - epsilon and high_flow_active and not carry_armed:
            self._debug_event('high_flow_block_unarmed',
                'block below-floor restart flow=%.1fmm3/s vel=%.3f target=%.3f threshold=%.1f', flow,
                extruder_vel, proposed, settings.high_flow_mm3s_threshold, min_interval=1.0)
        self._modulator_feeding = False
        return 0.0


class AutoRefill:
    @classmethod
    def from_config(cls, owner, config):
        if not config.getboolean('auto_refill_mcu_stop', False):
            return None
        if not owner.use_flush_callback_bang_bang:
            raise config.error('auto_refill_mcu_stop requires flush-callback AUTO')
        surplus = config.getfloat('auto_refill_jam_surplus_mm', above=0.)
        pins = owner.printer.lookup_object('pins')
        # Match the Hall monitor's shared pin and active polarity.
        pin = pins.parse_pin(config.get('hall_full_pin'), can_invert=True, can_pullup=True)
        pin['invert'] = not pin['invert']
        endstop = pin['chip'].setup_pin('endstop', pin)
        if endstop.get_mcu() is not owner.stepper.get_mcu():
            raise config.error('HALL2 and the Buffer stepper must share an MCU')
        endstop.add_stepper(owner.stepper)
        import chelper
        _, lib = chelper.get_ffi()
        return cls(owner, endstop, lambda t: lib.trapq_set_position(owner.trapq, t, 0., 0., 0.),
                   surplus)

    def __init__(self, owner, endstop, trim, jam_surplus):
        self.owner, self.endstop, self.trim = owner, endstop, trim
        self.jam_surplus = jam_surplus
        self.completion = self.armed_at = self.cycle_start = self.baseline = None
        self.stopping = self.finalizing = self.fault = self.appending = False
        self.reserve_reported = self.wait_hall3_release = False
        self.timer = None

    @property
    def owns_motion(self):
        return self.completion is not None or self.finalizing or self.fault
    def _raw_active(self, sensor):
        owner = self.owner
        return owner._pin_raw_state[sensor] != owner._pin_polarity_flip[sensor]
    def _can_feed(self):
        owner = self.owner
        return (owner._state == STATE_AUTO and not owner._halt_requested
            and not owner._bang_bang_suspended and not owner._jam_active and not owner._auto_off_by_user
            and owner.entrance_detected and owner._stepper_synced_to is None and not owner.hall_overflow
            and not self._raw_active('hall_overflow') and not owner.hall_full
            and not self._raw_active('hall_full') and not owner._stepper_disable_in_progress
            and not owner._global_disable_in_progress)

    def request_stop(self, require_hall3_edge=False):
        if require_hall3_edge and self.owner.hall_empty:
            self.wait_hall3_release = True
        if self.completion is not None:
            self.stopping = True
    def start_timer(self):
        reactor = self.owner.reactor
        self.timer = reactor.register_timer(self._timer_tick, reactor.NOW)
    def stop_timer(self):
        if self.timer is not None:
            self.owner.reactor.unregister_timer(self.timer)
            self.timer = None
    def _timer_tick(self, eventtime):
        self.tick(eventtime)
        return eventtime + MAIN_TICK_INTERVAL
    def _position(self, now):
        owner = self.owner
        return (owner.stepper.get_past_mcu_position(now) * owner.stepper.get_step_dist(),
                owner.velocity_tracker.get_extruded_distance())

    def tick(self, eventtime):
        owner = self.owner
        if self.fault or self.finalizing:
            return
        now = owner.stepper.get_mcu().estimated_print_time(eventtime)
        try:
            if self.completion is not None:
                allowed, phase = False, None
                if not self.stopping and not self.completion.test() and self._can_feed():
                    allowed, phase = owner._auto_submit_permission(eventtime)
                if not allowed:
                    self._finish(now)
                    if phase == 'inactive':
                        owner._maybe_park_full_on_print_end(eventtime,
                                                           owner._get_print_stats_state(eventtime))
                return
            if self.wait_hall3_release:
                self.wait_hall3_release = owner.hall_empty
                return
            if (not owner.hall_empty or not self._can_feed() or owner._pending_remaining_mm > 0
                or (owner._current_move is not None and owner._current_move['end_time'] > now)
                or not owner._auto_submit_permission(eventtime)[0]):
                return
            ready, velocity = owner._get_tracker_velocity()
            if not ready or velocity <= 0.:
                return
            self.baseline = self._position(now)
            self.cycle_start, self.reserve_reported = eventtime, False
            self.armed_at = max(now + owner.lead_time, owner.motion_queuing.last_step_gen_time + 0.001)
            self.completion = self.endstop.home_start(self.armed_at, 0.000015, 4, 0.002)
        except Exception as exc:
            self.fault = True
            owner._trigger_jam('HALL2_STOP', str(exc))

    def _finish(self, now):
        owner = self.owner
        self.finalizing = self.stopping = True
        try:
            # Discard the stale trajectory before home_wait resets the
            # step clock and synchronizes the actual MCU position.
            self.trim(now)
            trigger_time = self.endstop.home_wait(max(now, self.armed_at + 0.001))
            if owner.hall_full and trigger_time <= 0.:
                raise RuntimeError('HALL2 aktiv, aber kein Stopp von der Buffer-MCU bestaetigt')
            owner.stepper.set_position((0., 0., 0.))
            owner._commanded_pos, owner._current_move = 0., None
            owner._last_move_end_time = owner.stepper.get_mcu().estimated_print_time(
                owner.reactor.monotonic())
            owner._stepcompress_primed = False
            owner._halt_motion()
            if owner.hall_empty and trigger_time > 0.:
                mcu = owner.stepper.get_mcu()
                if mcu.estimated_print_time(owner._pin_change_time['hall_empty']) <= trigger_time:
                    self.wait_hall3_release = True
            self.completion, self.stopping = None, False
        finally:
            self.finalizing = False

    def _can_continue(self):
        return (self.completion is not None and not self.stopping and not self.fault
                and not self.completion.test() and self._can_feed())
    def target_speed(self):
        owner = self.owner
        if not self._can_continue():
            return 0.
        ready, velocity = owner._get_tracker_velocity()
        if not ready or velocity <= 0.:
            return 0.
        return hall3_refill_speed(velocity, owner.min_feed_floor,
                                  owner.hall3_demand_gain, owner.feed_speed)
    def check_jam(self, eventtime):
        owner = self.owner
        if not self._can_continue() or eventtime - self.cycle_start < owner.jam_supply_dwell_time:
            return
        now = owner.stepper.get_mcu().estimated_print_time(eventtime)
        fed, extruded = self._position(now)
        initial_fed, initial_extruded = self.baseline
        surplus = (fed - initial_fed) - (extruded - initial_extruded)
        if surplus >= self.jam_surplus:
            owner._trigger_jam('SUPPLY',
                'Buffer [%s] HALL2 trotz %.1f mm Foerderueberschuss frei' % (owner.name, surplus))
        elif not self.reserve_reported and fed > initial_fed:
            self.reserve_reported = True
            owner._respond('Buffer [%s] HALL2 frei: zu wenig Foerderreserve (%.1f mm)'
                           % (owner.name, surplus))


class PendingStreamLifecycle:
    def __init__(self, owner):
        self.owner = owner
    def start(self, remaining_mm, direction, speed, chunk_cap):
        self.finish()
        if remaining_mm > 0.:
            owner = self.owner
            owner._pending_remaining_mm = remaining_mm
            owner._pending_direction, owner._pending_speed = direction, speed
            owner._pending_submit_chunk_cap = chunk_cap
    def advance(self, queued_mm, speed):
        owner = self.owner
        owner._pending_speed = speed
        owner._pending_remaining_mm = max(0., owner._pending_remaining_mm - queued_mm)
        if owner._pending_remaining_mm <= 0.:
            self.finish()
    def finish(self):
        owner = self.owner
        owner._pending_remaining_mm, owner._pending_submit_chunk_cap = 0., None
        owner._park_full_active = False
    def discard_overflow_resume(self, *, clear_interrupted_state=False,
                                clear_motion_details=False, clear_follow=False):
        owner = self.owner
        owner._overflow_resume_mm = 0.
        if clear_interrupted_state:
            owner._overflow_interrupted_state = None
        if clear_motion_details:
            owner._overflow_resume_dir, owner._overflow_resume_spd = 0, 0.
        if clear_follow:
            owner._overflow_interrupted_follow = False


class DisableCoordinator:
    def __init__(self, stepper_enable):
        self.stepper_enable = stepper_enable
        stepper_enable._buffer_disable_owners = []
        stepper_enable._buffer_set_motors_enable = stepper_enable.set_motors_enable
        stepper_enable.set_motors_enable = self.set_motors_enable
    @classmethod
    def register(cls, stepper_enable, owner):
        coordinator = getattr(stepper_enable, '_buffer_disable_coordinator', None)
        if coordinator is None:
            coordinator = cls(stepper_enable)
            stepper_enable._buffer_disable_coordinator = coordinator
        if owner not in stepper_enable._buffer_disable_owners:
            stepper_enable._buffer_disable_owners.append(owner)
        return coordinator

    def set_motors_enable(self, stepper_names, enable):
        se = self.stepper_enable
        names = list(stepper_names)
        owners = [owner for owner in se._buffer_disable_owners if owner.stepper.get_name() in names]
        if enable or not owners:
            return se._buffer_set_motors_enable(names, enable)
        previous = [(owner, owner._global_disable_in_progress) for owner in owners]
        for owner in owners:
            owner._global_disable_in_progress = True
        try:
            result = se._buffer_set_motors_enable(names, enable)
            for owner in owners:
                # A deliberate global motor-off also cancels unsent work;
                # otherwise a later idle flush can re-enable an old prime.
                owner._halt_motion()
                owner._needs_overflow_prime = False
            return result
        finally:
            for owner, was_disabling in previous:
                owner._global_disable_in_progress = was_disabling


class SyncCoordinator:
    def __init__(self, owner):
        self.owner = owner
        self.printer, self.reactor = owner.printer, owner.reactor
        self.motion_queuing = self.trapq = self.trapq_append = None

    def setup_trapq(self, config):
        missing_msg = (
            "buffer_feeder requires Klipper's motion_queuing module. "
            "Install a recent mainline Klipper build that provides "
            "'motion_queuing' before loading [buffer_feeder]."
        )
        cfg_errors = [configparser.Error]
        for candidate in (getattr(self.printer, 'config_error', None),
                          getattr(config, 'error', None)):
            if (isinstance(candidate, type) and issubclass(candidate, BaseException)
                    and candidate not in cfg_errors):
                cfg_errors.append(candidate)
        try:
            self.motion_queuing = self.printer.load_object(config, 'motion_queuing')
        except (KeyError, AttributeError) as exc:
            raise config.error(missing_msg) from exc
        except tuple(cfg_errors) as exc:
            msg = str(exc)
            if ("Unable to load module 'motion_queuing'" not in msg
                    and "Module 'motion_queuing' not found" not in msg):
                raise
            raise config.error(missing_msg) from exc
        required = ('allocate_trapq', 'lookup_trapq_append', 'check_step_generation_scan_windows',
            'note_mcu_movequeue_activity',)
        missing = [name for name in required if not hasattr(self.motion_queuing, name)]
        if missing:
            raise config.error("buffer_feeder requires a newer motion_queuing API. "
                'Missing: %s. Update Klipper mainline before loading [buffer_feeder].'
                % ", ".join(sorted(missing)))
        self.trapq = self.motion_queuing.allocate_trapq()
        self.trapq_append = self.motion_queuing.lookup_trapq_append()

    def _submit_anchor_move(self, *, forced_t0=None, skip_enable=False, speed=10.0):
        owner = self.owner
        if not skip_enable:
            owner._enable_stepper()
        anchor_dir = -1.0 if owner.hall_overflow else 1.0
        owner._submit_move(anchor_dir * ANCHOR_NUDGE_MM, speed, forced_t0=forced_t0,
            skip_enable=skip_enable, retain_skipped_distance=False)
        owner._wait_for_move_done(direction=int(anchor_dir))
        return anchor_dir
    def anchor_step(self):
        anchor_dir = self._submit_anchor_move()
        self.owner._respond("Stepcompress anchor primed (boot %s 0.05mm)"
                            % ("retract" if anchor_dir < 0 else "feed"))

    def _reset_to_own_trapq(self):
        owner = self.owner
        owner.stepper.set_trapq(self.trapq)
        owner.stepper.set_position((0., 0., 0.))
        self.motion_queuing.check_step_generation_scan_windows()

    def sync_to_extruder(self, extruder_name):
        owner = self.owner
        if owner._stepper_synced_to is not None:
            if owner._stepper_synced_to == extruder_name:
                owner._respond("Buffer-Feeder already synced to '%s' — no-op" % extruder_name)
                return
            raise owner._cmd_error("Buffer-Feeder already synced to '%s' — call "
                "BUFFER_UNSYNC before syncing to '%s'" % (owner._stepper_synced_to, extruder_name))
        extruder = owner.printer.lookup_object(extruder_name)
        if not hasattr(extruder, 'get_trapq'):
            raise owner._cmd_error(f"Object '{extruder_name}' is not an extruder (no get_trapq method)")
        mcu_now = owner.stepper.get_mcu().estimated_print_time(owner.reactor.monotonic())
        gap = mcu_now - owner._last_move_end_time
        if gap > REPRIME_GAP_S:
            # A toolhead anchor could skip the refresh during a print.
            anchor_t0 = mcu_now + min(owner.lead_time, MAX_T0_LOOKAHEAD_S)
            anchor_dir = self._submit_anchor_move(forced_t0=anchor_t0)
            owner._respond('Sync prep: own-trapq cursor refreshed (idle %.1fs, anchor %s 0.05mm)'
                % (gap, "retract" if anchor_dir < 0 else "feed"))
        toolhead = owner.printer.lookup_object('toolhead')
        try:
            toolhead.flush_step_generation()
            ext_pos = extruder.last_position
            owner.stepper.set_position((ext_pos, 0., 0.))
            owner.stepper.set_trapq(extruder.get_trapq())
            self.motion_queuing.check_step_generation_scan_windows()
        except Exception:
            # Keep own-queue submits blocked if the trapq rollback fails.
            try:
                self._reset_to_own_trapq()
            except Exception:
                logging.exception("buffer_feeder: sync rollback failed — arming sync "
                    "latch, own-trapq submits stay blocked")
                synced_to = extruder_name
            else:
                synced_to = None
            owner._commanded_pos, owner._stepcompress_primed = 0.0, False
            owner._stepper_synced_to = synced_to
            raise
        owner._arm_critical_action_guard('sync_to_extruder')
        owner._stepper_synced_to = extruder_name
        owner._stepcompress_primed = True
        owner._enable_stepper()
        owner._respond("Buffer-Feeder synced to '%s' — follows extruder moves" % extruder_name)

    def unsync_if_synced(self):
        owner = self.owner
        if owner._stepper_synced_to is None:
            return False
        try:
            toolhead = owner.printer.lookup_object('toolhead')
            toolhead.flush_step_generation()
            owner.stepper.set_position((0., 0., 0.))
            owner.stepper.set_trapq(self.trapq)
            self.motion_queuing.check_step_generation_scan_windows()
        except Exception:
            try:
                self._reset_to_own_trapq()
            except Exception:
                logging.exception("buffer_feeder: unsync recovery failed — sync "
                    'latch kept, submits stay blocked (retry BUFFER_UNSYNC)')
            else:
                owner._commanded_pos, owner._stepcompress_primed = 0.0, False
                owner._stepper_synced_to = None
            raise
        owner._arm_critical_action_guard('unsync')
        owner._stepper_synced_to, owner._commanded_pos = None, 0.0
        now_pt = owner.stepper.get_mcu().estimated_print_time(owner.reactor.monotonic())
        owner._last_move_end_time = max(owner._last_move_end_time, now_pt + owner.lead_time)
        if owner._state == STATE_OVERFLOW and not owner.hall_overflow:
            owner._exit_overflow()
        return True


@dataclass(frozen=True)
class AnchorPlan:
    t0: Optional[float]
    skip_reason: Optional[str] = None
    rate_limit_idle_anchor: bool = False
    clamp_last_move_end_time: Optional[float] = None
    toolhead_time: Optional[float] = None
    enable_floor: Optional[float] = None
    forced_t0_clamped: bool = False
    skipped_t0: Optional[float] = None

@dataclass(frozen=True)
class AnchorSnapshot:
    forced_t0: Optional[float]
    mcu_now: float
    was_primed: bool
    need_reprime: bool
    streaming: bool
    has_current_move: bool
    current_move_end: float
    last_move_end_time: float
    last_enable_schedule_time: float
    lead_time: float
    max_t0_lookahead: float

@dataclass(frozen=True)
class ToolheadAnchorRequest:
    mcu_now: float
    enable_floor: float
    current_end_floor: float
    max_t0_lookahead: float

@dataclass(frozen=True)
class ToolheadAnchorSnapshot:
    toolhead_time: float
    last_move_end_time: float
    idle_anchor_mode: str
    lead_time: float


def prepare_anchor(snapshot):
    stale_anchor = snapshot.last_move_end_time <= snapshot.mcu_now
    # Forced streaming proved generator progress. Legacy streaming still needs a fresh anchor.
    drop_enable_floor = (snapshot.streaming and snapshot.has_current_move and snapshot.was_primed
        and not snapshot.need_reprime and (snapshot.forced_t0 is not None or not stale_anchor))
    en = 0.0 if drop_enable_floor else snapshot.last_enable_schedule_time
    # HALT can roll back the anchor without cancelling steps already generated.
    current_end_floor = (snapshot.current_move_end if snapshot.has_current_move
        and snapshot.current_move_end > snapshot.mcu_now else 0.0)
    if snapshot.forced_t0 is not None:
        forced_t0 = snapshot.forced_t0
        clamped = forced_t0 > snapshot.mcu_now + snapshot.max_t0_lookahead
        if clamped:
            forced_t0 = snapshot.mcu_now + snapshot.lead_time
        return AnchorPlan(t0=max(forced_t0, snapshot.last_move_end_time, en, snapshot.mcu_now,
            current_end_floor), enable_floor=en, forced_t0_clamped=clamped)
    if snapshot.last_move_end_time > snapshot.mcu_now + snapshot.lead_time:
        return AnchorPlan(t0=max(snapshot.last_move_end_time, en), enable_floor=en)
    return ToolheadAnchorRequest(snapshot.mcu_now, en, current_end_floor, snapshot.max_t0_lookahead)


def finish_toolhead_anchor(request, snapshot):
    t0 = max(snapshot.toolhead_time + snapshot.lead_time, snapshot.last_move_end_time,
             request.enable_floor, request.current_end_floor)
    if snapshot.idle_anchor_mode == 'silent':
        t0 = max(t0, request.mcu_now + snapshot.lead_time)
    if t0 > request.mcu_now + request.max_t0_lookahead:
        # Clamping would go behind an already advanced last_step_clock.
        # Skip and let the flush callback supply its race-free anchor.
        return AnchorPlan(t0=None, skip_reason='far_future_toolhead_anchor',
            rate_limit_idle_anchor=True, clamp_last_move_end_time=(request.mcu_now
            if snapshot.last_move_end_time > request.mcu_now + request.max_t0_lookahead else None),
            toolhead_time=snapshot.toolhead_time, enable_floor=request.enable_floor, skipped_t0=t0)
    return AnchorPlan(t0=t0, toolhead_time=snapshot.toolhead_time, enable_floor=request.enable_floor)


class MotionMixin:
    def _disable_in_progress(self):
        return (getattr(self, '_stepper_disable_in_progress', False)
                or getattr(self, '_global_disable_in_progress', False))
    def _schedule_time_for_enable_toggle(self):
        """Use only MCU and buffer floors; toolhead lookup can flush lookahead."""
        mcu_now = self.stepper.get_mcu().estimated_print_time(self.reactor.monotonic())
        pt = max(mcu_now + self.lead_time, self._last_move_end_time + self.lead_time,
            self._last_enable_schedule_time + self.lead_time)
        self._last_enable_schedule_time = pt
        return pt
    def _schedule_stepper_disable(self):
        if self._stepper_synced_to is None:
            if self._move_in_flight():
                self._pending_disable = True
            else:
                self._disable_stepper()
    def _enable_stepper(self):
        if self._disable_in_progress() or self._stepper_enable is None:
            return
        self._pending_disable = self._silent_idle_disabled = False
        self._toggle_stepper('enable')

    def _install_stepper_disable_guard(self, stepper_enable=None):
        handle = self._stepper_enable
        if getattr(self, '_guarded_stepper_enable', None) is not handle:
            self._raw_motor_disable = handle.motor_disable
            self._guarded_stepper_enable = handle
            handle.motor_disable = self._guard_motor_disable
        if stepper_enable is not None and callable(getattr(stepper_enable, 'set_motors_enable', None)):
            DisableCoordinator.register(stepper_enable, self)
    def _guard_global_stepper_disable(self, stepper_names, enable):
        se = self.printer.lookup_object('stepper_enable')
        return se._buffer_disable_coordinator.set_motors_enable(stepper_names, enable)
    def _guard_motor_disable(self, print_time):
        if getattr(self, '_stepper_disable_in_progress', False):
            return
        self._stepper_disable_in_progress = True
        try:
            move_end = self._queued_move_end(default=0.0)
            if self.motion_queuing.last_step_gen_time < move_end:
                # The global flush may have taken its snapshot before a prime.
                self.motion_queuing.flush_all_steps()
                if self.motion_queuing.last_step_gen_time < move_end:
                    raise self._cmd_error('Buffer motor disable: incomplete step generation')
                print_time = max(print_time, self._schedule_time_for_enable_toggle())
            self._last_enable_schedule_time = max(self._last_enable_schedule_time, print_time)
            result = self._raw_motor_disable(print_time)
            self._stepcompress_primed = self._pending_disable = False
            return result
        finally:
            self._stepper_disable_in_progress = False
    def _disable_stepper(self):
        # Wait for the step generator even after the MCU has passed move_end.
        move_end = self._queued_move_end(default=0.0)
        if self.motion_queuing.last_step_gen_time < move_end:
            self._pending_disable = True
            return
        self._pending_disable = self._stepcompress_primed = False
        if self._stepper_enable is not None:
            self._toggle_stepper('disable')
    def _toggle_stepper(self, action):
        try:
            pt = self._schedule_time_for_enable_toggle()
            getattr(self._stepper_enable, f'motor_{action}')(pt)
        except Exception:
            logging.exception(f"buffer_feeder: {action}_stepper failed")

    def _poll_load_endstop(self):
        return (self._load_endstop_move is not None
                and self._load_endstop_move.poll(self.reactor.monotonic()))
    def _tick_pending_chunk(self, eventtime):
        """Recheck HALL1 and HALL2 before the fixed-speed park-fill bypass."""
        if (self._disable_in_progress() or self._pending_remaining_mm <= 0
                or (self._load_endstop_move is not None and self._load_endstop_move.poll(eventtime))):
            return
        if self._abort_signalled() and (self._pending_direction > 0 or self._halt_requested):
            self.pending_stream.finish()
            return
        if self._pending_direction > 0 and self._state == STATE_AUTO and self.hall_full:
            self.pending_stream.finish()
            self._continuous_feed = False
            return
        if (self._pending_direction < 0 and self._state == STATE_MANUAL_RETRACT
            and not self.entrance_detected):
            self._halt_motion()
            self._respond("Retract-Burst gestoppt — Filament am Eingang weg")
            return
        if self._pending_speed <= 0:
            return
        sub_chunk_speed = self._pending_speed
        if (self._state == STATE_AUTO and self._pending_direction > 0 and not self._park_full_active):
            sub_chunk_speed = self._compute_target_feed_speed()
            if sub_chunk_speed <= 0.0:
                self.pending_stream.finish()
                self._continuous_feed = False
                return
            self._continuous_feed_speed = sub_chunk_speed
        cap = self._pending_submit_chunk_cap
        if cap is None or cap > self.max_move_chunk_mm:
            cap = self.max_move_chunk_mm
        chunk_duration = cap / sub_chunk_speed
        now_pt = self.stepper.get_mcu().estimated_print_time(eventtime)
        if self._last_move_end_time - now_pt <= chunk_duration * 0.5:
            chunk = min(self._pending_remaining_mm, cap)
            result = self._submit_single_trapezoid(self._pending_direction * chunk, sub_chunk_speed,
                streaming=True)
            if not self._poll_load_endstop() and result is SubmitResult.QUEUED:
                self.pending_stream.advance(chunk, sub_chunk_speed)

    def _flush_submit_streaming_chunk(self, step_gen_time, eventtime=None):
        target_speed = self._compute_target_feed_speed()
        if target_speed <= 0.0:
            self._debug_event('flush_no_demand',
                "no submit target_speed=0 hall1=%s hall2=%s hall3=%s ready=%s", self.hall_overflow,
                self.hall_full, self.hall_empty, self.velocity_tracker.is_ready(), min_interval=2.0)
            if self.buffer_debug_metrics:
                logging.debug('buffer_feeder: target_speed=0 - no submit (hall1=%s ready=%s)',
                    self.hall_overflow, self.velocity_tracker.is_ready())
            if self._continuous_feed:
                self._continuous_feed, self._continuous_feed_direction = False, 0
            return
        if eventtime is None:
            eventtime = self.reactor.monotonic()
        allowed, phase = self._auto_submit_permission(eventtime)
        if not allowed:
            vel_ready, extruder_vel = self._get_tracker_velocity()
            event_key = 'flush_skip_idle' if phase == 'inactive' else 'flush_skip_permission'
            self._debug_event(event_key, "skip phase=%s target=%.3f print_state=%s seen=%s "
                "vel_ready=%s vel=%.3f guard_left=%.3f guard_reason=%s", phase, target_speed,
                self._get_print_stats_state(eventtime), self._print_extrusion_seen, vel_ready,
                extruder_vel, self._critical_action_guard_remaining(eventtime),
                (self._critical_action_guard_reason or '-'), min_interval=1.0)
            if self.buffer_debug_metrics:
                logging.debug("buffer_feeder: permission-suppress auto-stream "
                    "(phase=%s target=%.1f guard_left=%.3f)", phase, target_speed,
                    self._critical_action_guard_remaining(eventtime))
            return
        current_end = self._queued_move_end()
        refill = self.auto_refill
        move_active = self._flush_move_in_flight(step_gen_time)
        if move_active:
            remaining = current_end - step_gen_time
            # The MCU-local stop protects the whole step-generation batch.
            lookahead = self.lead_time if refill is None else self.lead_time + 0.25
            if remaining > lookahead:
                self._debug_event('flush_skip_inflight', "skip in-flight remaining=%.3f lead=%.3f",
                    remaining, lookahead, min_interval=1.0)
                return  # too early, no new chunk yet
        if self._pending_remaining_mm > 0:
            self._debug_event('flush_skip_pending', "skip pending_remaining_mm=%.3f",
                self._pending_remaining_mm, min_interval=1.0)
            return  # sub-chunk pipeline already running
        submit_chunk_mm = self._effective_interrupt_chunk_mm(eventtime)
        if refill is not None:
            segment_mm = min(3., self.interrupt_chunk_mm)
            segments = min(6, max(1, int(0.6 * target_speed / segment_mm)))
            submit_chunk_mm = min(18., self.max_move_chunk_mm, segments * segment_mm)
        if (refill is None and move_active and submit_chunk_mm < self.interrupt_chunk_mm
                and remaining > 0.0):
            self._debug_event('flush_skip_recovery_drain',
                              "skip short recovery chunk remaining=%.3f lead=%.3f chunk=%.3f",
                              remaining, self.lead_time, submit_chunk_mm, min_interval=0.5)
            return
        anchor = current_end if move_active else step_gen_time + self.lead_time
        if refill is not None:
            anchor = max(anchor, refill.armed_at + 0.001)
        submit_speed = target_speed
        if refill is None and (not self.hall_empty or self._post_full_bias_clamp):
            # Neutral and HALL3 dwell track average delivery. For duration d/v + v/a,
            # use the lower root, or the triangular peak when the target is unreachable.
            triangular_peak = math.sqrt(self.accel * submit_chunk_mm)
            ratio = 2.0 * target_speed / triangular_peak
            submit_speed = (2.0 * target_speed / (1.0 + math.sqrt(1.0 - ratio * ratio))
                            if ratio < 1.0 else triangular_peak)
            _, velocity = self._get_tracker_velocity()
            refill_speed = hall3_refill_speed(velocity, self.min_feed_floor, self.hall3_demand_gain,
                self.feed_speed)
            # Bound compensation by HALL3 speed, or the target if custom gains invert them.
            submit_speed = min(submit_speed, max(target_speed, refill_speed), self.feed_speed)
        if not self._continuous_feed:
            self._feed_distance_accumulator, self._feed_deadline_time = 0.0, None
            self._continuous_feed, self._continuous_feed_direction = True, 1
        self._continuous_feed_speed = submit_speed
        self._debug_event('flush_submit', "submit speed=%.3f anchor=%.3f move_active=%s chunk=%.3f",
            submit_speed, anchor, move_active, submit_chunk_mm, min_interval=1.0)
        options = dict(forced_t0=anchor, streaming=move_active, submit_chunk_cap=submit_chunk_mm)
        if refill is None:
            self._submit_move(submit_chunk_mm, submit_speed, **options)
        else:
            refill.appending = True
            try:
                self._submit_move(submit_chunk_mm, submit_speed,
                                  retain_skipped_distance=False, **options)
            finally:
                refill.appending = False

    def _submit_move(self, signed_distance, speed, forced_t0=None, streaming=False,
                     submit_chunk_cap=None, skip_enable=False, retain_skipped_distance=True):
        refill = getattr(self, 'auto_refill', None)
        if refill is not None and refill.owns_motion and not refill.appending:
            raise self._cmd_error('Buffer AUTO HALL2 guard is still active')
        if (self._disable_in_progress() or signed_distance == 0 or speed <= 0
                or self._stepper_synced_to is not None):
            return
        if self._is_hall1_active(Hall1Context.SUBMIT_MOVE) and signed_distance > 0:
            logging.warning("buffer_feeder: forward move rejected — HALL1 active "
                            "(distance=%.1f speed=%.1f)", signed_distance, speed)
            self._continuous_feed = False
            self.pending_stream.finish()
            return
        self.pending_stream.finish()
        if not streaming:
            self._last_move_end_time = max(self._last_move_end_time, self._last_enable_schedule_time)
        distance_abs, direction = abs(signed_distance), 1.0 if signed_distance > 0 else -1.0
        chunk_cap = self.max_move_chunk_mm if submit_chunk_cap is None else submit_chunk_cap
        if chunk_cap > self.max_move_chunk_mm:
            chunk_cap = self.max_move_chunk_mm
        first_chunk = min(distance_abs, chunk_cap)
        result = self._submit_single_trapezoid(direction * first_chunk, speed, forced_t0=forced_t0,
            streaming=streaming, skip_enable=skip_enable)
        # Synthetic cursor anchors must not arm a retry stream.
        if self._poll_load_endstop() or (result is SubmitResult.SKIPPED and not retain_skipped_distance):
            return
        queued_mm = first_chunk if result is SubmitResult.QUEUED else 0.
        self.pending_stream.start(distance_abs - queued_mm, direction, speed, chunk_cap)

    def _submit_single_trapezoid(self, signed_distance, speed, forced_t0=None,
                                 streaming=False, skip_enable=False):
        """Queue a single profile, preserving timing across reentrant callbacks."""
        refill = getattr(self, 'auto_refill', None)
        if (refill is not None and refill.owns_motion
                and (not refill.appending or refill.target_speed() <= 0.)):
            return SubmitResult.SKIPPED
        if self._disable_in_progress() or self._stepper_synced_to is not None:
            return SubmitResult.SKIPPED
        mcu = self.stepper.get_mcu()
        mcu_now = mcu.estimated_print_time(self.reactor.monotonic())
        if forced_t0 is not None:
            self._sanitize_forced_t0_floors(mcu_now)
        gap = mcu_now - self._last_move_end_time
        was_primed = self._stepcompress_primed
        need_reprime = self._reprime_stepcompress_if_needed(forced_t0, gap)
        # Streaming already has an enabled motor. Silent anchors leave it off.
        if not streaming and not skip_enable:
            self._enable_stepper()
        # Reprime and enable may have advanced the clock.
        mcu_now = mcu.estimated_print_time(self.reactor.monotonic())
        t0 = self._compute_t0_anchor(forced_t0, mcu_now, was_primed, need_reprime, streaming)
        if (t0 is None or (refill is not None and refill.appending
                           and (t0 < refill.armed_at + 0.001 or refill.target_speed() <= 0.))
                or self._poll_load_endstop()):
            return SubmitResult.SKIPPED
        self._append_trapezoid_and_record(t0, signed_distance, speed)
        return SubmitResult.QUEUED

    def _sanitize_forced_t0_floors(self, mcu_now):
        """Drop stale future floors only when no queued move is still live."""
        if self._current_move is not None and self._current_move.get('end_time', 0.0) > mcu_now:
            return
        for name in ('_last_move_end_time', '_last_enable_schedule_time'):
            if getattr(self, name) > mcu_now + MAX_T0_LOOKAHEAD_S:
                logging.warning(
                    f"buffer_feeder: forced_t0 guard clamped stale {name} %.2fs ahead (no in-flight move)",
                    getattr(self, name) - mcu_now)
                setattr(self, name, mcu_now)
    def _reprime_stepcompress_if_needed(self, forced_t0, gap):
        """Refresh the cursor. A forced anchor must avoid a recursive flush."""
        need_reprime = not self._stepcompress_primed or (forced_t0 is None and gap > REPRIME_GAP_S)
        if not need_reprime:
            return False
        if forced_t0 is None:
            try:
                toolhead = self.printer.lookup_object('toolhead')
                toolhead.flush_step_generation()
                self._arm_critical_action_guard('flush_step_generation')
                logging.info(
                    'buffer_feeder: stepcompress re-primed via flush_step_generation (gap=%.1fs)', gap)
            except Exception:
                logging.exception("buffer_feeder: flush_step_generation failed")
        self.stepper.set_position((0., 0., 0.))
        self._commanded_pos, self._stepcompress_primed = 0.0, True
        return True

    def _plan_t0_anchor(self, forced_t0, mcu_now, was_primed, need_reprime, streaming):
        has_move = self._current_move is not None
        move_end = self._current_move.get('end_time', 0.0) if has_move else 0.0
        snapshot = AnchorSnapshot(forced_t0, mcu_now, was_primed, need_reprime, streaming, has_move,
            move_end, self._last_move_end_time, self._last_enable_schedule_time, self.lead_time,
            MAX_T0_LOOKAHEAD_S)
        plan = prepare_anchor(snapshot)
        if isinstance(plan, ToolheadAnchorRequest):
            # Toolhead lookup can flush; reread the move end and settings after it.
            th_time = self.printer.lookup_object('toolhead').get_last_move_time()
            plan = finish_toolhead_anchor(plan, ToolheadAnchorSnapshot(
                th_time, self._last_move_end_time, self.idle_anchor_mode, self.lead_time))
        if plan.forced_t0_clamped:
            logging.warning("buffer_feeder: forced_t0 clamped — was %.2fs "
                "ahead of mcu_now (far-future flush guard)", forced_t0 - mcu_now)
        if plan.skip_reason == "far_future_toolhead_anchor":
            logging.warning("buffer_feeder: anchor skipped — th_time %.2fs "
                "ahead, would corrupt last_step_clock " "(th_time=%.3f lme=%.3f en=%.3f mcu_now=%.3f)",
                plan.skipped_t0 - mcu_now, plan.toolhead_time, self._last_move_end_time,
                plan.enable_floor, mcu_now)
        return plan
    def _compute_t0_anchor(self, forced_t0, mcu_now, was_primed, need_reprime, streaming):
        plan = self._plan_t0_anchor(forced_t0, mcu_now, was_primed, need_reprime, streaming)
        if plan.t0 is not None:
            return plan.t0
        if plan.rate_limit_idle_anchor:
            self._last_idle_anchor_time = mcu_now
        if plan.clamp_last_move_end_time is not None:
            self._last_move_end_time = plan.clamp_last_move_end_time

    def _append_trapezoid_and_record(self, t0, signed_distance, speed):
        distance, direction = abs(signed_distance), 1.0 if signed_distance > 0 else -1.0
        accel = self.accel
        cruise_v, accel_time = speed, speed / accel
        accel_dist = 0.5 * accel_time * cruise_v
        if distance < 2. * accel_dist:
            cruise_v = math.sqrt(distance * accel)
            accel_time = cruise_v / accel
            cruise_time = 0.0
        else:
            cruise_time = (distance - 2. * accel_dist) / cruise_v
        decel_time = accel_time
        refill = getattr(self, 'auto_refill', None)
        if refill is not None and refill.appending:
            self._append_refill_segments(t0, distance, cruise_v, accel_time, cruise_time)
        else:
            self.trapq_append(self.trapq, t0, accel_time, cruise_time, decel_time, self._commanded_pos,
                0., 0., direction, 0., 0., 0., cruise_v, accel)
        end_time = t0 + accel_time + cruise_time + decel_time
        if self._load_endstop_move is not None:
            # The monitor must see the move before accounting advances.
            self._load_endstop_move.record(t0, distance, cruise_v, accel_time, cruise_time, accel)
        self._last_move_end_time = end_time
        self._commanded_pos += direction * distance
        self._current_move = {'end_time': end_time, 'direction': direction, 'distance': distance,
            'speed': cruise_v,}
        self._feed_distance_accumulator += distance
        self._accumulated_feed_distance += distance
        if self._measure_load_active and direction > 0:
            self._measure_load_distance += distance
        self.motion_queuing.note_mcu_movequeue_activity(end_time)
    def _append_refill_segments(self, t0, distance, cruise_v, accel_time, cruise_time):
        """Split one continuous profile into segments of at most 3 mm."""
        segment_mm = min(3., self.interrupt_chunk_mm)
        accel = self.accel
        accel_distance = 0.5 * accel_time * cruise_v
        cruise_end = accel_time + cruise_time
        total_time = cruise_end + accel_time
        start_time = start_distance = 0.
        for index in range(1, math.ceil(distance / segment_mm) + 1):
            end_distance = min(distance, index * segment_mm)
            if end_distance <= start_distance:
                break
            if end_distance < accel_distance:
                end_time = math.sqrt(2. * end_distance / accel)
            elif end_distance >= distance - accel_distance:
                end_time = total_time - math.sqrt(2. * (distance - end_distance) / accel)
            else:
                end_time = accel_time + (end_distance - accel_distance) / cruise_v
            accel_part = max(0., min(end_time, accel_time) - start_time)
            cruise_part = max(0., min(end_time, cruise_end) - max(start_time, accel_time))
            decel_part = max(0., end_time - max(start_time, cruise_end))
            start_v = min(cruise_v, accel * start_time, accel * (total_time - start_time))
            self.trapq_append(self.trapq, t0 + start_time, accel_part, cruise_part, decel_part,
                self._commanded_pos + start_distance, 0., 0., 1., 0., 0., start_v,
                start_v + accel * accel_part, accel)
            start_time, start_distance = end_time, end_distance

    def _on_mcu_flush(self, flush_time, step_gen_time):
        """Record every flush for the watchdog before applying submit guards."""
        self._last_mcu_flush_time = flush_time
        if self._disable_in_progress():
            return
        if not self.use_flush_callback_bang_bang:
            self._debug_flush_skip('disabled', "use_flush_callback_bang_bang=0",
                                   flush_time, step_gen_time)
        elif self._bang_bang_suspended:
            self._debug_flush_skip('suspended', "bang_bang_suspended=1", flush_time, step_gen_time)
        elif self._state != STATE_AUTO:
            self._debug_flush_skip('state', "state=%s", flush_time, step_gen_time, self._state)
        elif self._flush_should_defer_pending_itersolve(step_gen_time):
            self._debug_event('flush_defer_itersolve', "defer step_gen=%.3f current_end=%.3f primed=%s",
                step_gen_time, self._queued_move_end(), self._stepcompress_primed, min_interval=1.0)
        elif self._needs_overflow_prime:
            if self.auto_refill is not None and self.auto_refill.owns_motion:
                return
            self._debug_event('flush_overflow_prime', "prime via flush step_gen=%.3f lead=%.3f",
                step_gen_time, self.lead_time, min_interval=0.0)
            self._handle_overflow_prime_via_flush(step_gen_time)
        elif self._stepper_synced_to is not None:
            self._debug_event('flush_skip_synced', "skip synced_to_extruder=%s",
                self._stepper_synced_to, min_interval=5.0)
        elif self._is_hall1_active(Hall1Context.SUBMIT_MOVE):
            # Hard-safety: never feed forward into an overfilled buffer.
            self._debug_event('flush_skip_hall1', "skip hall1_active=1 state=%s", self._state,
                min_interval=1.0)
        else:
            callback_now = self.reactor.monotonic()
            self._flush_submit_streaming_chunk(step_gen_time, callback_now)
    def _debug_flush_skip(self, reason, message, flush_time, step_gen_time, *args):
        self._debug_event(f'flush_skip_{reason}', f"skip {message} flush=%.3f step_gen=%.3f",
                          *args, flush_time, step_gen_time, min_interval=5.0)
    def _flush_should_defer_pending_itersolve(self, step_gen_time):
        """Use the queued move end even when HALT has clamped the anchor."""
        itersolve_end = self._queued_move_end()
        return not self._stepcompress_primed and itersolve_end > step_gen_time
    def _queued_move_end(self, default=None):
        if self._current_move is not None:
            return self._current_move['end_time']
        return self._last_move_end_time if default is None else default
    def _flush_move_in_flight(self, step_gen_time):
        """Use step-generator progress when MCU time is already past the move."""
        if self._current_move is None:
            return False
        current_end = self._current_move.get('end_time', 0.0)
        if current_end <= step_gen_time:
            return False
        if self._move_in_flight():
            return True
        if current_end > step_gen_time:
            self._debug_event('flush_cursor_lag',
                'treat in-flight by step_gen_time current_end=%.3f step_gen=%.3f lme=%.3f', current_end,
                step_gen_time, self._last_move_end_time, min_interval=1.0)
            return True
        return False
    def _handle_overflow_prime_via_flush(self, step_gen_time):
        """Refresh the cursor at the next flush-safe anchor."""
        self._needs_overflow_prime = False
        anchor = step_gen_time + self.lead_time
        self._submit_move(ANCHOR_NUDGE_MM, self.feed_speed,
                          forced_t0=anchor, retain_skipped_distance=False)
    def _move_in_flight(self):
        if self._current_move is None:
            return False
        now_pt = self.stepper.get_mcu().estimated_print_time(self.reactor.monotonic())
        return now_pt < self._current_move['end_time']

    def _halt_motion(self, preserve_load=False):
        """Stop new submissions and retain the current move while its steps drain."""
        cancel_gestures = getattr(getattr(self, 'sensors', None), 'cancel_pending_gestures', None)
        if cancel_gestures is not None:
            cancel_gestures()
        refill = getattr(self, 'auto_refill', None)
        if refill is not None:
            refill.request_stop(require_hall3_edge=self._global_disable_in_progress)
        if self._load_endstop_move is not None and not preserve_load:
            self._load_endstop_move.error = 'load endstop move interrupted'
        self._continuous_feed, self._continuous_feed_direction = False, 0
        self._continuous_feed_speed = 0.0
        self._modulator_feeding = self._high_flow_active_latched = False
        self._disarm_high_flow_carry('halt_motion')
        self._clear_post_full_bias_clamp('halt_motion')
        self._post_full_h3_since = None
        self._post_full_recovery_until = self._feed_distance_accumulator = 0.0
        self._auto_between_since = None
        self.pending_stream.finish()
        self._feed_deadline_time = None
        mcu_now = self.stepper.get_mcu().estimated_print_time(self.reactor.monotonic())
        if self._last_move_end_time > mcu_now:
            self._last_move_end_time = mcu_now

    def _start_continuous_motion(self, direction, speed, max_duration_s):
        self._continuous_feed, self._continuous_feed_direction = True, direction
        self._continuous_feed_speed, self._feed_distance_accumulator = speed, 0.0
        self._feed_deadline_time = (
            self.reactor.monotonic() + max_duration_s if max_duration_s is not None else None)
    def _estimate_sequence_duration(self, distance, speed):
        if speed <= 0 or distance <= 0:
            return 0.0
        accel_time = speed / self.accel
        chunks = int(math.ceil(distance / self.max_move_chunk_mm))
        return distance / speed + chunks * 2.0 * accel_time
