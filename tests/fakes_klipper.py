class FakeReactor:
    NOW = 0.0
    NEVER = float("inf")
    MONOTONIC_STEP = 0.001

    def __init__(self):
        self.now = 0.0
        self.timers = []
        self.callback_registrations = []
        self.update_timer_calls = []

    def register_timer(self, callback, when=None):
        timer = {"callback": callback, "when": when}
        self.timers.append(timer)
        return timer

    def register_callback(self, callback, when=None):
        registration = {"callback": callback, "when": when}
        self.callback_registrations.append(registration)
        return registration

    def unregister_timer(self, timer):
        if timer in self.timers:
            self.timers.remove(timer)

    def update_timer(self, timer, when):
        timer["when"] = when
        self.update_timer_calls.append((timer, when))

    def monotonic(self):
        current = self.now
        self.now = round(self.now + self.MONOTONIC_STEP, 6)
        return current

    def pause(self, when):
        self.now = max(self.now, when)
        return self.now

    def fire_pending_timers(self, eventtime=None):
        """Fire all timers whose 'when' is <= eventtime (default: self.now).
        Test helper for code paths that defer work via register_timer
        (e.g. _schedule_gcode_script). Re-fires timers if their callback
        returns a 'when' <= eventtime; stops on NEVER."""
        if eventtime is None:
            eventtime = self.now
        for timer in list(self.timers):
            when = timer["when"]
            if when is None or when <= eventtime:
                next_when = timer["callback"](eventtime)
                if next_when == self.NEVER or next_when is None:
                    self.unregister_timer(timer)
                else:
                    timer["when"] = next_when


class FakeGCode:
    def __init__(self):
        self.commands = {}
        self.mux_commands = {}
        self.info_messages = []
        self.script_invocations = []
        self.scripts = self.script_invocations

    def register_command(self, name, handler, desc=None):
        self.commands[name] = {
            "handler": handler,
            "desc": desc,
        }

    def register_mux_command(self, name, mux_key, mux_value, handler, desc=None):
        # Klipper-Mainline-Pattern: gleicher command-Name ueber mehrere
        # Instanzen, dispatcher waehlt via mux_value. Tests, die das
        # Mux-Routing inspizieren wollen, finden in mux_commands die
        # vollstaendige Registrierungs-Liste.
        self.commands[name] = {
            "handler": handler,
            "desc": desc,
        }
        self.mux_commands.setdefault(name, []).append({
            "mux_key": mux_key,
            "mux_value": mux_value,
            "handler": handler,
            "desc": desc,
        })

    def respond_info(self, message):
        self.info_messages.append(message)

    def run_script(self, script):
        self.script_invocations.append(("run_script", script))

    def run_script_from_command(self, script):
        self.script_invocations.append(("run_script_from_command", script))

    def error(self, message):
        return RuntimeError(message)


class FakeButtons:
    def __init__(self):
        self.registrations = []
        self.callbacks_by_pin = {}
        self.trigger_calls = []
        self._next_eventtime = 0.0

    def register_buttons(self, pins, callback):
        self.registrations.append((tuple(pins), callback))
        for pin in pins:
            self.callbacks_by_pin.setdefault(pin, []).append(callback)

    def trigger_pin(self, pin_name, raw_state):
        callbacks = self.callbacks_by_pin.get(pin_name)
        if not callbacks:
            raise KeyError(pin_name)
        eventtime = self._next_eventtime
        self._next_eventtime = round(self._next_eventtime + 0.001, 6)
        self.trigger_calls.append((pin_name, raw_state, eventtime))
        for callback in callbacks:
            callback(eventtime, raw_state)
        return eventtime


class FakeMotionQueuing:
    def __init__(self):
        self.last_step_gen_time = 0.0
        self.trapqs = []
        self.append_calls = []
        self.scan_window_checks = 0
        self.note_mcu_movequeue_activity_calls = []
        self.activity = self.note_mcu_movequeue_activity_calls
        # Klipper-Mainline klippy/extras/motion_queuing.py:106
        # register_flush_callback(callback, can_add_trapq=False).
        # Callbacks fire synchronously during the MCU flush cycle
        # with signature (flush_time, step_gen_time).
        self.flush_callbacks = []

    def allocate_trapq(self):
        trapq = object()
        self.trapqs.append(trapq)
        return trapq

    def lookup_trapq_append(self):
        def _append(*args):
            self.append_calls.append(args)
        return _append

    def check_step_generation_scan_windows(self):
        self.scan_window_checks += 1

    def note_mcu_movequeue_activity(self, end_time, is_step_gen=True):
        self.note_mcu_movequeue_activity_calls.append(end_time)

    def register_flush_callback(self, callback, can_add_trapq=False):
        self.flush_callbacks.append((callback, can_add_trapq))

    def trigger_flush(self, flush_time, step_gen_time):
        """Test-helper: fire registered flush callbacks. Used to
        characterize flush-driven bang-bang behaviour without a real
        Klipper reactor."""
        for callback, _can_add_trapq in self.flush_callbacks:
            callback(flush_time, step_gen_time)
        # Klipper publishes the completed cursor AFTER callbacks and C
        # generation. Tests can hold it back to model a delayed flush.
        self.last_step_gen_time = max(self.last_step_gen_time, step_gen_time)


