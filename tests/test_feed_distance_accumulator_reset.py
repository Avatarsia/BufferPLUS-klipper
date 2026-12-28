"""Feed-distance session invariants for AUTO streaming.

A debounced HALL2 edge resets the accumulator. The pending-stream tick
cancels forward chunks. With positive extrusion, the neutral zone and
HALL3 keep the same session. Halt and JAM reset the accumulator.

SUPPLY_JAM protects flush-driven AUTO. Legacy AUTO, manual feed and
LOAD phase 3 retain the SAFETY_DISTANCE backstop.
"""

import pytest

from helpers import build_feeder
from klipper_extras import buffer_feeder


def set_sensor_active(feeder, sensor_name, active):
    polarity_flip = feeder._pin_polarity_flip[sensor_name]
    raw = (not active) if polarity_flip else active
    feeder._pin_stable_state[sensor_name] = raw
    feeder._pin_raw_state[sensor_name] = raw


def make_feeder(values=None):
    base = {"use_flush_callback_bang_bang": True,
            # Empty jam_action so _trigger_jam doesn't dispatch a
            # PAUSE script during the test (would queue a reactor
            # timer; no-op for our purposes but cleaner without).
            "jam_action": ""}
    if values:
        base.update(values)
    printer, feeder = build_feeder(
        base,
        state=buffer_feeder.STATE_AUTO,
        print_state="printing")
    set_sensor_active(feeder, 'hall_overflow', False)
    set_sensor_active(feeder, 'hall_full', False)
    set_sensor_active(feeder, 'hall_empty', False)
    fake_ext = printer.objects['extruder']
    t = 0.0
    for _ in range(13):
        fake_ext.last_position = t * 15.0
        feeder.velocity_tracker.tick(t)
        t += 0.025
    return printer, feeder


# ---------------------------------------------------------------------------
# Test 1: hall_full edge resets accumulator
# ---------------------------------------------------------------------------

def trigger_hall_full_edge(printer, feeder):
    buttons = printer.lookup_object('buttons')
    active_raw = not feeder._pin_polarity_flip['hall_full']
    before = feeder._feed_distance_accumulator
    eventtime = buttons.trigger_pin('fake:hall_full', active_raw)
    debounce = feeder.hall_debounce_ms / 1000.0
    feeder.sensors.check_debounce(eventtime + debounce / 2)
    assert feeder.hall_full is False
    assert feeder._feed_distance_accumulator == before
    feeder.sensors.check_debounce(eventtime + debounce)
    assert feeder.hall_full is True


def test_hall_full_resets_accumulator():
    """Only a stable HALL2 edge resets the session distance."""
    printer, feeder = make_feeder()
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder._feed_distance_accumulator = 1500.0

    trigger_hall_full_edge(printer, feeder)

    assert feeder._feed_distance_accumulator == 0.0
    # The flush or pending tick owns the stop.
    assert feeder._continuous_feed is True


# ---------------------------------------------------------------------------
# Test 2: _halt_motion resets accumulator
# ---------------------------------------------------------------------------

def test_halt_motion_resets_accumulator():
    """_halt_motion is the central stop path for JAM/RUNOUT/PAUSE/
    CLEAR_JAM. After it runs, the accumulator must be 0 so the next
    feed session starts from a clean state — defense in depth on top
    of the session-start reset in _on_mcu_flush."""
    printer, feeder = make_feeder()

    # Simulate an active feed session in progress.
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder._feed_distance_accumulator = 2500.0
    feeder._pending_remaining_mm = 42.0
    feeder._feed_deadline_time = 999.0
    feeder._auto_between_since = 7.25

    feeder._halt_motion()

    assert feeder._continuous_feed is False
    assert feeder._continuous_feed_direction == 0
    assert feeder._continuous_feed_speed == 0.0
    assert feeder._feed_distance_accumulator == 0.0, \
        "accumulator must be reset by _halt_motion (P7-63)"
    assert feeder._pending_remaining_mm == 0.0
    assert feeder._feed_deadline_time is None
    assert feeder._auto_between_since is None, \
        "_auto_between_since must be cleared by _halt_motion (P7-63)"


# ---------------------------------------------------------------------------
# Test 3: _trigger_jam routes through _halt_motion -> accumulator reset
# ---------------------------------------------------------------------------

