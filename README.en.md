# Mellow LLL Plus Filament Buffer for Klipper

> **Language / Sprache:** [Deutsch (README.md)](README.md) | English

This extension integrates the Mellow LLL Plus Filament Buffer as a Klipper
plugin.

**Quick overview for beginners -- what it IS, and what it is NOT:**

- **What this plugin IS:** An **active motorized filament feeder** (buffer
  feeder). While printing, it watches how much filament your extruder uses and
  gently pushes filament forward from the buffer so your toolhead extruder does
  not have to pull hard against the spool or long Bowden tubes. Because it runs
  on its own motion track (its own motion queue / trapq), your printhead
  **does not** have to pause while the buffer feeds.
- **What this plugin is NOT:** It is **not an automatic multi-color / MMU
  changer** like **Happy Hare** or **BoxTurtle (AFC)**.

The short version:

- During normal printing, the buffer feeds automatically in parallel without
  stopping your toolhead.
- During explicit filament loading and unloading (`LOAD_FILAMENT` /
  `UNLOAD_FILAMENT`), the buffer intentionally syncs to the extruder. In those
  special commands, brief visible pauses of the toolhead are expected and
  normal.

`lll.cfg` is the included example and default configuration file. The Python
code also has built-in fallback defaults, but for daily use `lll.cfg` is the
relevant user configuration.

---

## Contents