class FakeMCU:
    def estimated_print_time(self, eventtime):
        return eventtime

    def print_time_to_clock(self, print_time):
        return int(print_time * 1000000)


class FakeHeater:
    def __init__(self, temperature=0.0, target=0.0):
        self.temperature = temperature
        self.target = target

    def get_temp(self, eventtime):
        return self.temperature, self.target


class FakeExtruder:
    def __init__(self):
        self.trapq = object()
        self.heater = FakeHeater()
        # Klipper-Mainline klippy/kinematics/extruder.py:75 reads
        # extruder.last_position when syncing. Default 0.0 mirrors a
        # freshly-instantiated extruder.
        self.last_position = 0.0

    def get_trapq(self):
        return self.trapq

    def get_name(self):
        return 'extruder'

    def get_heater(self):
        return self.heater

    def find_past_position(self, print_time):
        # Mainline kinematics/extruder.py::PrinterExtruder.find_past_position
        # rekonstruiert die echte MCU-Position. Tests manipulieren
        # last_position direkt — Tracker erwartet hier denselben Wert.
        del print_time
        return self.last_position


class FakeToolhead:
    """Stub for klippy/toolhead.py.

    P7-58 note: get_last_move_time() in real Klipper synchronously
    calls flush_step_generation() before returning print_time. Tests
    that count flush_calls can therefore detect "did this code path
    inadvertently drain the toolhead lookahead?" — that's the bug
    we fixed in _schedule_time_for_enable_toggle.
    """
    def __init__(self):
        self.last_move_time = 0.0
        self.flush_calls = 0
        self.get_last_move_time_calls = 0
        self.extruder = None

    def get_extruder(self):
        return self.extruder

    def get_last_move_time(self):
        # Real Klipper toolhead.get_last_move_time() always flushes
        # step generation before returning. Mirror that so accidental
        # callers show up as a flush.
        self.get_last_move_time_calls += 1
        self.flush_step_generation()
        return self.last_move_time

    def flush_step_generation(self):
        self.flush_calls += 1


class FakePrintStats:
    """Stub for klippy/extras/print_stats.

    NOTE for tests that set _bang_bang_suspended=True manually:
    P7-56f added a lazy stale-suspend clear in
    HallSensorMonitor.on_entrance_insert and FaultManager.check_auto_-
    ready that polls print_stats.state. The default 'standby' state
    is treated as "no print active → stale suspend → clear it".

    If your test sets _bang_bang_suspended=True and then calls a
    cmd_/handler that traverses one of those hooks (FORCE_BUFFER_FILL
    is fine — it doesn't lazy-clear), set state='paused' explicitly
    to keep the suspend intact:

        printer.objects['print_stats'] = FakePrintStats(state='paused')
    """
    def __init__(self, state="standby", filament_used=0.0):
        self.state = state
        self.filament_used = filament_used

    def get_status(self, eventtime):
        return {
            "state": self.state,
            "filament_used": self.filament_used,
        }


class FakeStepperEnableHandle:
    def __init__(self):
        self.enables = []
        self.disables = []

    def motor_enable(self, print_time):
        self.enables.append(print_time)

    def motor_disable(self, print_time):
        self.disables.append(print_time)


class FakeStepperEnable:
    def __init__(self):
        self.handles = {}

    def lookup_enable(self, name):
        return self.handles.setdefault(name, FakeStepperEnableHandle())