def test_trigger_jam_resets_accumulator_via_halt_motion():
    """_trigger_jam calls _halt_motion internally. After P7-63 the
    halt path resets the accumulator, so a JAM event leaves no stale
    accumulation behind for the next session."""
    printer, feeder = make_feeder()

    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder._feed_distance_accumulator = 3500.0

    feeder._trigger_jam("TEST", "test message")

    assert feeder._jam_active is True
    assert feeder._feed_distance_accumulator == 0.0, \
        "_trigger_jam must reset accumulator via _halt_motion (P7-63)"
    assert feeder._continuous_feed is False


# ---------------------------------------------------------------------------
# SAFETY_DISTANCE backstop matrix — P7-63 stelle 6 gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "state,bang_bang,expect_jam",
    [
        # legacy AUTO (bang-bang off) — SAFETY_DISTANCE still fires.
        (buffer_feeder.STATE_AUTO, False, True),
        # MANUAL_FEED — bypass is gated on STATE_AUTO, backstop active.
        (buffer_feeder.STATE_MANUAL_FEED, True, True),
        # LOAD_PHASE_3 — same: backstop remains active in non-AUTO.
        (buffer_feeder.STATE_LOADING_PUSH, True, True),
        # AUTO + bang-bang — the Issue #26 bypass: SAFETY_DISTANCE is
        # suppressed; SUPPLY_JAM (via _jam_tick) is the correct detector.
        (buffer_feeder.STATE_AUTO, True, False),
    ],
    ids=[
        "auto-legacy-bangbang-off",
        "manual_feed-bangbang-on",
        "load_phase3-bangbang-on",
        "auto-bangbang-on-bypassed",
    ],
)
def test_safety_distance_backstop_matrix(state, bang_bang, expect_jam):
    """Subsumes: test_bouncing_safety_distance_legacy_auto,
    test_bouncing_safety_distance_manual,
    test_safety_distance_still_active_in_load_phase,
    test_safety_distance_still_active_in_legacy_auto
    (parametrized 2026-05-12, Audit-2 Cluster E).

    P7-63 stelle 6: SAFETY_DISTANCE is bypassed only when STATE_AUTO and
    use_flush_callback_bang_bang are both set. All other combinations
    keep the runaway-feed backstop active.
    """
    printer, feeder = make_feeder({"use_flush_callback_bang_bang": bang_bang})
    feeder._state = state
    feeder.max_feed_distance = 100.0

    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder._feed_distance_accumulator = 150.0

    feeder._tick_safety_timeouts(eventtime=42.0)

    assert feeder._jam_active is expect_jam, (
        "expected jam=%s for state=%s bang_bang=%s but saw %s"
        % (expect_jam, state, bang_bang, feeder._jam_active)
    )


# ---------------------------------------------------------------------------
# Test 5a: neutral-zone demand keeps the active feed session
# ---------------------------------------------------------------------------

def test_issue26_between_zone_keeps_active_demand_without_reset():
    printer, feeder = make_feeder()
    motion_q = printer.lookup_object('motion_queuing')
    set_sensor_active(feeder, 'hall_empty', True)
    motion_q.trigger_flush(flush_time=0.0, step_gen_time=0.05)
    assert feeder._continuous_feed is True
    assert feeder._continuous_feed_direction == 1
    distance = feeder._feed_distance_accumulator
    assert distance > 0.0

    # Stay in the neutral zone beyond the former 0.5 s grace period.
    set_sensor_active(feeder, 'hall_empty', False)
    for t in (1.0, 2.0):
        feeder.reactor.now = t
        appends_before = len(motion_q.append_calls)
        motion_q.trigger_flush(flush_time=t, step_gen_time=t + 0.05)
        assert any(c[0] is feeder.trapq for c in motion_q.append_calls[appends_before:])
        assert feeder._continuous_feed is True
        assert feeder._feed_distance_accumulator == pytest.approx(
            distance + feeder._current_move['distance'])
        distance = feeder._feed_distance_accumulator
        assert feeder._auto_between_since is None
        assert feeder._jam_active is False


