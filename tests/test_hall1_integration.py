import pytest

from helpers import FakeGCmd
from klipper_extras import buffer_feeder


def set_sensor_active(feeder, sensor_name, active):
    polarity_flip = feeder._pin_polarity_flip[sensor_name]
    feeder._pin_stable_state[sensor_name] = (not active) if polarity_flip else active


@pytest.mark.parametrize("sensor, label", [
    ("hall_overflow", "HALL1 (Ueberfuellung)"),
    ("hall_full", "HALL2 (voll)"),
    ("hall_empty", "HALL3 (leer)"),
    ("entrance", "Filamentsensor am Buffer-Eingang"),
])
def test_buffer_console_identifies_debounced_sensor_edges(feeder_factory, sensor, label):
    fake_printer, feeder = feeder_factory(values={"buffer_sensor_messages": True},
                                          state=buffer_feeder.STATE_AUTO)
    messages = fake_printer.lookup_object("gcode").info_messages
    active_raw = not feeder._pin_polarity_flip[sensor]
    feeder._pin_raw_state[sensor] = not active_raw
    feeder._pin_stable_state[sensor] = not active_raw

    feeder.sensors.on_pin_raw_change(10.0, sensor, active_raw)
    feeder._check_debounce(10.001)
    assert not any(label in message for message in messages)
    feeder._check_debounce(10.1)
    feeder._check_debounce(10.2)
    feeder.sensors.on_pin_raw_change(11.0, sensor, not active_raw)
    feeder._check_debounce(11.1)

    assert [message for message in messages if label in message] == [
        "BufferFeeder: Buffer [mellow] %s: ausgeloest" % label,
        "BufferFeeder: Buffer [mellow] %s: freigegeben" % label,
    ]


@pytest.mark.parametrize("debug", [False, True])
def test_sensor_messages_default_silent_and_runtime_disable(feeder_factory, caplog, debug):
    printer, feeder = feeder_factory(values={"buffer_debug_events": debug}, grace_done=True)
    assert not feeder.buffer_sensor_messages
    messages = printer.lookup_object("gcode").info_messages
    caplog.set_level("INFO")
    for i, enabled in enumerate((None, 1, 0)):
        if enabled is not None:
            feeder.cmd_BUFFER_SET(FakeGCmd({"SENSOR_MESSAGES": enabled}))
        messages.clear()
        caplog.clear()
        for offset, raw in ((0., True), (0.1, False)):
            t = 10. + i + offset
            feeder.sensors.on_pin_raw_change(t, "hall_empty", raw)
            feeder._check_debounce(t + 0.06)
            assert feeder.hall_empty is not raw
        assert sum("HALL3 (leer)" in msg for msg in messages) == (2 if enabled else 0)
        assert caplog.text.count("HALL3 (leer)") == (2 if enabled or debug else 0)


def test_silent_entrance_edge_still_reports_and_pauses_runout(feeder_factory, monkeypatch):
    printer, feeder = feeder_factory(values={"runout_pause": True}, state=buffer_feeder.STATE_AUTO)
    feeder._print_running = True
    feeder._pin_stable_state["entrance"] = feeder._pin_raw_state["entrance"] = True
    scripts = []
    monkeypatch.setattr(feeder, "_schedule_gcode_script", scripts.append)
    feeder.sensors.on_pin_raw_change(1., "entrance", False)
    feeder._check_debounce(1.1)
    messages = printer.lookup_object("gcode").info_messages
    assert any("Runout during print" in msg for msg in messages)
    assert not any("Filamentsensor am Buffer-Eingang" in msg for msg in messages)
    assert scripts == ["PAUSE"]
    assert feeder._state == buffer_feeder.STATE_RUNOUT


def test_check_debounce_dispatch_enters_overflow_when_hall1_stabilizes(fake_printer, feeder, monkeypatch):
    # The debounce caller promotes a stable HALL1 edge and dispatches into
    # the sensor_callback overflow path when no bypass applies.
    buttons = fake_printer.lookup_object("buttons")
    feeder._startup_grace_done = True
    feeder._state = buffer_feeder.STATE_IDLE
    feeder._pin_raw_state["hall_overflow"] = True
    feeder._pin_stable_state["hall_overflow"] = True
    events = []

    monkeypatch.setattr(feeder, "_enter_overflow", lambda: events.append("enter_overflow"))
    monkeypatch.setattr(feeder, "_exit_overflow", lambda: events.append("exit_overflow"))

    eventtime = buttons.trigger_pin("fake:hall_overflow", 0)
    feeder._check_debounce(eventtime + feeder.hall_debounce_ms / 1000.0)

    assert events == ["enter_overflow"]
    assert feeder.hall_overflow is True


def test_main_tick_enters_overflow_when_hall1_is_active(feeder, monkeypatch):
    # The main tick checks HALL1 before other work and immediately routes
    # through the overflow path when the active state is not bypassed.
    feeder._startup_grace_done = True
    feeder._state = buffer_feeder.STATE_IDLE
    set_sensor_active(feeder, "hall_overflow", True)
    events = []

    monkeypatch.setattr(
        feeder,
        "_check_debounce",
        lambda eventtime: events.append(("check_debounce", eventtime)),
    )
    monkeypatch.setattr(feeder, "_enter_overflow", lambda: events.append("enter_overflow"))

    result = feeder._main_tick(1.25)

    assert result == 1.25 + buffer_feeder.MAIN_TICK_INTERVAL
    assert events == [("check_debounce", 1.25), "enter_overflow"]