- [What the Plugin Does](#what-the-plugin-does)
- [What Changed Compared to Older Versions](#what-changed-compared-to-older-versions)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Multiple Buffers (Multi-Buffer): Which Setup Works How?](#multiple-buffers-multi-buffer-which-setup-works-how)
- [Key Configuration](#key-configuration)
- [Normal Operation](#normal-operation)
- [Important GCode Commands](#important-gcode-commands)
- [Status and Logs](#status-and-logs)
- [Troubleshooting](#troubleshooting)
  - [Plugin Fails to Start Because of `motion_queuing`](#plugin-fails-to-start-because-of-motion_queuing)
- [Technical Appendix](#technical-appendix)
- [Flashing Firmware](#flashing-firmware)
- [Credits](#credits)
- [License](#license)

---

## What the Plugin Does

The buffer tracks four main states via its built-in sensors:

| Signal | Simple meaning | Reaction |
|---|---|---|
| `HALL3` | Buffer is empty / arm at bottom | Buffer feeds filament in |
| Middle zone | Buffer is in its normal working range | Buffer holds or feeds to match usage |
| `HALL2` | Buffer is full | Buffer stops feeding |
| `HALL1` | Buffer is overfilled / critical end-stop | Immediate safety stop |

In its current default mode, the plugin is more than a simple "on/off" switch.
It measures how fast your extruder actually consumes filament and adjusts the
buffer feed speed accordingly.

In simple terms:

1. The toolhead pulls filament into the hotend.
2. The buffer measures how fast filament is being used.
3. The buffer motor pushes the matching amount forward.
4. The Hall sensors keep the buffer inside safe mechanical limits.

That is why this project uses its own independent motion queue during printing
instead of `SYNC_EXTRUDER_MOTION` or `MANUAL_STEPPER MOVE` in the normal
`AUTO` print path.

### What the plugin is NOT meant to do

- It should never intentionally pause your printhead during normal printing.
- It is not a second XYZ kinematic system.
- It cannot fix severely miscalibrated hardware on its own.
- It does not replace a true filament encoder or hardware stall detection.

---

## What Changed Compared to Older Versions

If you know older branches or older documentation, keep these points in mind:

- The active printing path uses the Python extension with its own independent
  motion queue.
- The included `lll.cfg` matches this current refactored architecture.
- Standard operation uses Klipper's modern `motion_queuing` integration via
  `use_flush_callback_bang_bang: True`.
- Print start is intentionally guarded: `AUTO` streaming stays locked until
  real extruder movement is detected.
- High-flow compensation prevents the buffer from falling behind in the middle
  zone at high volumetric flow rates.

---

## Requirements

You need:

- **recent official mainline Klipper** (`Klipper3d/klipper`) that includes the
  internal `motion_queuing` module (`klippy/extras/motion_queuing.py` with
  `register_flush_callback(..., can_add_trapq=True)`)
  - **Important:** Only **mainline Klipper** is officially supported and
    tested. Older Klipper builds (e.g. v0.12), **manufacturer/vendor forks**
    (such as pre-installed Klipper on Creality, Qidi, Sovol, Elegoo, or older
    BTT/Fly images), and **RatOS v2.1.x** (pins `Rat-OS/klipper` on Klipper
    `v0.12.0` without `motion_queuing`) will fail to start Klipper. **Kalico**
    is currently not officially supported/tested (builds up to `v2026.09.00`
    lack `motion_queuing`; newer builds from `v2026.10.00` onward differ in
    module/import internals and remain unverified — see
    [Plugin Fails to Start Because of `motion_queuing`](#plugin-fails-to-start-because-of-motion_queuing)).
  - `./install.sh` automatically checks `motion_queuing.py` before installing
    and warns if your Klipper build is incompatible.
  - Quick check via SSH on your printer host:
    ```bash
    ls ~/klipper/klippy/extras/motion_queuing.py
    grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
    git -C ~/klipper log -1 --oneline
    ```
- a working `[mcu LLL_PLUS]` entry (USB connection to the buffer board)
- the Mellow LLL Plus buffer with stepper and Hall/entrance sensors wired up
- in `printer.cfg`, at minimum:
  - `[pause_resume]` (so Klipper can pause on jams or filament runout)
  - `[respond]` for the `M118` messages in load and unload workflows
  - `[extruder]`
  - `max_extrude_only_distance` large enough for your load/unload macros

With the included `lll.cfg`, set at least this value on your extruder:

```ini
[extruder]
max_extrude_only_distance: 400
```

Why 400?

- `load_slow_distance` in the included config is 100 mm
- `unload_sync_distance` in the included config is 400 mm

For safety, Klipper normally rejects long extruder-only moves (moves without
X/Y travel). Because `UNLOAD_FILAMENT` retracts `unload_sync_distance` in one
continuous move, `max_extrude_only_distance` must be at least as large as the
longest extruder move in your config.

---

## Installation

### 1. Clone the repository

```bash
cd ~
git clone https://github.com/Avatarsia/BufferPLUS-klipper.git
cd BufferPLUS-klipper
```

New installations and updates use `main`.

### 2. Run the installer

```bash
./install.sh
```

The installer can:

- symlink the Python extension files into `klippy/extras/`
- copy `lll.cfg` to `printer_data/config/`
- add `[include lll.cfg]` to `printer.cfg`
- optionally add the Moonraker `update_manager` block

### 3. Restart Klipper

```bash
sudo systemctl restart klipper
```

### 4. Verify in the console

In your Klipper console (Mainsail / Fluidd):

```gcode
BUFFER_STATE_DUMP BUFFER=mellow
```

If you only have a single buffer instance, most commands also work without
`BUFFER=mellow`. This documentation writes `BUFFER=mellow` explicitly so every
example stays unambiguous.

### Multiple Buffers (Multi-Buffer): Which Setup Works How?

Quick overview depending on your printer hardware:

| Your setup | Does it work? | How? |
|---|---|---|
| **1 toolhead + 1 buffer** | **Yes (default)** | Use `lll.cfg` out of the box. |
| **Multiple toolheads / extruders + 1 buffer each** (e.g. IDEX or toolchanger with `extruder` and `extruder1`) | **Yes, built in** | Assign `extruder:` inside each `[buffer_feeder NAME]` section. **No Happy Hare needed.** |
| **1 toolhead (1 extruder) + multiple buffers** (e.g. multiple spools into a Y-splitter / 4-in-1 hub feeding *one* toolhead) | **No automatic filament switching** | This plugin is neither an MMU controller like Happy Hare nor passive. See the FAQ below. |

#### FAQ: 1 toolhead with multiple buffers -- Happy Hare or passive?

Many users assume an extra buffer just sits there "passively" and only pushes
when filament pulls on its lever. **With this Klipper plugin, it is NOT
passive:**

- Every configured `[buffer_feeder]` actively monitors its assigned extruder.
- By default, every buffer enters `AUTO` mode automatically on boot
  (`auto_engage_on_boot: True`) and at print start
  (`auto_engage_on_print_start: True`), and runs clog detection (`CLOG` / `JAM`).
- If **multiple buffers are in `AUTO` mode watching the same `extruder` at the
  same time**, an unused/parked buffer still sees every extrusion move. It will
  either try to feed unnecessarily or -- if parked full at `HALL2` -- falsely
  trigger a **CLOG/JAM** after 60 s and 30 mm of extrusion, pausing your print.

Depending on what you want with "1 toolhead + multiple buffers", there are three
clean options:

1. **Automatic multi-color / multi-material changes during a print (`T0`, `T1`, ...):**
   You need an MMU controller such as **Happy Hare** (or AFC / custom
   toolchange macros) to manage lanes, splitter moves, and toolchanges.
   *Important:* Happy Hare and `[buffer_feeder]` cannot control the same stepper
   pins at the same time.
2. **Manual spool switching between prints with this plugin (e.g. via a splitter):**
   Define multiple `[buffer_feeder]` sections pointing to `extruder`, and set
   `auto_engage_on_boot: False` and `auto_engage_on_print_start: False` in
   `lll.cfg` so inactive buffers stay idle. Before printing, turn **only the
   loaded buffer** on (`BUFFER_AUTO_ON BUFFER=<active>`) and turn all others off
   (`BUFFER_AUTO_OFF BUFFER=<inactive>`).
3. **Purely passive / standalone spool buffers** (for example local buffers
   sitting in front of an MMU, reacting only to their own mechanical arm
   without Klipper controlling them):
   That requires the **stock standalone Mellow STM32 firmware** on the buffer
   board rather than this Klipper plugin.

#### Configuration for multiple extruders (1 buffer per extruder)

Each `[buffer_feeder NAME]` section can be bound to its own Klipper extruder via
`extruder:`. If omitted, it defaults to `extruder`. The snippet below adds the
relevant lines to your hardware sections:

```ini
[buffer_feeder mellow]
extruder: extruder
# Stepper, sensor pins, and options for the first buffer

[buffer_feeder mellow2]
extruder: extruder1
# Separate stepper, sensor pins, and options for the second buffer
```

- Both extruders must exist in Klipper. Unknown or invalid extruder objects are
  rejected during connect.
- Each buffer needs its own pins and its own TMC driver section, e.g.
  `[tmc2208 buffer_feeder mellow2]`. Separate boards need their own `[mcu ...]`
  names and serial addresses; update the pin prefixes accordingly.
- Only duplicate the hardware sections, not all of `lll.cfg`: the shared macros
  must only be defined once.
- AUTO feed demand, temperature checks, CLOG detection, and runout follow-on
  each use the buffer's assigned extruder. Print status, print end, and `PAUSE`
  still apply printer-wide.

```gcode
BUFFER_AUTO_ON BUFFER=mellow
BUFFER_AUTO_ON BUFFER=mellow2
BUFFER_STATE_DUMP BUFFER=mellow2

# Activate the matching extruder before LOAD/UNLOAD:
ACTIVATE_EXTRUDER EXTRUDER=extruder1
LOAD_FILAMENT BUFFER=mellow2
UNLOAD_FILAMENT BUFFER=mellow2
```

The included `LOAD_FILAMENT`, `UNLOAD_FILAMENT`, and `CLEAR_JAM` macros accept
`BUFFER=`; if omitted, `mellow` remains the macro default. With multiple buffer
instances, direct plugin commands always require `BUFFER=NAME`.
`BUFFER_SYNC_TO_EXTRUDER`, `BUFFER_LOAD_SYNCED`, and the LOAD/UNLOAD workflows
default to the buffer's configured extruder. Passing an explicit `EXTRUDER=`
only applies to that single command and does not change the AUTO assignment.
Workflows that issue `G1 E` reject a mismatched active extruder before heating
or feeding; there is no automatic tool switching.

`BUFFER_BASELINE_RUN` also accepts `BUFFER=` and defaults to `mellow`.

Migration note for custom macros: the internal GCode state slot is now named
`buffer_feeder_op_<buffer_name>` instead of `buffer_feeder_op` (for example
`buffer_feeder_op_mellow2`). Update custom `SAVE_GCODE_STATE` /
`RESTORE_GCODE_STATE` calls accordingly, or preferably use
`BUFFER_SAVE_MACRO_STATE`, `BUFFER_RESTORE_MACRO_STATE`, and
`BUFFER_RESTORE_STATE` with `BUFFER=NAME`, which also track recovery state.

### Updating

**One-time migration to `main`** while the printer is idle. The old updater
copies the example config even after pulling a newer script. Fetch the new
script before running it in the installation directory.

```bash
cd ~/BufferPLUS-klipper && git pull --ff-only && ./update.sh
```

The updater switches legacy project branches to `main`, tracks `origin/main`
and restarts Klipper. It stops on local Git changes or diverging history.
It preserves custom printer pins and calibration and backs up recognized
old templates before replacing them. Unmodified LOAD and BASELINE macro bodies
are upgraded even when the pins have changed. If you see a warning about custom
macros, compare `LOAD_FILAMENT` and `BUFFER_BASELINE_RUN` with the template.
The interactive installer `./install.sh` shows differences.

For later updates run `./update.sh`. This rotates `klippy.log` via Moonraker
before restarting Klipper by default. Verify `git branch --show-current`
prints `main`.

To skip log rollover for one run:

```bash
ROLLOVER_KLIPPY_LOG=0 ./update.sh
```

If Moonraker runs on a non-default port/URL:

```bash
MOONRAKER_URL=http://127.0.0.1:7125 ./update.sh
```

### Moonraker Auto-Update

The updater backs up and adjusts the BufferPLUS entry in `moonraker.conf`.
Set `MOONRAKER_CONF` for a separate file. Restart Moonraker after a change.
Klipper loads private modules alongside the target of the `buffer_feeder.py`
symlink, so a Git update needs no new links or `install_script`.

Example:

```ini
[update_manager buffer_feeder]
type: git_repo
path: ~/BufferPLUS-klipper
origin: https://github.com/Avatarsia/BufferPLUS-klipper.git
primary_branch: main
is_system_service: False
managed_services: klipper
```

---

## Key Configuration

Not every option matters equally to every user. In practice, there are two
groups of settings:

### Values you will almost always tune for your printer

| Parameter | Section | Purpose |
|---|---|---|
| `rotation_distance` | `[buffer_feeder mellow]` | accurate filament distance per buffer motor revolution |
| `load_fast_distance` | `[buffer_feeder mellow]` | fast feed distance from buffer to just before the toolhead |
| `load_slow_distance` | `[buffer_feeder mellow]` | slow push distance through heatbreak/hotend during loading |
| `unload_sync_distance` | `[buffer_feeder mellow]` | synchronized extruder retract distance during unloading |

### Optional: Toolhead switch sensor for loading and unloading

A Klipper filament switch sensor located right before the extruder gears can
automate the transition during loading and unloading. Enable it in
`[buffer_feeder mellow]`:

```ini
load_endstop_sensor: filament_switch_sensor toolhead
load_fast_distance: 1000
load_sensor_to_extruder: 10
```

`[filament_switch_sensor toolhead]` must be defined once in `printer.cfg` (or
an included file) with the matching `switch_pin`. Do not use a motion sensor,
and do not define that pin a second time in `[buffer_feeder]`. The section name
and pin polarity must match your hardware.

If `load_endstop_sensor` is omitted, the classic distance-based load/unload
macros remain active. If a sensor is configured but fails to load, the startup
error names the missing section and `switch_pin` -- fix the name/section or
remove `load_endstop_sensor` if you do not have a toolhead sensor. There is no
silent fallback to distance-based loading when a configured sensor fails.

`LOAD_FILAMENT` feeds fast until the sensor triggers, then feeds slowly by
`load_sensor_to_extruder` (default **10 mm**) to reach the extruder gears. Any
nominal overshoot already traveled after detection is subtracted automatically.
Afterwards, extruder and buffer run in sync for `load_slow_distance` at
`load_slow_speed`. The older `HALL2` staging phase before sync is skipped on
this sensor path. If the sensor is already triggered at the start, fast feed and
offset feed are skipped while HALL and JAM safety checks stay active.

`UNLOAD_FILAMENT` checks the sensor between short completed moves during the
synchronized retract. As soon as the sensor clears, sync ends and the buffer
retracts alone until the entrance sensor is clear. If the toolhead sensor is
already clear at start, the synced phase is skipped. `SYNC_DIST` or
`unload_sync_distance` caps the sensor search and aborts if the sensor fails to
clear. Tip-forming retracts are also monitored, and errors cleanly restore sync
and saved GCode state.

During the sensor workflow, sensor evaluation remains enabled while automatic
insert/runout actions are temporarily suppressed; the previous state is restored
on success or error.

During `LOAD_FILAMENT`, an early sensor trigger also stops fast feed cleanly
(for example when filament is already partially loaded). Without a trigger, the
search stops with an error no later than 110% of `load_fast_distance`. The direct
low-level command `BUFFER_LOAD_PHASE1` keeps its 90..110% verification window,
with `DISTANCE` overriding the target distance. During fast feed to the
toolhead sensor, `HALL1` pauses feeding and automatically resumes once `HALL1`
clears; only if `HALL1` stays continuously active for more than **30 seconds**
does it abort (every clear resets the timer). `max_feed_time` limits total
search time excluding these `HALL1` pauses, and the 110% distance limit holds
across all resumes. `JAM`, `HALT`, and sensor faults still abort immediately
without resuming. After sensor arrival (the 10 mm offset and sync) and in direct
`BUFFER_LOAD_PHASE1`, standard `HALL1` aborts apply unchanged.

Distance is computed from scheduled nominal moves at the time of sensor
detection (slip is not measured). Move segments are capped at
`min(3, interrupt_chunk_mm, max_move_chunk_mm)` mm. Sensor latency, 10 ms
polling, and already-queued steps cause some overshoot -- this is not a
hardware-immediate homing endstop, so place the switch upstream of any hard
mechanical stop. Also ensure the sensor's `insert_gcode` does not start another
load sequence.

### Pre-tuned values in the included `lll.cfg`

The included `lll.cfg` is not a bare minimum skeleton -- it is a pre-tuned
working baseline. Key defaults:

| Parameter | Value in `lll.cfg` | Meaning |
|---|---:|---|
| `feed_speed` | `32` | upper AUTO feed speed (mm/s; limits pressure spikes toward the toolhead) |
| `min_feed_floor` | `10.0` | lower `HALL3` minimum so medium-to-high flows enter dynamic speed control earlier |
| `lead_time` | `0.12` | scheduling lookahead time for planned buffer moves (seconds) |
| `use_flush_callback_bang_bang` | `True` | modern printing path via Klipper's `motion_queuing` (parallel, no printhead pauses) |
| `flush_callback_chunk_mm` | `45` | larger refill chunks for high throughput |
| `interrupt_chunk_mm` | `3` | small safety sub-chunks so feeding stops quickly when `HALL2`/`HALL1` triggers |
| `strict_print_start_guard` | `True` | blocks AUTO feed until real extrusion starts |
| `high_flow_mm3s_threshold` | `24.0` | high-flow protection against under-feeding (mm^3/s) |
| `buffer_debug_metrics` | `True` | logs diagnostic metrics to `klippy.log` (currently on for hardware testing) |

### Debug switches

| Parameter | Effect |
|---|---|
| `buffer_debug_events` | logs internal decisions and handler events to `klippy.log` |
| `buffer_debug_metrics` | logs live measurements, sensor states, and timing to `klippy.log` |

For everyday printing, only leave `buffer_debug_metrics` enabled when actively
running hardware diagnostics.

### High-flow note

Current logic accounts for high volumetric flow rates. Above
`high_flow_mm3s_threshold`, the middle zone keeps feeding proportionally even
when linear extruder speed is below the classic `min_feed_floor`.

Practical reason:

- `24 mm^3/s` with `1.75 mm` filament is only ~`10 mm/s` linear speed.
- On this reference setup, `min_feed_floor` is intentionally set to `10.0` so
  around `24-30 mm^3/s` the buffer transitions smoothly out of the fixed `HALL3`
  minimum into dynamic speed matching.
- Without this rule, the buffer tends to run too bursty at high flow and can
  under-feed.

---

## Normal Operation

### Normal printing

In typical operation:

1. Filament is loaded in the buffer.
2. You start a print.
3. The plugin briefly waits until real extruder movement begins.
4. Only then does automatic buffer feeding engage.

This prevents the buffer from feeding prematurely during heat-up or pre-print
homing.

### Loading filament

The included macro is:

```gcode
LOAD_FILAMENT
```

Sequence:

1. The buffer feeds quickly up to just before the toolhead.
2. The buffer fills until its sensor signal is reached.
3. Buffer and extruder run briefly in sync so filament enters the hotend
   cleanly.

Important:

- That final synced phase is intentionally a special-purpose path.
- During this phase, the toolhead / normal planner may visibly pause briefly.
- That is expected for `LOAD_FILAMENT` and does not affect normal `AUTO`
  printing.

### Unloading filament

```gcode
UNLOAD_FILAMENT
```

This macro handles:

- tip forming
- optional tip cooling
- synchronized retract with the extruder
- retracting the rest of the filament back out through the buffer

### Filling the buffer manually

If filament is at the entrance and you want to pre-tension/fill the buffer:

```gcode
FORCE_BUFFER_FILL BUFFER=mellow
```

To abort:

```gcode
STOP_BUFFER_FILL BUFFER=mellow
```

### Resetting a jam

If the buffer enters `JAM` state:

```gcode
CLEAR_JAM
```

or directly:

```gcode
BUFFER_CLEAR_JAM BUFFER=mellow
```

---

## Important GCode Commands

### Everyday commands

| Command | Purpose |
|---|---|
| `BUFFER_AUTO_ON BUFFER=mellow` | enable AUTO mode |
| `BUFFER_AUTO_OFF BUFFER=mellow` | disable AUTO mode and clear lockouts |
| `BUFFER_HALT BUFFER=mellow` | immediately stop the feeder |
| `BUFFER_STATE_DUMP BUFFER=mellow` | print full internal state |
| `BUFFER_WAIT_IDLE BUFFER=mellow` | wait until the buffer is completely idle |
| `FORCE_BUFFER_FILL BUFFER=mellow` | manually grip and fill the buffer |
| `STOP_BUFFER_FILL BUFFER=mellow` | abort active fill/grip operation |
| `CLEAR_JAM` | clear JAM lockout via wrapper macro |

### Direct motion

| Command | Purpose |
|---|---|
| `BUFFER_FEED BUFFER=mellow DISTANCE=<mm> SPEED=<mm/s>` | feed filament forward |
| `BUFFER_RETRACT BUFFER=mellow DISTANCE=<mm> SPEED=<mm/s>` | retract filament backward |

Without `DISTANCE`, `BUFFER_FEED` runs continuously until stopped.

### Load/unload building blocks

Mostly meant for debugging or custom macros:

| Command | Purpose |
|---|---|
| `BUFFER_LOAD_PHASE1 BUFFER=mellow` | fast feed up to just before the toolhead |
| `BUFFER_LOAD_PHASE3 BUFFER=mellow` | buffer sensor phase during load |
| `BUFFER_LOAD_SYNCED BUFFER=mellow EXTRUDER=extruder DISTANCE=<mm> SPEED=<mm/s>` | final synced extruder push with guaranteed UNSYNC/RESTORE |
| `BUFFER_UNLOAD_PHASE3 BUFFER=mellow` | retract until entrance sensor clears |
| `BUFFER_SYNC_TO_EXTRUDER BUFFER=mellow EXTRUDER=extruder` | bind buffer stepper to extruder |
| `BUFFER_UNSYNC BUFFER=mellow` | unbind buffer stepper back to its own queue |

Without `DISTANCE`/`SPEED`, `BUFFER_LOAD_SYNCED` uses the configured
`load_slow_distance` and `load_slow_speed`. It adopts an active macro save
slot if present and restores the original E mode even on error; without a slot,
it saves/restores state itself. `EXTRUDER` must match the active extruder. A
failed SAVE aborts before `M83`; a failed RESTORE keeps the slot available for
`BUFFER_RESTORE_STATE`.

### Sensors and buttons

`buffer_sensor_messages: False` under `[buffer_feeder mellow]` silences
normal HALL1, HALL2, HALL3 and entrance transitions. Warnings, JAM,
runout and stops remain active. With console messages off, use
`buffer_debug_events: True` to log transitions to the Klipper log.

```gcode
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=0
```

Buttons have an independent 10 ms debounce. Holding for 350 ms starts
continuous motion until release. A single click causes no movement except
during `MEASURE_LOAD_START`. A double click triggers a pulse after
`triple_click_window` (default 1.5 s). Releasing the third click triggers
only the burst. Feed bursts are disabled by default.

HALL1 pauses fast loading. After 30 continuous seconds the load aborts and
discards the remaining distance. Without a toolhead sensor, use the
`LOAD_FILAMENT` macro. It explicitly enables distance mode with
`ALLOW_DISTANCE=1`.

### Live runtime tuning

Main tuning command:

```gcode
BUFFER_SET
```

Called without arguments, it prints all current runtime values.

Examples:

```gcode
BUFFER_SET DEBUG_EVENTS=1
BUFFER_SET DEBUG_METRICS=1
BUFFER_SET HIGH_FLOW_MM3S=30
BUFFER_SET LEAD_TIME=0.10
BUFFER_SET SPEED=75
```

Common `BUFFER_SET` parameters:

| Parameter | Effect |
|---|---|
| `CHUNK_MM` | change `flush_callback_chunk_mm` |
| `INTERRUPT_CHUNK_MM` | change safety sub-chunk size |
| `SPEED` | change `feed_speed` |
| `LEAD_TIME` | change `lead_time` |
| `MAX_MOVE_CHUNK_MM` | change maximum move size |
| `SENSOR_MESSAGES` | toggle normal sensor transitions in the console |
| `DEBUG_EVENTS` | toggle event logging |
| `DEBUG_METRICS` | toggle metric logging |
| `STRICT_START_GUARD` | toggle print-start guard |
| `CRITICAL_GUARD_S` | guard window after critical actions |
| `CONSERVATIVE_MODE` | enable a more conservative test mode |
| `HIGH_FLOW_MM3S` | change high-flow threshold |

Note: `BUFFER_SET` changes are not saved across restarts. Once a value works
well, copy it into `lll.cfg`.

---

## Status and Logs

### Quickest health check

```gcode
BUFFER_STATE_DUMP BUFFER=mellow
```

This gives the clearest overview of:

- current state
- sensor states
- active guards
- JAM / RUNOUT status
- debug flags

### Useful status fields for Jinja macros

Accessed via:

```jinja
printer["buffer_feeder mellow"].<field>
```

Key fields:

| Field | Meaning |
|---|---|
| `state` | current main buffer state |
| `hall_empty` | `HALL3` active |
| `hall_full` | `HALL2` active |
| `hall_overflow` | `HALL1` active |
| `entrance_detected` | filament detected at entrance |
| `continuous_feed` | buffer is currently feeding continuously |
| `jam_active` | JAM lockout is active |
| `bang_bang_suspended` | AUTO suspended while paused |
| `print_phase` | `inactive`, `guarded`, `active`, or `paused` |
| `critical_action_guard_remaining_s` | remaining time of a guard window |
| `synced_to_extruder` | name of extruder if buffer is currently synced |

### Logs for debugging

There are two logging levels:

1. `buffer_debug_events`
   - decision logs (why a submit happened or was skipped)
2. `buffer_debug_metrics`
   - telemetry (sensor zones, extruder consumption, timing, high-flow status)

Both write directly to `klippy.log`.

Recommended workflow:

1. Reproduce the issue.
2. Run `BUFFER_SET DEBUG_EVENTS=1`.
3. Optionally also run `BUFFER_SET DEBUG_METRICS=1`.
4. Repeat the test.
5. Turn debug flags back off afterwards.

---

## Troubleshooting

### Plugin Fails to Start Because of `motion_queuing`

**What does this error mean in plain English?**
To feed in parallel without pausing your toolhead, this plugin relies on
Klipper's internal `motion_queuing` subsystem. If your Klipper build is too old
or comes from a manufacturer fork that lacks it, Klipper will refuse to start.

Check your exact error message to see which of the three cases applies:

1. **`buffer_feeder requires Klipper's motion_queuing module` or `Unable to load module 'motion_queuing'` (most common)**
   - **Cause:** `klippy/extras/motion_queuing.py` is missing from your Klipper
     installation. This almost always happens on **outdated mainline Klipper**
     (e.g. v0.12), **RatOS v2.1.x** (`Rat-OS/klipper`), **vendor Klipper
     forks** (such as stock firmware on Creality, Qidi, Sovol, Elegoo, or older
     BTT/Fly images), or older **Kalico** builds (up to `v2026.09.00`).
   - **Fix:** Update Klipper to **recent official mainline Klipper**. This
     plugin cannot start on closed vendor forks that omit `motion_queuing`, and
     **Kalico** is not officially supported/tested (even newer builds from
     `v2026.10.00` onward differ in module/import internals).

2. **`buffer_feeder requires a newer motion_queuing API. Missing: ...`**
   - **Cause:** `motion_queuing` exists, but it is an older revision missing
     required methods (`allocate_trapq`, `lookup_trapq_append`,
     `check_step_generation_scan_windows`, `note_mcu_movequeue_activity`).
   - **Fix:** Update mainline Klipper further.

3. **`use_flush_callback_bang_bang requires Klipper's motion_queuing.register_flush_callback() API` (or `can_add_trapq=True`)**
   - **Cause:** `motion_queuing` exists, but is slightly too old for the modern
     flush-callback path enabled by `use_flush_callback_bang_bang: True` in
     `lll.cfg`.
   - **Fix:** Updating mainline Klipper is recommended. **Only in this 3rd
     case**, you can temporarily test setting `use_flush_callback_bang_bang:
     False` in `lll.cfg` (falls back to the older timer path; this does **not**
     help with Case 1 or Case 2).

**Special Case: RatOS v2.1.x & Common Questions**

- **Why doesn't a RatOS update fix this right now?** Even current **RatOS
  v2.1.x** intentionally pins its own `Rat-OS/klipper` fork (`ratos/v2.1.x`,
  Klipper `v0.12.0-402` plus custom `bed_mesh`/`gcode_macro` patches) without
  `motion_queuing.py`.
- **Can `motion_queuing.py` simply be copied into Klipper v0.12?** **No.**
  `motion_queuing.py` is not a standalone extra; it is the core scheduler split
  out in Klipper v0.13 and tightly coupled to `toolhead.py`, `stepper.py`,
  `mcu.py`, and C `chelper` internals. Dropping the file into v0.12 will not
  work.
- **Should you manually swap mainline Klipper onto RatOS v2.1?** **Not
  recommended.** RatOS config options (e.g. `split_delta_z = 0.001`,
  `log_points = False` in `[bed_mesh]`) and RatOS extensions
  (`ratos_hybrid_corexy`, `ratos_dual_carriage_extras`, `ratos_homing`,
  `beacon_*`) target the RatOS v0.12 fork and may break on Klipper v0.13. If
  you want to test mainline Klipper, use a separate SD card image
  instead of modifying your live RatOS installation.
- **Standard mainline Klipper printers (e.g. Voron 2.4):** You do **not** need
  any RatOS patches — stay on unmodified mainline Klipper so Moonraker updates
  stay clean.

**Quick check on your printer host (via SSH):**

```bash
ls ~/klipper/klippy/extras/motion_queuing.py
grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
git -C ~/klipper log -1 --oneline
```

When asking for help in an issue or chat, please include:
- the **exact error message** shown in Mainsail/Fluidd
- your `klippy.log`
- the output of `git -C ~/klipper log -1 --oneline` (or whether you run vendor
  firmware / Kalico)

### The printhead pauses during `LOAD_FILAMENT`

This is expected in the load workflow.

Why:

- Phase 3 of `LOAD_FILAMENT` intentionally uses `BUFFER_SYNC_TO_EXTRUDER` and
  then `BUFFER_UNSYNC`.
- Switching trapqs requires Klipper to flush internally, which can look like a
  short pause.

The key distinction:

- unwanted during normal `AUTO` printing
- intentionally accepted during explicit `LOAD`/`UNLOAD`

### The buffer feeds too early at print start

This is what `strict_print_start_guard` handles.

Check:

- `strict_print_start_guard: True`
- `print_phase` in `BUFFER_STATE_DUMP`
- `buffer_debug_events`

### The buffer does not keep up at high flow

Check these parameters first:

- `feed_speed`
- `min_feed_floor`
- `feed_speed_gain`
- `flush_callback_chunk_mm`
- `interrupt_chunk_mm`
- `high_flow_mm3s_threshold`
- real mechanical friction and calibration

With the current tuning, the region around `24 mm^3/s` and above is the most
relevant.

### Automated baseline flow tests

A host tool is included in the repo:

`tools/buffer_baseline_suite.py`

It can:

- generate a complete multi-case G-code test file
- step through multiple flow rates and tuning combinations automatically
- analyze the resulting `klippy.log` into CSV/JSON summaries

Generator example:

```bash
python3 tools/buffer_baseline_suite.py generate \
  --flows 24 30 40 \
  --feed-speed-gains 1.10 1.20 \
  --min-feed-floors 10 12 \
  --high-flow-thresholds 20 24 \
  --speeds 100 \
  --durations 60
```

Default outputs:

- G-Code: `~/printer_data/gcodes/buffer_baseline_suite.gcode`
- Manifest: `~/printer_data/config/buffer_baseline_suite_manifest.csv`

The generated G-code invokes `BUFFER_BASELINE_RUN` per case and writes stable
benchmark markers to `klippy.log`:

- `BFX_SUITE_START` / `BFX_SUITE_END`
- `BFX_CASE_START` / `BFX_CASE_END`
- `BFX_MEASURE_START` / `BFX_MEASURE_END`

Before each measurement run, `BUFFER_BASELINE_RUN` moves the buffer into a
neutral sensor zone (not `HALL3`, not `HALL2`, not `HALL1`) and then starts the
timed extrusion.

Analysis example:

```bash
python3 tools/buffer_baseline_suite.py analyze \
  --log ~/printer_data/logs/klippy_real.log
```

Default analysis outputs:

- Summary: `~/printer_data/config/buffer_baseline_summary.csv`
- Samples: `~/printer_data/config/buffer_baseline_samples.csv`
- JSON: `~/printer_data/config/buffer_baseline_summary.json`

The summary shows, among other metrics:

- how often the buffer was clamped at `min_feed_floor`
- whether `target_speed` rose visibly above the floor
- `HALL3`/`HALL2`/`HALL1` frequencies
- high-flow share
- log errors such as `Invalid sequence`, `Exception in flush_handler`, and
  `Timer too close`

If the macro writes `BFX_MEASURE_START` / `BFX_MEASURE_END` markers, the tool
evaluates only the measurement window and ignores the prep move.

### "Exception in flush_handler" or "Invalid sequence"

Save `klippy.log` before restarting Klipper.

Look for:

- `Exception in flush_handler`
- `stepcompress ... Invalid sequence`
- `Timer too close`
- the Python traceback immediately above it

The shutdown popup in Mainsail is usually only the end of the chain, not the
root cause.

### Sensors appear inverted

Check first:

- pin wiring
- do not blindly change the `^!` convention in `lll.cfg`
- run `BUFFER_STATE_DUMP BUFFER=mellow` while moving the buffer arm by hand

### Jam detection is too sensitive

Tune:

- `jam_clog_dwell_time`
- `jam_clog_extrude_min`
- `jam_supply_dwell_time`

Or disable completely:

```ini
jam_detection_enabled: 0
```

---

## Technical Appendix

This section stays brief and explains only enough architecture to make the
runtime behavior clear.

### 1. Normal print path

During normal printing:

- the buffer uses its own trapq
- the buffer runs in parallel with the toolhead
- `SYNC_TO_EXTRUDER` is not used
- `flush_step_generation()` is avoided so the toolhead is never stalled

This is the default path with the included config.

### 2. LOAD/UNLOAD special path

During filament load and unload:

- buffer and extruder are intentionally synced together
- this gives cleaner mechanical grip for hotend feeding and tip forming
- brief visible pauses of the normal print path are accepted here

### 3. Print-start guard

The plugin distinguishes between:

- print formally running
- real extrusion actually started
- buffer allowed to start active feeding

That is why `print_phase` and the start guard exist.

### 4. High-flow correction

The buffer uses both the Hall sensors and measured extruder consumption. This
matters especially at higher flows where simple `HALL3` on/off switching reacts
too late or too aggressively.

### 5. Hard limits

What this project does and does not do:

- not an automatic filament changer / MMU for 1 toolhead (multi-buffer support
  is built for 1 buffer per dedicated extruder, e.g. IDEX or toolchanger -- not
  for automatic color changes on a single extruder)
- no persistent automatic calibration
- no encoder-based filament slip detection
- depends on recent mainline Klipper APIs (`motion_queuing`)

---

## Flashing Firmware

Short summary:

1. Flash the Katapult bootloader.
2. Build Klipper firmware with the matching bootloader offset.
3. Set `serial:` in `[mcu LLL_PLUS]` to your USB device path.

Example:

```bash
cd ~/katapult
make menuconfig
make clean && make
sudo dfu-util -a 0 -D out/katapult.bin --dfuse-address 0x08000000:force:mass-erase:leave -d 0483:df11
```

```bash
cd ~/klipper
make menuconfig
make clean && make
python3 ~/katapult/scripts/flashtool.py -f out/klipper.bin -d /dev/serial/by-id/usb-katapult_stm32f072xb_*
```

Then in `lll.cfg`:

```ini
[mcu LLL_PLUS]
serial: /dev/serial/by-id/...
```

---

## Credits

- Original config idea by
  [@ss1gohan13](https://github.com/ss1gohan13)
- Hardware and upstream foundation:
  [Mellow 3D](https://github.com/mellow-3d) and
  [Fly3DTeam](https://github.com/Fly3DTeam/Buffer)
- Klipper pattern reference:
  [Happy Hare](https://github.com/moggieuk/Happy-Hare)
- Katapult:
  [Arksine](https://github.com/Arksine)
- Klipper team

---

## License

This repository is licensed under the GNU GPL v3. See [LICENSE](LICENSE).