# ---------------------------------------------------------------------------
# Test 5b: Bouncing within grace does NOT reset; SAFETY_DISTANCE backstop
# still fires
# ---------------------------------------------------------------------------

def test_issue26_bouncing_does_not_reset_under_grace():
    """Bouncing scenario: arm oscillates between hall_empty and the
    Zwischen-Zone in short flicker (each phase < STABLE_DROP_GRACE).
    The grace-timer resets every time hall_empty returns, so the
    accumulator keeps growing. This is the regression guard against
    accidentally resetting on every short bounce.

    Note: with P7-63 stelle 6, SAFETY_DISTANCE is bypassed in
    STATE_AUTO + use_flush_callback_bang_bang, so we no longer assert
    a JAM at the end of this scenario. The SAFETY_DISTANCE backstop
    in non-AUTO-bang-bang configurations is covered by tests 4a, 4b,
    and 9.
    """
    printer, feeder = make_feeder()
    motion_q = printer.lookup_object('motion_queuing')
    feeder.max_feed_distance = 100.0

    # Open a feed session.
    set_sensor_active(feeder, 'hall_empty', True)
    set_sensor_active(feeder, 'hall_full', False)
    feeder._current_move = None
    motion_q.trigger_flush(flush_time=0.0, step_gen_time=0.05)
    assert feeder._continuous_feed is True
    feeder._feed_distance_accumulator = 30.0

    # Bouncing burst: arm leaves and returns repeatedly, each phase
    # well below STABLE_DROP_GRACE.
    t = 1.0
    for _ in range(5):
        # Leave hall_empty (Zwischen-Zone) — timer arms.
        set_sensor_active(feeder, 'hall_empty', False)
        motion_q.trigger_flush(flush_time=t, step_gen_time=t + 0.05)
        # Each leave-phase: the bouncing flicker keeps growing the
        # accumulator (real chunks were submitted in the hall_empty
        # phases).
        feeder._feed_distance_accumulator += 20.0
        # Quickly return to hall_empty within grace (<0.5s).
        t += 0.1
        set_sensor_active(feeder, 'hall_empty', True)
        feeder._current_move = None
        motion_q.trigger_flush(flush_time=t, step_gen_time=t + 0.05)
        # Returning to hall_empty MUST reset the timer so the next
        # leave-phase starts a fresh grace window.
        assert feeder._auto_between_since is None, \
            "_auto_between_since must reset on hall_empty return"
        assert feeder._continuous_feed is True, \
            "_continuous_feed must remain True across bouncing"
        t += 0.1

    # Accumulator should still be growing — never reset by grace because
    # hall_empty kept returning before 0.5s elapsed.
    assert feeder._feed_distance_accumulator >= 100.0, \
        "accumulator must keep growing across bouncing flicker"
    assert feeder._continuous_feed is True
    # SAFETY_DISTANCE in STATE_AUTO + use_flush_callback_bang_bang is
    # bypassed by P7-63 stelle 6 (Issue #26). Backstop coverage for
    # other state/config combinations lives in tests 4a, 4b, 9.


# ---------------------------------------------------------------------------
# Test 6: HALL3 demand preserves the accumulated session distance
# ---------------------------------------------------------------------------

def test_hall_empty_demand_does_not_reset_accumulator():
    printer, feeder = make_feeder()
    motion_q = printer.lookup_object('motion_queuing')
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder._feed_distance_accumulator = 75.0

    set_sensor_active(feeder, 'hall_empty', True)
    feeder.reactor.now = 2.2
    motion_q.trigger_flush(flush_time=2.2, step_gen_time=2.25)

    assert feeder._feed_distance_accumulator == pytest.approx(
        75.0 + feeder._current_move['distance'])
    assert feeder._continuous_feed is True
    assert feeder._auto_between_since is None


# ---------------------------------------------------------------------------
# Test 7: physical HALL2 edge plus demand tick resets and aborts
# ---------------------------------------------------------------------------