class FakePrinterStepper:
    def __init__(self, config, units_in_radians=False):
        self.config = config
        self.units_in_radians = units_in_radians
        self.name = config.get_name()
        self.trapq = None
        self.trapq_sets = []
        self.position = (0.0, 0.0, 0.0)
        self.itersolve = None
        self.mcu = FakeMCU()

    def setup_itersolve(self, alloc_name, *params):
        # Klipper-Vertrag seit f7e0207c (25.11.2026):
        # cartesian_stepper_alloc(double a_x, double a_y, double a_z).
        # Vorher nahm diese Methode genau ein Achsen-Zeichen entgegen und war
        # damit grosszuegiger als Klipper — der Signaturbruch blieb in der
        # gesamten gruenen Suite unsichtbar und schlug erst auf der Hardware
        # auf (klippy.log 2026-12-16 07:18:19). Der Fake bildet jetzt die
        # cffi-Pruefung nach. Scope bewusst eng: nur dieser Allokator, andere
        # haben andere Signaturen.
        # siehe tests/test_itersolve_signature.py
        if alloc_name == 'cartesian_stepper_alloc':
            ok = len(params) == 3 and all(
                isinstance(p, (int, float)) and not isinstance(p, bool)
                for p in params)
            if not ok:
                raise TypeError(
                    "'struct stepper_kinematics *(*)(double, double, double)'"
                    " expects 3 arguments, got %d" % len(params))
        self.itersolve = (alloc_name,) + params

    def set_trapq(self, trapq):
        self.trapq = trapq
        self.trapq_sets.append(trapq)

    @property
    def last_trapq_set(self):
        if not self.trapq_sets:
            return None
        return self.trapq_sets[-1]

    def set_position(self, position):
        self.position = position

    def get_name(self):
        return self.name

    def get_mcu(self):
        return self.mcu


class FakePrinter:
    def __init__(self):
        self.reactor = FakeReactor()
        self.objects = {
            "gcode": FakeGCode(),
            "buttons": FakeButtons(),
            "motion_queuing": FakeMotionQueuing(),
            "toolhead": FakeToolhead(),
            "extruder": FakeExtruder(),
            "print_stats": FakePrintStats(),
            "stepper_enable": FakeStepperEnable(),
        }
        self.event_handlers = {}
        self.objects['toolhead'].extruder = self.objects['extruder']

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=None):
        if name in self.objects:
            return self.objects[name]
        if default is not None:
            return default
        raise KeyError(name)

    def lookup_objects(self, module=None):
        """Klipper-API: returns list of (name, object) tuples. With
        module=None returns all; with module='buffer_feeder' returns
        only entries whose name starts with that prefix."""
        items = list(self.objects.items())
        if module is None:
            return items
        return [(name, obj) for name, obj in items
                if name == module or name.startswith(module + ' ')]

    def load_object(self, config, name):
        return self.lookup_object(name)

    def register_event_handler(self, event, handler):
        self.event_handlers.setdefault(event, []).append(handler)

    def fire_event(self, event, *args, **kwargs):
        """Test-helper: synchronously dispatch all handlers for an event.

        Real Klipper fires klippy:connect / klippy:ready / klippy:disconnect
        from klippy.py during boot. Tests that exercise code paths reading
        state set up by these handlers (e.g. _stepper_enable wired in
        _handle_connect) must invoke this helper.
        """
        for handler in list(self.event_handlers.get(event, [])):
            handler(*args, **kwargs)


class FakeConfig:
    DEFAULT_VALUES = {
        "hall_empty_pin": "fake:hall_empty",
        "hall_full_pin": "fake:hall_full",
        "hall_overflow_pin": "fake:hall_overflow",
        "entrance_pin": "fake:entrance",
        "feed_button_pin": "fake:feed_button",
        "retract_button_pin": "fake:retract_button",
    }

    def __init__(self, printer=None, values=None, name="buffer_feeder mellow"):
        self.printer = printer or FakePrinter()
        self.values = dict(self.DEFAULT_VALUES)
        if values:
            self.values.update(values)
        self.name = name

    def get_printer(self):
        return self.printer

    def get_name(self):
        return self.name

    def error(self, message):
        return RuntimeError(message)

    def get(self, key, default=None):
        return self.values.get(key, default)

    def getfloat(self, key, default=None, **kwargs):
        return float(self.values.get(key, default))

    def getint(self, key, default=None, **kwargs):
        return int(self.values.get(key, default))

    def getboolean(self, key, default=None, **kwargs):
        # Klipper-konform: "0"/"false"/"no" → False, "1"/"true"/"yes" → True.
        # Naive bool("0") wuerde True liefern (truthy) — review-finding fix.
        v = self.values.get(key, default)
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return bool(v)
        if isinstance(v, str):
            s = v.strip().lower()
            if s in ('0', 'false', 'no', 'off', ''):
                return False
            if s in ('1', 'true', 'yes', 'on'):
                return True
            raise ValueError("FakeConfig.getboolean: invalid '%s'" % v)
        return bool(v)