def test_submit_move_rejects_forward_motion_when_hall1_is_active(feeder, monkeypatch):
    # The submit_move caller site rejects positive-distance motion under
    # active HALL1 and clears pending streaming state instead of queuing.
    feeder._state = buffer_feeder.STATE_IDLE
    feeder._continuous_feed = True
    feeder._pending_remaining_mm = 123.0
    set_sensor_active(feeder, "hall_overflow", True)
    submitted = []

    monkeypatch.setattr(
        feeder,
        "_submit_single_trapezoid",
        lambda distance, speed: submitted.append((distance, speed)),
    )

    feeder._submit_move(10.0, 5.0)

    assert submitted == []
    assert feeder._continuous_feed is False
    assert feeder._pending_remaining_mm == 0.0


def test_check_auto_ready_returns_hall1_overflow_reason(feeder):
    # The auto-ready helper surfaces the HALL1 lockout reason by calling
    # the real auto_on context check.
    feeder._state = buffer_feeder.STATE_IDLE
    set_sensor_active(feeder, "hall_overflow", True)

    reason = feeder._check_auto_ready()

    assert reason == "HALL1 overflow active"


def test_cmd_buffer_auto_on_raises_when_hall1_is_active(feeder, monkeypatch):
    # The AUTO_ON command aborts before enabling or changing state when
    # the underlying auto_on context sees HALL1 active.
    feeder._state = buffer_feeder.STATE_IDLE
    set_sensor_active(feeder, "hall_overflow", True)
    events = []

    monkeypatch.setattr(feeder, "_enable_stepper", lambda: events.append("enable_stepper"))
    monkeypatch.setattr(
        feeder,
        "_set_state",
        lambda state: events.append(("set_state", state)),
    )

    with pytest.raises(RuntimeError, match="Cannot enable AUTO while HALL1 overflow active"):
        feeder.cmd_BUFFER_AUTO_ON(None)

    assert events == []


def test_cmd_buffer_load_phase3_rejects_entry_when_hall1_is_active(feeder, monkeypatch):
    # Phase 3 without OVERFLOW_OK hits the phase3_entry lockout before any
    # phase setup work runs.
    feeder._state = buffer_feeder.STATE_IDLE
    set_sensor_active(feeder, "hall_overflow", True)
    events = []

    monkeypatch.setattr(
        feeder,
        "_check_phase_entry",
        lambda cmd_name, allowed_states: events.append(("check_phase_entry", cmd_name, allowed_states)),
    )

    with pytest.raises(RuntimeError, match="HALL1 OVERFLOW active"):
        feeder.cmd_BUFFER_LOAD_PHASE3(FakeGCmd())

    assert events == []


def test_cmd_buffer_load_phase3_with_overflow_ok_skips_hall1_entry_lockout(feeder, monkeypatch):
    # With OVERFLOW_OK=1, the command skips the phase3_entry HALL1 check and
    # proceeds into its normal setup path even while HALL1 stays active.
    feeder._state = buffer_feeder.STATE_IDLE
    set_sensor_active(feeder, "hall_overflow", True)
    events = []

    monkeypatch.setattr(
        feeder,
        "_check_phase_entry",
        lambda cmd_name, allowed_states: events.append(("check_phase_entry", cmd_name, allowed_states)),
    )
    monkeypatch.setattr(
        feeder,
        "_wait_for_move_done",
        lambda gcmd=None, direction=+1, allow_overflow=False: events.append(
            ("wait_for_move_done", allow_overflow)
        ),
    )
    monkeypatch.setattr(feeder, "_enable_stepper", lambda: events.append("enable_stepper"))
    monkeypatch.setattr(
        feeder,
        "_set_state",
        lambda state: events.append(("set_state", state)),
    )
    monkeypatch.setattr(
        feeder,
        "_start_continuous_motion",
        lambda direction, speed, timeout: events.append(
            ("start_continuous_motion", direction, speed, timeout)
        ),
    )

    feeder.cmd_BUFFER_LOAD_PHASE3(FakeGCmd({"OVERFLOW_OK": 1}))

    assert events == [
        (
            "check_phase_entry",
            "LOAD_PHASE3",
            {
                buffer_feeder.STATE_IDLE,
                buffer_feeder.STATE_AUTO,
                buffer_feeder.STATE_RUNOUT,
                buffer_feeder.STATE_LOADING_PUSH,
                buffer_feeder.STATE_OVERFLOW,
            },
        ),
        ("wait_for_move_done", True),
        "enable_stepper",
        ("set_state", buffer_feeder.STATE_LOADING_PUSH),
        ("start_continuous_motion", 1, feeder.feed_speed, feeder.max_feed_time),
    ]
    assert feeder._load_phase3_overflow_ok is True