def test_hall_full_edge_resets_accumulator_and_aborts_pending_stream():
    printer, feeder = make_feeder()
    motion_q = printer.lookup_object('motion_queuing')
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder._feed_distance_accumulator = 88.0
    feeder.pending_stream.start(18.0, 1.0, feeder.feed_speed, 9.0)

    trigger_hall_full_edge(printer, feeder)
    assert feeder._feed_distance_accumulator == 0.0
    assert feeder._pending_remaining_mm == 18.0

    appends_before = len(motion_q.append_calls)
    feeder._tick_pending_chunk(eventtime=3.1)
    assert feeder._continuous_feed is False
    assert feeder._pending_remaining_mm == 0.0
    assert not any(c[0] is feeder.trapq for c in motion_q.append_calls[appends_before:])


# ---------------------------------------------------------------------------
# Test 8: Issue #26 reproducer — stable hall_empty in AUTO+bang-bang must
# NOT trip a false JAM_SAFETY_DISTANCE
# ---------------------------------------------------------------------------

def test_issue26_stable_hall_empty_no_false_jam():
    """The actual Issue #26 path that Codex Round 2 identified as
    NOT covered by stelle 1-3 alone:

    With use_flush_callback_bang_bang=True, when hall_empty stays
    stably True (buffer arm dauerhaft unten because the extruder pulls
    almost as fast as the feeder pushes, but hall_full never triggers
    because it never quite reaches the upper threshold), every
    _on_mcu_flush falls into the hall_empty branch. The Zwischen-Zone
    is never entered; the grace timer never arms; the accumulator
    grows unbounded chunk by chunk.

    Pre-stelle-6 this would trip JAM_SAFETY_DISTANCE around
    max_feed_distance and falsely abort a perfectly healthy print.

    With P7-63 stelle 6, SAFETY_DISTANCE is bypassed in
    STATE_AUTO + use_flush_callback_bang_bang. SUPPLY_JAM (via
    _jam_tick + jam_supply_dwell_time) is the correct detector for
    real mechanical jams in steady high-flow operation.
    """
    printer, feeder = make_feeder()  # AUTO + use_flush_callback_bang_bang=True
    feeder.max_feed_distance = 100.0

    # Steady-flow setup: hall_empty pinned True, hall_full never asserts.
    set_sensor_active(feeder, 'hall_empty', True)
    set_sensor_active(feeder, 'hall_full', False)

    # Active feed session, accumulator already past max_feed_distance —
    # this is exactly the state the legacy code would JAM on.
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder._feed_distance_accumulator = 200.0

    feeder._tick_safety_timeouts(eventtime=42.0)

    assert feeder._jam_active is False, \
        "no false JAM_SAFETY_DISTANCE in AUTO+bang-bang steady-flow " \
        "(Issue #26 — SUPPLY_JAM is the correct detector here)"
    assert feeder._state == buffer_feeder.STATE_AUTO, \
        "state must remain STATE_AUTO; SAFETY_DISTANCE must not " \
        "halt motion in this mode"


# ---------------------------------------------------------------------------
# Test 11: _jam_tick HALL3-Drop-Grace tolerates brief bouncing
# ---------------------------------------------------------------------------

def test_jam_tick_drop_grace_tolerates_brief_bouncing():
    """P7-63 stelle 7: SUPPLY_JAM is the sole backstop for AUTO+bang-bang
    after stelle 6 bypassed SAFETY_DISTANCE there. At high mechanical
    flow the buffer arm bounces around the hall_empty threshold
    (sub-second false-edges, 30-500ms typical). Without the
    HALL3-Drop-Grace, every false-edge would reset _hall3_start_time
    immediately, and SUPPLY_JAM would never accumulate enough dwell
    to fire on a real spool jam.

    With stelle 7, brief bouncing < STABLE_DROP_GRACE (0.5s) leaves
    _hall3_start_time intact — only _hall3_drop_since is armed."""
    _, feeder = make_feeder()
    feeder._print_running = True  # _jam_tick gates on this
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    set_sensor_active(feeder, 'hall_empty', True)

    # Arm _hall3_start_time on first tick.
    feeder._jam_tick(eventtime=100.0)
    armed_at = feeder._hall3_start_time
    assert armed_at == 100.0
    assert feeder._hall3_drop_since is None

    # Second tick — still hall_empty, still under jam_supply_dwell_time
    # (default 120s), no JAM yet.
    feeder._jam_tick(eventtime=100.5)
    assert feeder._hall3_start_time == 100.0
    assert feeder._jam_active is False

    # Brief bounce: hall_empty=False for one tick (<0.5s grace).
    set_sensor_active(feeder, 'hall_empty', False)
    feeder._jam_tick(eventtime=100.7)
    assert feeder._hall3_start_time == 100.0, \
        "_hall3_start_time must NOT be reset by a brief drop (P7-63 stelle 7)"
    assert feeder._hall3_drop_since == 100.7, \
        "_hall3_drop_since must arm on first false-edge tick"
    assert feeder._jam_active is False

    # Bounce ends, hall_empty back True within grace.
    set_sensor_active(feeder, 'hall_empty', True)
    feeder._jam_tick(eventtime=101.0)
    assert feeder._hall3_start_time == 100.0, \
        "_hall3_start_time must remain the original arm time"
    assert feeder._hall3_drop_since is None, \
        "_hall3_drop_since must clear on hall_empty return"
    assert feeder._jam_active is False


