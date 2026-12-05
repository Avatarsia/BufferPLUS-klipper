"""AUTO refill protected by a local stop on the buffer MCU."""
from ._buffer_common import MAIN_TICK_INTERVAL, STATE_AUTO
from .buffer_modulator import hall3_refill_speed


class AutoRefill:
    @classmethod
    def from_config(cls, owner, config):
        if not config.getboolean('auto_refill_mcu_stop', False):
            return None
        if not owner.use_flush_callback_bang_bang:
            raise config.error('auto_refill_mcu_stop requires flush-callback AUTO')
        surplus = config.getfloat('auto_refill_jam_surplus_mm', above=0.)
        pins = owner.printer.lookup_object('pins')
        # The Hall monitor already owns this input. Use the same pin and
        # pull-up for the additional local MCU sampler. HallSensorMonitor
        # inverts the button value to get the active sensor state.
        pin = pins.parse_pin(config.get('hall_full_pin'), can_invert=True,
                             can_pullup=True)
        pin['invert'] = not pin['invert']
        endstop = pin['chip'].setup_pin('endstop', pin)
        if endstop.get_mcu() is not owner.stepper.get_mcu():
            raise config.error('HALL2 and the Buffer stepper must share an MCU')
        endstop.add_stepper(owner.stepper)
        import chelper
        _, lib = chelper.get_ffi()
        trim = lambda t: lib.trapq_set_position(owner.trapq, t, 0., 0., 0.)
        return cls(owner, endstop, trim, surplus)

    def __init__(self, owner, endstop, trim, jam_surplus):
        self.owner = owner
        self.endstop = endstop
        self.trim = trim
        self.jam_surplus = jam_surplus
        self.completion = None
        self.armed_at = None
        self.cycle_start = None
        self.baseline = None
        self.stopping = False
        self.finalizing = False
        self.fault = False
        self.appending = False
        self.reserve_reported = False
        self.wait_hall3_release = False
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
                and not owner._bang_bang_suspended and not owner._jam_active
                and not owner._auto_off_by_user and owner.entrance_detected
                and owner._stepper_synced_to is None
                and not owner.hall_overflow and not self._raw_active('hall_overflow')
                and not owner.hall_full and not self._raw_active('hall_full')
                and not owner._stepper_disable_in_progress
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
                if self.stopping or self.completion.test() or not self._can_feed():
                    self._finish(now)
                    return
                allowed, phase = owner._auto_submit_permission(eventtime)
                if not allowed:
                    self._finish(now)
                    if phase == 'inactive':
                        owner._maybe_park_full_on_print_end(
                            eventtime, owner._get_print_stats_state(eventtime))
                return
            if self.wait_hall3_release:
                self.wait_hall3_release = owner.hall_empty
                return
            if (not owner.hall_empty or not self._can_feed()
                    or owner._pending_remaining_mm > 0
                    or (owner._current_move is not None
                        and owner._current_move['end_time'] > now)
                    or not owner._auto_submit_permission(eventtime)[0]):
                return
            ready, velocity = owner._get_tracker_velocity()
            if not ready or velocity <= 0.:
                return
            self.baseline = self._position(now)
            self.cycle_start = eventtime
            self.reserve_reported = False
            self.armed_at = max(now + owner.lead_time,
                                owner.motion_queuing.last_step_gen_time + 0.001)
            # Four samples at 15 us, with a 2 ms polling interval.
            self.completion = self.endstop.home_start(
                self.armed_at, 0.000015, 4, 0.002)
        except Exception as exc:
            self.fault = True
            owner._trigger_jam('HALL2_STOP', str(exc))

    def _finish(self, now):
        owner = self.owner
        self.finalizing = True
        self.stopping = True
        try:
            # Discard the stale trajectory before home_wait resets the
            # step clock and synchronizes the actual MCU position.
            self.trim(now)
            trigger_time = self.endstop.home_wait(max(now, self.armed_at + 0.001))
            if owner.hall_full and trigger_time <= 0.:
                raise RuntimeError('HALL2 aktiv, aber kein Stopp von der Buffer-MCU bestaetigt')
            owner.stepper.set_position((0., 0., 0.))
            owner._commanded_pos = 0.
            owner._current_move = None
            owner._last_move_end_time = owner.stepper.get_mcu().estimated_print_time(
                owner.reactor.monotonic())
            owner._stepcompress_primed = False
            owner._halt_motion()
            if owner.hall_empty and trigger_time > 0.:
                hall3_time = owner.stepper.get_mcu().estimated_print_time(
                    owner._pin_change_time['hall_empty'])
                if hall3_time <= trigger_time:
                    self.wait_hall3_release = True
            self.completion = None
            self.stopping = False
        finally:
            self.finalizing = False

    def target_speed(self):
        owner = self.owner
        if (self.completion is None or self.stopping or self.fault
                or self.completion.test() or not self._can_feed()):
            return 0.
        ready, velocity = owner._get_tracker_velocity()
        if not ready or velocity <= 0.:
            return 0.
        return hall3_refill_speed(
            velocity, owner.min_feed_floor, owner.hall3_demand_gain, owner.feed_speed)

    def check_jam(self, eventtime):
        owner = self.owner
        if (self.completion is None or self.stopping or self.fault
                or self.completion.test() or not self._can_feed()
                or eventtime - self.cycle_start < owner.jam_supply_dwell_time):
            return
        now = owner.stepper.get_mcu().estimated_print_time(eventtime)
        fed, extruded = self._position(now)
        initial_fed, initial_extruded = self.baseline
        surplus = (fed - initial_fed) - (extruded - initial_extruded)
        if surplus >= self.jam_surplus:
            owner._trigger_jam(
                'SUPPLY', 'Buffer [%s] HALL2 trotz %.1f mm Foerderueberschuss frei'
                % (owner.name, surplus))
        elif not self.reserve_reported and fed > initial_fed:
            self.reserve_reported = True
            owner._respond('Buffer [%s] HALL2 frei: zu wenig Foerderreserve (%.1f mm)'
                           % (owner.name, surplus))