# ---------------------------------------------------------------------------
# Test 12: _jam_tick HALL3-Drop-Grace resets on long drop
# ---------------------------------------------------------------------------

def test_jam_tick_drop_grace_resets_on_long_drop():
    """Once the drop is sustained beyond STABLE_DROP_GRACE (0.5s),
    the dwell tracker hard-resets — that's correct behaviour, the
    arm has genuinely left HALL3 territory and a fresh dwell window
    starts when it returns."""
    _, feeder = make_feeder()
    feeder._print_running = True
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    set_sensor_active(feeder, 'hall_empty', True)

    # Arm.
    feeder._jam_tick(eventtime=200.0)
    assert feeder._hall3_start_time == 200.0

    # Drop edge — drop-since arms.
    set_sensor_active(feeder, 'hall_empty', False)
    feeder._jam_tick(eventtime=200.2)
    assert feeder._hall3_start_time == 200.0
    assert feeder._hall3_drop_since == 200.2

    # Still dropped, < STABLE_DROP_GRACE — no reset yet.
    feeder._jam_tick(eventtime=200.5)
    assert feeder._hall3_start_time == 200.0
    assert feeder._hall3_drop_since == 200.2

    # Now beyond grace (>= 0.5s since drop_since=200.2) — hard reset.
    feeder._jam_tick(eventtime=200.8)
    assert feeder._hall3_start_time is None, \
        "_hall3_start_time must reset after sustained drop > grace"
    assert feeder._hall3_drop_since is None, \
        "_hall3_drop_since must clear together with start_time"
    assert feeder._jam_active is False


# ---------------------------------------------------------------------------
# Test 13: SUPPLY_JAM fires in AUTO+bang-bang after dwell
# ---------------------------------------------------------------------------

def test_supply_jam_fires_in_auto_bang_bang_after_dwell():
    """Backstop validation: after stelle 6 bypassed SAFETY_DISTANCE
    in STATE_AUTO+use_flush_callback_bang_bang, SUPPLY_JAM is the
    primary mechanical-jam detector. With a stable hall_empty signal
    and feeder running forward, SUPPLY_JAM must fire once dwell
    exceeds jam_supply_dwell_time (here shortened to 0.5s for
    test speed)."""
    _, feeder = make_feeder()
    feeder._print_running = True
    feeder._continuous_feed = True
    feeder._continuous_feed_direction = 1
    feeder._continuous_feed_speed = feeder.feed_speed
    feeder.jam_supply_dwell_time = 0.5  # shorten for fast test
    set_sensor_active(feeder, 'hall_empty', True)

    # Arm.
    feeder._jam_tick(eventtime=300.0)
    assert feeder._hall3_start_time == 300.0
    assert feeder._jam_active is False

    # Below dwell threshold — no JAM yet.
    feeder._jam_tick(eventtime=300.3)
    assert feeder._jam_active is False

    # Dwell exceeded (>= 0.5s) — SUPPLY_JAM must fire.
    feeder._jam_tick(eventtime=300.6)
    assert feeder._jam_active is True, \
        "SUPPLY_JAM must fire as primary backstop in AUTO+bang-bang " \
        "(P7-63 stelle 6 bypassed SAFETY_DISTANCE there)"
    assert feeder._state == buffer_feeder.STATE_JAM, \
        "_trigger_jam must transition state to STATE_JAM"
