# Mellow LLL Plus Filament Buffer for Klipper

> **Language / Sprache:** [Deutsch (README.md)](README.md) | English

This extension integrates the Mellow LLL Plus Filament Buffer as a Klipper plugin.

**Quick overview for beginners — what it IS, and what it is NOT:**

- **What this plugin IS:** An **active motorized filament feeder** (buffer feeder). While printing, it tracks how much filament your extruder consumes and pushes filament forward from the buffer so your toolhead extruder does not have to pull hard against the spool or long Bowden tubes. Because the buffer runs on its own motion track (its own motion queue / trapq), your printhead **does not** have to pause while the buffer feeds.
- **What this plugin is NOT:** It is **not an automatic multi-color / MMU changer** like **Happy Hare** or **BoxTurtle (AFC)**.

The short version:

- During normal printing (`AUTO`), the buffer feeds in parallel on its own motion queue without stalling the toolhead.
- During explicit filament loading and unloading (`LOAD_FILAMENT` / `UNLOAD_FILAMENT`), the buffer intentionally syncs to the extruder (`SYNC`). Brief visible pauses of the toolhead during those special workflows are expected and normal.

`lll.cfg` is the included example and working configuration file. The Python code also defines internal fallback defaults, but for everyday use `lll.cfg` is the primary user configuration.

---

## Contents

- [How It Works](#how-it-works)
- [Requirements](#requirements)
- [Getting Started: Installation, Updates, and Migration](#getting-started-installation-updates-and-migration)
  - [Option 1: Fresh Installation on main](#option-1-fresh-installation-on-main)
  - [Option 2: Existing Installation Already on main](#option-2-existing-installation-already-on-main)
  - [Option 3: Legacy Installations and Migration from Older Branches](#option-3-legacy-installations-and-migration-from-older-branches)
- [Paths, Symlinks, Config Backups, and Moonraker](#paths-symlinks-config-backups-and-moonraker)
  - [Default Paths and Environment Variables](#default-paths-and-environment-variables)
  - [Symlinks in klippy/extras](#symlinks-in-klippyextras)
  - [Config Backups and Automatic Migration](#config-backups-and-automatic-migration)
  - [Moonraker Integration and Log Rollover](#moonraker-integration-and-log-rollover)
- [Configuration](#configuration)
  - [Initial Setup Values](#initial-setup-values)
  - [Pre-Tuned Values in lll.cfg and Python Defaults](#pre-tuned-values-in-lllcfg-and-python-defaults)
  - [Optional: Toolhead Switch Sensor for Loading and Unloading](#optional-toolhead-switch-sensor-for-loading-and-unloading)
  - [Optional: MCU-Local HALL2 Stop](#optional-mcu-local-hall2-stop)
  - [Multiple Buffers (Multi-Buffer)](#multiple-buffers-multi-buffer)
  - [High-Flow Control and Debug Switches](#high-flow-control-and-debug-switches)
- [Operation, Buttons, Macros, and G-Code Commands](#operation-buttons-macros-and-g-code-commands)
  - [Normal Operation](#normal-operation)
  - [Hardware Buttons](#hardware-buttons)
  - [Included Macros in lll_macros.cfg](#included-macros-in-lll_macroscfg)
  - [Plugin G-Code Commands](#plugin-g-code-commands)
  - [Live Runtime Tuning with BUFFER_SET](#live-runtime-tuning-with-buffer_set)
- [Diagnostics, Status, and Logs](#diagnostics-status-and-logs)
  - [Quickest Health Check](#quickest-health-check)
  - [Toggling Console Sensor Messages](#toggling-console-sensor-messages)
  - [HALL3 Diagnostics and Refill Semantics](#hall3-diagnostics-and-refill-semantics)
  - [Status Fields for Macros](#status-fields-for-macros)
  - [Debug Logs and Baseline Logfile](#debug-logs-and-baseline-logfile)
- [Faults and Troubleshooting](#faults-and-troubleshooting)
  - [Plugin Fails to Start Because of motion_queuing](#plugin-fails-to-start-because-of-motion_queuing)
  - [JAM Faults and Recovery](#jam-faults-and-recovery)
  - [HALL1 Overflow and 30-Second Pause During Loading](#hall1-overflow-and-30-second-pause-during-loading)
  - [Filament Runout at Buffer Entrance](#filament-runout-at-buffer-entrance)
  - [Toolhead Sensor Errors and Distance Mode](#toolhead-sensor-errors-and-distance-mode)
  - [Other Common Issues](#other-common-issues)
- [6-Module Architecture in klipper_extras](#6-module-architecture-in-klipper_extras)
- [Tests, Tools, and Known Limits](#tests-tools-and-known-limits)
  - [Unit and Integration Tests with pytest](#unit-and-integration-tests-with-pytest)
  - [Tools and Verification Scripts in tools](#tools-and-verification-scripts-in-tools)
  - [Automated Baseline Tests with buffer_baseline_suite.py](#automated-baseline-tests-with-buffer_baseline_suitepy)
  - [Known Limits](#known-limits)
- [Flashing Firmware](#flashing-firmware)
- [Credits](#credits)
- [License](#license)

---

## How It Works

The Mellow LLL Plus Buffer reports its mechanical fill state through three Hall sensors plus an entrance filament sensor:

| Signal | Config Pin (`lll.cfg`) | Meaning | Reaction |
|---|---|---|---|
| `HALL3` | `hall_empty_pin` | Buffer is empty / arm at bottom | Allowed to refill once real extrusion is active |
| Middle zone | no Hall active | Buffer is in its working range | Holds or feeds proportionally to extruder usage |
| `HALL2` | `hall_full_pin` | Buffer is full | Stops feeding |
| `HALL1` | `hall_overflow_pin` | Buffer is overfilled / critical end-stop | Safety stop / `OVERFLOW` lockout |
| Entrance | `entrance_pin` | Filament at buffer entrance | Detects insertion (initial grip) and filament runout |

In the default mode (`use_flush_callback_bang_bang: True`), the plugin does more than simple on/off switching:

1. The extruder pulls filament into the hotend.
2. `ExtruderVelocityTracker` measures real filament usage (preferring Klipper's MCU position history `find_past_position`).
3. `FeedSpeedController` computes the target feed speed from sensor zone, linear extruder velocity, and volumetric flow (`mm³/s`).
4. Inside Klipper's flush callback (`motion_queuing.register_flush_callback(..., can_add_trapq=True)`), the buffer appends moves to its own trapq — in parallel with the toolhead, without using `SYNC_EXTRUDER_MOTION` or `MANUAL_STEPPER MOVE`.
5. `HALL2` and `HALL1` mechanically bound and protect the motion.

### What the plugin is NOT meant to do

- It must not intentionally pause your printhead during normal printing.
- It is neither a second XYZ kinematic system nor an MMU controller.
- It does not replace proper mechanical calibration, a true filament encoder, or hardware stall detection.

---

## Requirements

You need:

- **Recent official mainline Klipper** (`Klipper3d/klipper`) with the internal `motion_queuing` module (`klippy/extras/motion_queuing.py` including `register_flush_callback(..., can_add_trapq=True)`).
  - Tests run on **mainline Klipper**. For vendor forks, RatOS and Kalico, check the installed API. The extension cannot start without the module. See [troubleshooting](#plugin-fails-to-start-because-of-motion_queuing).
  - `./install.sh` checks `motion_queuing.py` automatically before installing and warns on incompatible Klipper builds.
  - Quick check via SSH on your printer host:
    ```bash
    ls ~/klipper/klippy/extras/motion_queuing.py
    grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
    git -C ~/klipper log -1 --oneline
    ```
- A working `[mcu LLL_PLUS]` entry (USB connection to the buffer board) with stepper, Hall sensors, entrance sensor, and buttons wired up.
- In `printer.cfg` (or included files), at minimum:
  - `[pause_resume]` (for `PAUSE` on `JAM` or `runout_pause: True`)
  - `[respond]` (for `M118` messages during load and unload workflows)
  - `[extruder]` with a sufficiently large `max_extrude_only_distance`:

```ini
[extruder]
max_extrude_only_distance: 400
```

Why at least `400`? In the default configuration, `load_slow_distance` is `100 mm`, while `UNLOAD_FILAMENT` retracts `unload_sync_distance: 400` continuously during the synced retract phase. `max_extrude_only_distance` must be at least as large as the longest extruder-only move in your configuration.

---

## Getting Started: Installation, Updates, and Migration

Choose the path that matches your current setup. Always install, update, or migrate while the **printer is idle** (no active print).

### Option 1: Fresh Installation on `main`

1. **Create the printer clone** (Git 2.35 or later). Git downloads the required files from `main` and skips tests, documentation and development tools.
   ```bash
   cd ~
   git clone --filter=blob:none --no-checkout --single-branch --branch main https://github.com/Avatarsia/BufferPLUS-klipper.git &&
   cd BufferPLUS-klipper &&
   git show HEAD:tools/printer.sparse | git sparse-checkout set --no-cone --stdin &&
   git checkout main
   ```
2. **Run the interactive installer:**
   ```bash
   ./install.sh
   ```
   The installer first verifies Klipper's `motion_queuing` compatibility and then idempotently performs the steps you approve (individually or all missing steps at once):
   - symlinks `buffer_feeder.py` and its private sidecar modules into `~/klipper/klippy/extras/`
   - copies `lll.cfg` to `~/printer_data/config/lll.cfg` (directly editable in Mainsail/Fluidd)
   - links `~/printer_data/config/lll_macros.cfg` to the macro file in the repository
   - adds `[include lll.cfg]` to `~/printer_data/config/printer.cfg` (safely **before** any existing `SAVE_CONFIG` block)
   - optionally sets up `buffer_feeder` in Moonraker. Restart Moonraker once if the script changed the configuration.
   - optionally restarts Klipper (`sudo systemctl restart klipper`)
3. **Set your USB serial ID and pins in `~/printer_data/config/lll.cfg`** (`serial:` under `[mcu LLL_PLUS]`). Restart Klipper after saving, even if the installer already restarted the service.
   ```bash
   sudo systemctl restart klipper
   ```
4. **Verify in the Klipper console:**
   ```gcode
   BUFFER_STATE_DUMP BUFFER=mellow
   ```
   Before running `LOAD_FILAMENT` for the first time without a toolhead switch sensor, measure `load_fast_distance` using `MEASURE_LOAD_START` (see [Initial Setup Values](#initial-setup-values)).

### Option 2: Existing Installation Already on `main`

Verify that your clone is on `main` if unsure:

```bash
cd ~/BufferPLUS-klipper
git branch --show-current
```

**Regular updates** — If `buffer_feeder` already appears in the update list and the macro link is in place, select it in Mainsail or Fluidd while the printer is idle. Moonraker updates the Git checkout on `main` and restarts the associated Klipper instance. The linked plugin and macros use the new code. Your local hardware settings stay in `lll.cfg`.

**One-time setup** — If your clone still contains `README.md` or `tests/`, the Moonraker entry is missing or the macros are not linked yet, run the following once on `main` while idle. This also applies if Moonraker has already downloaded the new version.

```bash
cd ~/BufferPLUS-klipper
./update.sh
```

**What stays on the printer** — With Git 2.35 or later, the scripts limit a clean `main` clone to the files listed in [tools/printer.sparse](tools/printer.sparse). These include the plugin, configuration, macros, installation and update tools, license and Git control files. The initial migration may still download development files. Subsequent Moonraker updates use the Git filters. Git keeps history and previously downloaded data in `.git`. Older Git versions leave the checkout unchanged.

**Run the update while the printer is idle.** Keep just `[include lll.cfg]` in `printer.cfg` for BufferPLUS. The new `lll.cfg` loads `[include lll_macros.cfg]` once. Edit pins, distances and diagnostics in your local `lll.cfg`. Editing the linked macro file changes the Git checkout and blocks the next update.

`./update.sh` checks for a clean working tree, fast-forwards `main` from `origin/main`, re-executes itself if `update.sh` changed, migrates recognized legacy config templates/standard macro bodies and the Moonraker entry (with backups), updates all extension symlinks, rolls over `klippy.log` via Moonraker (configurable), and restarts Klipper.

If the script changed `moonraker.conf`, restart Moonraker once from the UI or with `sudo systemctl restart moonraker`. Refresh the update list and check for `buffer_feeder`.

Keep `./update.sh` for repairs and migrations. Moonraker does not run shell scripts after a Git update. If Klipper reports a missing `lll_macros.cfg`, use the script to restore the link. Custom macros kept inline in `lll.cfg` remain your responsibility.

### Option 3: Legacy Installations and Migration from Older Branches

> **Important:** All legacy remote branches have been deleted. **Do NOT run `git pull`** on an old branch — it will fail because the old remote branch no longer exists.

#### 1. Inspect and back up first

Ensure the printer is idle, back up `~/printer_data/config/lll.cfg` (and `moonraker.conf` if applicable), and inspect your clone:

```bash
cd ~/BufferPLUS-klipper
git branch --show-current
git status -sb
```

Only if `git status -sb` shows **no** local changes (no modified, staged, or untracked files) and you are on one of the recognized legacy branches (`refactor/cleanup-all-phases`, `refactor/reduce-codebase-50pct`, `fix/auto-chunk-throughput`, or `fix/pr60-watchdog`), run the one-time migration command:

#### 2. One-time migration to `main` (works for `--single-branch` clones too)

```bash
cd ~/BufferPLUS-klipper
git fetch --no-tags --refmap= origin refs/heads/main:refs/remotes/origin/main && git merge --ff-only --no-overwrite-ignore refs/remotes/origin/main && ./update.sh
```

#### 3. What `update.sh` actually does during the switch

The updated `update.sh` switches the clone to `main` in the following steps.

1. **Branch and clean-tree check:** Accepts only `main` and the four recognized legacy branches (`refactor/cleanup-all-phases`, `refactor/reduce-codebase-50pct`, `fix/auto-chunk-throughput`, `fix/pr60-watchdog`). A detached `HEAD`, an unknown branch, or any modified/staged/untracked file aborts immediately.
2. **Explicit fetch of `origin/main`:** Fetches `refs/heads/main` directly into `refs/remotes/origin/main` (this also works on `--single-branch` clones).
3. **Ancestry check (`--is-ancestor`):** Verifies that neither your current branch nor an existing local `main` contains commits outside `origin/main`.
4. **Switch to `main`:** If local `main` already exists, it runs `git checkout --no-overwrite-ignore main` followed by `git merge --ff-only --no-overwrite-ignore refs/remotes/origin/main`. Otherwise, it creates `main` from `refs/remotes/origin/main`.
5. **Fix refspec and upstream tracking:** For a `--single-branch` clone of a legacy branch, `git remote set-branches origin main` updates the fetch refspec to `main`; otherwise `main` is added if not already covered. It then configures `origin/main` as upstream for `main` (`git branch --set-upstream-to=origin/main main`) so future `git fetch`/`git pull` calls work normally.
6. **Self-re-exec on script update:** If `update.sh` itself changed, it automatically re-runs the new `update.sh` via `exec bash` before migrating configs, updating symlinks, or restarting services.
7. **Config migration, symlinks, log rollover, and Klipper restart:** Verifies `klippy/extras/` has no foreign files/links, runs `python3 tools/migrate_update_config.py`, updates symlinks, rolls over `klippy.log`, and restarts Klipper.

Confirm afterwards:

```bash
git branch --show-current
# Expected output: main
```

If `moonraker.conf` changed, restart Moonraker once. For future updates, select `buffer_feeder` in Mainsail or Fluidd.

#### 4. Abort behavior on dirty or diverging clones

`update.sh` stops before restarting Klipper in the following cases.

- local changes in the repository (modified, staged, or untracked files)
- detached `HEAD` or an unrecognized branch name
- local commits on your current branch or local `main` that are not in `origin/main`
- unreachable `origin` remote
- a foreign file or unrelated symlink under one of the module names in `~/klipper/klippy/extras/`
- a file or an unrelated symlink occupying `lll_macros.cfg` when the macro link is required
- any error while backing up or migrating `lll.cfg` or `moonraker.conf`

**Check what changed after an abort.** Git may already be on `main`. The script updates each config file separately. If `moonraker.conf` fails, `lll.cfg` may already have changed. Compare the files with their `*.bak.*` backups, fix the cause and run `./update.sh` again.

**Important:** Do **not** use destructive Git commands when an abort occurs (no `git reset --hard`, no `git clean`, no forced overwrite). Instead, inspect what changed with `git status -sb`, `git diff`, and `git log --oneline -n 5`, back up `~/printer_data/config/lll.cfg` and any local files, and if needed create a fresh clone on `main` (Option 1) and copy your saved pins and calibration values back in.

---

## Paths, Symlinks, Config Backups, and Moonraker

### Default Paths and Environment Variables

Both `install.sh` and `update.sh` support overriding standard paths and service names via environment variables:

| Variable | Default | Used by | Purpose |
|---|---|---|---|
| `KLIPPER_DIR` | `~/klipper` | `install.sh`, `update.sh` | Klipper directory (`klippy/extras/`) |
| `PRINTER_CFG_DIR` | `~/printer_data/config` | `install.sh`, `update.sh` | Directory containing `lll.cfg` and `printer.cfg` |
| `MOONRAKER_CONF` | `${PRINTER_CFG_DIR}/moonraker.conf` | `install.sh`, `update.sh` | Path to `moonraker.conf` (supports custom paths) |
| `ENABLE_MOONRAKER_UPDATER` | `1` | `update.sh` | Set to `0` to leave Moonraker configuration untouched. |
| `KLIPPER_SERVICE` | `klipper` | `install.sh`, `update.sh` | systemd service name to restart |
| `MOONRAKER_URL` | `http://127.0.0.1:7125` | `update.sh` | Base URL for `klippy.log` rollover |
| `ROLLOVER_KLIPPY_LOG` | `1` | `update.sh` | `1` = roll over `klippy.log` before restart, `0` = skip |
| `ENABLE_SPARSE_CHECKOUT` | `1` | `install.sh`, `update.sh` | `0` leaves the existing checkout and download filters unchanged. |

Examples:

```bash
ROLLOVER_KLIPPY_LOG=0 ./update.sh
MOONRAKER_URL=http://127.0.0.1:7125 MOONRAKER_CONF=~/printer_data/config/moonraker.conf ./update.sh
ENABLE_SPARSE_CHECKOUT=0 ./update.sh
```

### Symlinks in `klippy/extras`

- Both `install.sh` and `update.sh` create flat symlinks in `${KLIPPER_DIR}/klippy/extras/` for `klipper_extras/buffer_feeder.py` and every private sidecar module (`_buffer_config.py`, `_buffer_motion.py`, `_buffer_sensors.py`, `_buffer_workflows.py`).
- `klipper_extras/__init__.py` is **intentionally not linked** because Klipper already owns `klippy/extras/__init__.py`.
- Both scripts remove broken symlinks pointing into this clone’s `klipper_extras/` directory. Before confirming, check whether the installer would replace module links pointing to another clone.
- **Conflict handling:** If a regular file already exists at a target path in `klippy/extras/`, the interactive `./install.sh` backs it up as `<file>.bak` before replacing it with a symlink. The non-interactive `./update.sh` refuses to overwrite foreign files or unrelated symlinks and exits with an error.
- **Sidecar discovery next to symlink target:** At import time, `buffer_feeder.py` resolves `os.path.realpath(__file__)` and sets its package search path to the real repository directory. This lets Klipper load private sidecar modules even after a pure Moonraker Git update without re-running `install.sh` or defining an `install_script`.

### Config Backups and Automatic Migration

- **`lll.cfg` as an editable copy:** `lll.cfg` is installed as a **regular file copy** (not a symlink) in `~/printer_data/config/lll.cfg` so Mainsail and Fluidd can edit it directly. If `install.sh` finds a legacy symlink, it offers to back it up (`lll.cfg.bak.<timestamp>`) and replace it with a copy.
- **Interactive diff (`install.sh`):** When your local `lll.cfg` differs from the repository template, `install.sh` displays a `diff -u` (truncated to 60 lines) and lets you choose to keep your local copy (`k`, default — also used in all-at-once mode) or replace it with the repository version (`r`, saving a backup `lll.cfg.bak.<YYYYMMDD-HHMMSS>` first).
- **Safe `[include lll.cfg]` in `printer.cfg` (`install.sh`):** Before editing `printer.cfg`, `install.sh` creates `printer.cfg.bak.<YYYYMMDD-HHMMSS>`. If a `#*# <------ SAVE_CONFIG ----->` block exists, `[include lll.cfg]` is inserted **above** it so future `SAVE_CONFIG` runs will not overwrite the include. `[pause_resume]` is checked and reported, not inserted automatically (it often lives in an included macro file).
- **Conservative config migration (`update.sh` -> `tools/migrate_update_config.py`):**
  - User INI files are **never** re-serialized through an INI parser; comments, formatting, custom pins, and calibration stay intact.
  - If `~/printer_data/config/lll.cfg` does not exist, the current template is installed.
  - If `lll.cfg` matches a known unmodified legacy template (by Git blob hash, and is not a symlink), the script creates a backup (`lll.cfg.bak.*`) in the same directory and atomically replaces it with the new template.
  - With custom hardware settings and an unmodified standard macro block at the end of the file, the updater backs up `lll.cfg` and replaces only that block with `[include lll_macros.cfg]`. Your settings stay intact. Subsequent updates deliver macros through the symlink and restore the link if missing.
  - Custom macros, changed macro variables or additional sections at the end keep the macros inline. The updater can still upgrade recognized stock `gcode:` bodies of `LOAD_FILAMENT` and `BUFFER_BASELINE_RUN` after a backup if all required `variable_*` entries exist. It preserves custom bodies and variable values. Compare local macros with `lll_macros.cfg` before switching manually.
  - The scripts back up `moonraker.conf` before adding missing update sections or completing the existing `buffer_feeder` entry. They check includes for conflicts. If the entry is in an included file and needs changes, edit that file directly. Do not add a second entry.

### Moonraker Integration and Log Rollover

For manual setup, check `~/printer_data/config/moonraker.conf` and its includes. Each section must exist only once. Use your actual repository path.

```ini
[update_manager]

[update_manager buffer_feeder]
type: git_repo
path: ~/BufferPLUS-klipper
origin: https://github.com/Avatarsia/BufferPLUS-klipper.git
primary_branch: main
managed_services: klipper
```

Restart Moonraker after editing `moonraker.conf` (`sudo systemctl restart moonraker`). Use `managed_services: klipper` even for multiple printers. [Moonraker](https://moonraker.readthedocs.io/en/latest/configuration/#git-repo-configuration) resolves the service name. Its `install_script` option does not run `update.sh`.

Before restarting Klipper, `update.sh` posts `{"application":"klipper"}` to `${MOONRAKER_URL}/server/logs/rollover` by default so each update starts with a fresh `klippy.log`. If `curl` is missing or Moonraker is unreachable, the rollover is skipped without error; set `ROLLOVER_KLIPPY_LOG=0 ./update.sh` to disable it for a run.

---

## Configuration

### Initial Setup Values

These four parameters depend directly on your hardware and Bowden path and should be verified on every printer:

| Parameter | Section | Purpose |
|---|---|---|
| `rotation_distance` | `[buffer_feeder mellow]` | Filament travel per buffer motor revolution (`18.86` in `lll.cfg` with `gear_ratio: 50:17`, `microsteps: 16`) |
| `load_fast_distance` | `[buffer_feeder mellow]` | Fast-feed distance from buffer to just before the toolhead (Python fallback: `1000.0 mm`) |
| `load_slow_distance` | `[buffer_feeder mellow]` | Synchronized slow feed through heatbreak/hotend (`100 mm` in `lll.cfg`, Python fallback: `180 mm`) |
| `unload_sync_distance` | `[buffer_feeder mellow]` | Synchronized extruder retract distance during unloading (Python fallback: `400.0 mm`) |

**Calibrating `load_fast_distance` without a toolhead sensor:**

1. Run `MEASURE_LOAD_START BUFFER=mellow` in the console.
2. Press the **Feed button** on the buffer once -> feeder starts at `manual_speed`.
3. As soon as filament arrives just before the extruder/hotend, press the **Feed button** again (or run `MEASURE_LOAD_STOP BUFFER=mellow`).
4. Subtract ~`10–20 mm` safety margin from the reported distance and set `load_fast_distance` in `lll.cfg`. If `load_fast_distance` stays at the `1000 mm` default, `LOAD_FILAMENT` prints a reminder before loading.

### Pre-Tuned Values in `lll.cfg` and Python Defaults

The included `lll.cfg` is pre-configured for the Mellow LLL Plus board (STM32F072 + TMC2208) and the `motion_queuing` print path:

| Parameter | Value in `lll.cfg` | Python Fallback (`_buffer_config.py`) | Meaning |
|---|---:|---:|---|
| `feed_speed` | `32` | `30.0` | Upper `AUTO` feed speed (`mm/s`) |
| `min_feed_floor` | `10.0` | `15.0` | Lower `HALL3` floor so medium/high flows enter dynamic control earlier |
| `lead_time` | `0.12` | `0.3` | Scheduling lookahead for planned buffer moves (`s`) |
| `use_flush_callback_bang_bang` | `True` | `False` | Modern flush-callback print path via `motion_queuing` |
| `flush_callback_chunk_mm` | `45.0` | `15.0` | Configured flush-callback chunk size (`mm`) |
| `interrupt_chunk_mm` | `3` | `9.0` | Small safety sub-chunks for fast stopping at `HALL2`/`HALL1` (`mm`) |
| `idle_anchor_mode` | `silent` | `move` | No periodic 0.05 mm watchdog anchor moves while idle |
| `idle_motor_disable` | `True` | `False` | Automatically disables the buffer stepper in known standby |
| `grip_duration` | `5` | `10.0` | Initial grip duration on filament insertion (`s` at `grip_speed`, default `55 mm/s`) |
| `load_slow_distance` | `100` | `180.0` | Synchronized hotend load distance (`mm`) |
| `max_feed_time` | `180` | `60.0` | Safety time limit for continuous feeds/searches (`s`) |
| `max_feed_distance` | `4000` | `3000.0` | Safety distance limit (`mm`) |
| `jam_supply_dwell_time` | `240` | `120.0` | `HALL3` dwell duration during active printing before `JAM SUPPLY` (`s`) |
| `buffer_debug_metrics` | `True` | `False` | 1 Hz metric logging to `klippy.log` (set to `False` for quiet daily printing) |
| `buffer_sensor_messages` | `False` | `False` | Silences normal Hall/entrance transitions in the console |

Other notable Python defaults (active unless overridden in `lll.cfg`):

| Parameter | Python Default | Meaning |
|---|---:|---|
| `strict_print_start_guard` | `True` | Blocks `AUTO` streaming at print start until real extrusion is detected |
| `high_flow_mm3s_threshold` | `24.0` | Volumetric flow threshold for middle-zone high-flow carry (`mm³/s`) |
| `feed_speed_gain` | `1.10` | Proportional gain in the middle zone (`>= 1.0`) |
| `hall3_demand_gain` | `1.5` | Demand gain while `HALL3` is active with live extrusion (`>= 1.0`) |
| `feed_hysteresis_stop_factor` | `0.7` | Stop hysteresis factor relative to `min_feed_floor` (`0.1..1.0`) |
| `hall_debounce_ms` | `50` | Debounce window for Hall and entrance sensors (`ms`; buttons fixed at `10 ms`) |
| `hall1_persist_timeout` | `2.0` | Escalation time for standalone `HALL1` in `AUTO` mode (`s`) |
| `jam_clog_dwell_time` / `jam_clog_extrude_min` | `60.0` / `30.0` | Thresholds for `JAM CLOG` (`s` on `HALL2` / `mm` extruded) |
| `park_full_on_print_end` / `park_full_max_mm` | `True` / `150.0` | One-shot fill to `HALL2` at print end (`complete`/`cancelled`) |
| `auto_engage_on_boot` / `auto_engage_on_print_start` | `True` / `True` | Automatically engage `AUTO` on boot / print start |
| `feed_on_manual_extrusion` | `True` | Allows `AUTO` feeding on manual extrusion outside prints |
| `min_temp` | `180.0` | Minimum hotend temperature for load/unload workflows (`°C`, alongside Klipper's `min_extrude_temp`) |

### Optional: Toolhead Switch Sensor for Loading and Unloading

A Klipper filament switch sensor (`[filament_switch_sensor ...]`) positioned just upstream of the extruder gears can control the load and unload transitions automatically. Enable it in `[buffer_feeder mellow]`:

```ini
load_endstop_sensor: filament_switch_sensor toolhead
load_fast_distance: 1000
load_sensor_to_extruder: 10
```

Requirements and rules:

- `[filament_switch_sensor toolhead]` must be defined once in `printer.cfg` (or an included file) with the matching `switch_pin`. Do not use a motion sensor, and do not re-define the pin inside `[buffer_feeder]`.
- Without `load_endstop_sensor`, the distance-based load/unload path remains active. If `load_endstop_sensor` is configured but missing or invalid, Klipper aborts on startup with an explicit error — there is no silent fallback to distance-based loading.
- Ensure the sensor's `insert_gcode` does not trigger a second load sequence. During the sensor workflow, sensor evaluation stays enabled while automatic insert/runout actions are temporarily suppressed (`min_event_systime = NEVER`) and restored on completion or error.

Behavior with a toolhead sensor:

- **`LOAD_FILAMENT`:** Feeds fast (chunks capped at `min(3, interrupt_chunk_mm, max_move_chunk_mm)` mm) until the sensor triggers, subtracts any nominal overrun traveled after detection, and feeds the remaining `load_sensor_to_extruder` offset (default `10 mm`) slowly. Then extruder and buffer run in sync for `load_slow_distance` at `load_slow_speed` (the legacy `HALL2` staging step is skipped). If the sensor is already triggered at the start, fast feed and offset feed are skipped.
  - An early trigger ends fast feed cleanly; without a trigger, the search aborts no later than **110%** of `load_fast_distance` (or at `max_feed_time`). The low-level `BUFFER_LOAD_PHASE1` command retains its **90..110%** verification window (overridable via `DISTANCE`).
  - If `HALL1` activates during fast feed to the sensor, feeding pauses and resumes automatically once `HALL1` clears. Only if `HALL1` stays continuously active for more than **30 seconds** does it abort (`max_feed_time` excludes these `HALL1` pauses; the 110% distance limit applies across all resumes). After sensor arrival — and on `JAM`, `HALT`, or sensor faults — immediate aborts apply.
- **`UNLOAD_FILAMENT`:** Polls the sensor between short completed 1 mm moves during tip forming and synced retract (in recovery from `JAM`/`OVERFLOW`, tip cycles are automatically skipped). As soon as the sensor clears, `SYNC` ends and the buffer retracts alone until the entrance sensor clears. If the sensor is already clear at start, the synced phase is skipped. `SYNC_DIST` / `unload_sync_distance` caps the search and aborts if the sensor fails to clear.

Physical note: Distance is computed from scheduled nominal moves (slip is not measured). Sensor latency, 10 ms polling, and already-queued steps cause slight overshoot — this is not a hardware-immediate homing endstop, so place the switch upstream of any hard mechanical stop.

### Optional: MCU-Local `HALL2` Stop

For setups that want `HALL2` to stop feeding directly on the buffer MCU instead of waiting for host polling, the optional `AutoRefill` mode is available:

```ini
[buffer_feeder mellow]
use_flush_callback_bang_bang: True
auto_refill_mcu_stop: True
auto_refill_jam_surplus_mm: 15.0
```

- `auto_refill_mcu_stop: True` strictly requires `use_flush_callback_bang_bang: True`, a positive `auto_refill_jam_surplus_mm`, and `hall_full_pin` (`HALL2`) on the **same MCU** as the buffer stepper.
- When refilling from `HALL3`, `HALL2` is armed as an MCU-local endstop and the move is split into continuous 3 mm segments. Upon trigger, the buffer MCU halts immediately and the host resynchronizes position and queue state.
- If `HALL2` remains clear past `jam_supply_dwell_time`, `JAM SUPPLY` triggers only once actual feed surplus (fed minus extruded) reaches `auto_refill_jam_surplus_mm`; below that threshold, a low-reserve warning is printed (`HALL2 frei: zu wenig Foerderreserve`).

### Multiple Buffers (Multi-Buffer)

Quick overview for different printer setups:

| Your Setup | Does it work? | How? |
|---|---|---|
| **1 toolhead + 1 buffer** | **Yes (default)** | Use `lll.cfg` out of the box. |
| **Multiple toolheads / extruders + 1 buffer each** (e.g. IDEX or toolchanger with `extruder` and `extruder1`) | **Yes, built in** | Set `extruder:` inside each `[buffer_feeder NAME]` section. **No Happy Hare needed.** |
| **1 toolhead (1 extruder) + multiple buffers** (e.g. via Y-splitter / 4-in-1 hub into *one* toolhead) | **No automatic filament switching** | This plugin is neither an MMU controller nor passive (see below). |

#### FAQ: 1 toolhead with multiple buffers (Happy Hare or passive?)

With this Klipper plugin, a buffer does **not** operate passively in the background:

- Every configured `[buffer_feeder]` actively monitors its assigned extruder.
- By default, every buffer enters `AUTO` on boot (`auto_engage_on_boot: True`) and at print start (`auto_engage_on_print_start: True`), and monitors for `CLOG`/`JAM`.
- If multiple buffers are simultaneously in `AUTO` watching the same `extruder`, an unused parked buffer still sees every extrusion move — it will either feed unnecessarily or (if parked full on `HALL2`) falsely trigger a `CLOG` JAM after 60 s and 30 mm of extrusion, pausing the print.

Three clean approaches for this setup:

1. **Automatic multi-color / multi-material changes during a print (`T0`, `T1`, …):** Use an MMU controller such as **Happy Hare** or **AFC** (Happy Hare and `[buffer_feeder]` must never control the same stepper pins simultaneously).
2. **Manual spool switching between prints (e.g. via a splitter):** Define multiple `[buffer_feeder]` sections pointing to `extruder`, and set `auto_engage_on_boot: False` and `auto_engage_on_print_start: False`. Before printing, enable only the active buffer (`BUFFER_AUTO_ON BUFFER=<active>`) and disable all others (`BUFFER_AUTO_OFF BUFFER=<inactive>`).
3. **Purely passive standalone spool buffers** (for instance in front of an MMU): Use the stock standalone Mellow firmware on the buffer board rather than this Klipper extension.

#### Configuration for multiple extruders (1 buffer per extruder)

Each `[buffer_feeder NAME]` section can bind to its own Klipper extruder via `extruder:` (default: `extruder`):

```ini
[buffer_feeder mellow]
extruder: extruder
# Stepper, sensor pins, and options for the first buffer

[buffer_feeder mellow2]
extruder: extruder1
# Separate stepper, sensor pins, and options for the second buffer
```

- Both extruders must exist in Klipper; unknown or invalid objects are rejected during connect.
- Each buffer needs its own pins and TMC driver section (e.g. `[tmc2208 buffer_feeder mellow2]`); separate boards require separate `[mcu ...]` names and serial addresses.
- Duplicate only the hardware sections. Keep `[include lll_macros.cfg]` once for all buffers.
- `AUTO` demand, temperature checks, `CLOG` detection, and runout follow-on each track the buffer's assigned extruder; print status, print end, and `PAUSE` remain printer-wide.

```gcode
BUFFER_AUTO_ON BUFFER=mellow
BUFFER_AUTO_ON BUFFER=mellow2
BUFFER_STATE_DUMP BUFFER=mellow2

# Activate the matching extruder before LOAD/UNLOAD:
ACTIVATE_EXTRUDER EXTRUDER=extruder1
LOAD_FILAMENT BUFFER=mellow2
UNLOAD_FILAMENT BUFFER=mellow2
```

Multi-instance notes:

- With a single buffer instance, the plugin also registers all commands without `BUFFER=` as a default. Once **multiple** `[buffer_feeder ...]` instances exist, direct plugin commands always require `BUFFER=<NAME>`.
- The macros `LOAD_FILAMENT`, `UNLOAD_FILAMENT`, `CLEAR_JAM`, and `BUFFER_BASELINE_RUN` accept `BUFFER=` and default to `mellow`.
- Workflows that execute `G1 E` reject a mismatched active extruder before heating or feeding (no automatic tool switching). Passing an explicit `EXTRUDER=` applies only to that single command and does not change the `AUTO` assignment.
- **Custom macros:** The internal G-Code state slot is named `buffer_feeder_op_<buffer_name>` (e.g. `buffer_feeder_op_mellow2`). Prefer calling `BUFFER_SAVE_MACRO_STATE`, `BUFFER_RESTORE_MACRO_STATE`, and `BUFFER_RESTORE_STATE` with `BUFFER=<NAME>`.

### High-Flow Control and Debug Switches

Above `high_flow_mm3s_threshold` (default `24.0 mm³/s`, exit hysteresis `1.0 mm³/s`), the controller keeps an active middle-zone feed episode running proportionally via high-flow carry (`0.75 s` grace) even when linear extruder velocity is still below `min_feed_floor`.

Practical context: `24 mm³/s` with `1.75 mm` filament is only ~`10 mm/s` linear extruder speed. That is why `min_feed_floor` is set to `10.0` in `lll.cfg`, allowing a smooth transition out of the fixed `HALL3` minimum into dynamic speed matching around `24–30 mm³/s`.

| Debug Parameter | Effect |
|---|---|
| `buffer_debug_events` | Writes decision and sensor events (`buffer_event[...]`) to `klippy.log` |
| `buffer_debug_metrics` | Writes 1 Hz telemetry (`buffer_metrics: ...`) to `klippy.log` |
| `buffer_sensor_messages` | Toggles normal HALL1/2/3 and entrance transitions in the console |

---

## Operation, Buttons, Macros, and G-Code Commands

### Normal Operation

- **Normal printing:** Filament is loaded in the buffer. After print start, the plugin waits (via `strict_print_start_guard: True`) for real extruder motion and then automatically engages parallel feeding. At print end (`complete`/`cancelled`), `park_full_on_print_end: True` performs a one-shot fill to `HALL2` so the arm parks cleanly.
- **Loading filament:** `LOAD_FILAMENT` (preheats to `AUTO_HEAT_TARGET` if needed, fast-feeds to just before the toolhead or to the toolhead switch sensor, fills to `HALL2` in distance mode, then feeds synchronously into the hotend).
- **Unloading filament:** `UNLOAD_FILAMENT` (preheats if needed, forms the tip, optionally cools, retracts synchronously with the extruder, then retracts through the buffer until the entrance sensor clears).
- **Manual grip/fill:** `FORCE_BUFFER_FILL BUFFER=mellow` (abort with `STOP_BUFFER_FILL BUFFER=mellow`).
- **Clearing a jam:** `CLEAR_JAM` or `BUFFER_CLEAR_JAM BUFFER=mellow`.

### Hardware Buttons

The two physical buttons on the buffer (`feed_button_pin` = `PB12`, `retract_button_pin` = `PB13`) are debounced independently at **10 ms** (separate from `hall_debounce_ms`):

| Gesture | Behavior |
|---|---|
| **Single short click** | **No motion** (accidental-tap protection; prints `short click - no action` after `triple_click_window`). **Exception:** During `MEASURE_LOAD_START`, clicking the **Feed button** starts and stops the measurement feed. |
| **Hold (>= 350 ms)** | Starts continuous motion at `manual_speed` (`15 mm/s`) until release. Returns to `AUTO` after `reenable_cooldown` (`1.0 s`) if ready. |
| **Double click** | Triggers a single pulse (`manual_chunk_distance`, default `10 mm`, at `manual_speed`) once `triple_click_window` (default `1.5 s`) elapses. |
| **Triple click** | On releasing the third click, immediately runs only the burst (`burst_distance`, default `1300 mm`, at `burst_speed`, default `50 mm/s`, cooldown `0.5 s`). **Feed burst is disabled by default** (`feed_burst_enabled: False`). **Retract burst is enabled**, stops automatically once the entrance sensor clears, and returns to `IDLE`. |

**Button safety locks:**

- Buttons are ignored in `JAM`, `LOAD_PHASE_1`, `LOAD_PHASE_3`, `UNLOAD_PHASE_3`, `INITIAL_GRIP`, while synced, or during `HALT`.
- During `HALL1 OVERFLOW`, the **Feed button** is blocked while the **Retract button remains allowed** so you can relieve overflow directly at the hardware.

### Included Macros in `lll_macros.cfg`

| Macro | Underlying Command & Key Parameters |
|---|---|
| `LOAD_FILAMENT` | Calls `BUFFER_LOAD_FILAMENT` with `ALLOW_DISTANCE=1`, `AUTO_HEAT_TARGET` (default `250`), `TEMP_WINDOW` (default `5`). Accepts `BUFFER=` (default `mellow`), `EXTRUDER=`, and parameter overrides. |
| `UNLOAD_FILAMENT` | Calls `BUFFER_UNLOAD_FILAMENT`. Accepts `BUFFER=`, `EXTRUDER=`, `AUTO_HEAT_TARGET` (`250`), `TEMP_WINDOW` (`5`), `TIP_CYCLES` (`6`), `TIP_PUSH` (`8`), `TIP_PULL` (`14`), `TIP_SPEED` (`20`), `USE_COOLING_MOVE` (`1`), `COOL_TEMP` (`170`), `COOL_TEMP_MAX` (`COOL_TEMP + 10`), `TIP_FINAL_RETRACT` (`50`), `TIP_FINAL_SPEED` (`50`), `SYNC_DIST` (`unload_sync_distance`), `FAST_SPD` (`unload_fast_speed`), `MAX_DISTANCE` (`unload_fast_max`). |
| `CLEAR_JAM` | Calls `BUFFER_CLEAR_JAM BUFFER=mellow`. |
| `BUFFER_BASELINE_RUN` | Calls `BUFFER_RUN_BASELINE` for repeatable constant-flow tests (`TEMP=250`, `FLOW=30`, `DURATION=60`, `X=160`, `Y=160`, `Z=200`, `CHUNK_E=100`, `TRAVEL_F=12000`, `DEFAULT_FILAMENT_DIAMETER=1.75`, `PREP_*`, `TAIL_DURATION=2.0`, plus optional `BUFFER_SET` overrides and `CASE_ID`). Cleanup attempts to restore debug flags, print status, filament diameter, `JAM_ACTION`, `HALL3_DEMAND_GAIN` and G-code state. It turns bench mode off. |
| `_SAVE_E_MODE` / `_RESTORE_E_MODE` | Internal helper macros wrapping `BUFFER_SAVE_MACRO_STATE` (+ `M83`) and `BUFFER_RESTORE_MACRO_STATE`. |

### Plugin G-Code Commands

All commands are registered as Klipper mux commands keyed by `BUFFER=<NAME>`. When only one buffer instance exists, they also work without `BUFFER=`; examples below pass `BUFFER=mellow` explicitly.

#### Everyday Control

| Command | Purpose |
|---|---|
| `BUFFER_AUTO_ON BUFFER=mellow` | Enable `AUTO` mode (checks `HALL1`, `JAM`, busy phase, pause) |
| `BUFFER_AUTO_ON_IF_READY BUFFER=mellow` | Enable `AUTO` only if ready; skip without raising an error otherwise |
| `BUFFER_AUTO_OFF BUFFER=mellow [ABORT_WORKFLOW=1\|0]` | Disable `AUTO` (sticky) and clear recovery flags (`ABORT_WORKFLOW=1` aborts active workflows) |
| `BUFFER_HALT BUFFER=mellow` | Immediate stop (sticky; aborts active workflows, preserves existing `OVERFLOW`/`JAM` lockout) |
| `BUFFER_WAIT_IDLE BUFFER=mellow` | Wait until moves and busy phases finish |
| `FORCE_BUFFER_FILL BUFFER=mellow` | Manually trigger initial grip + follow feed (requires filament at entrance) |
| `STOP_BUFFER_FILL BUFFER=mellow` | Abort active fill/grip/manual loops and return to `IDLE` |
| `BUFFER_CLEAR_JAM BUFFER=mellow` | Clear `JAM` lockout after resolving the cause |

#### Direct Motion

| Command | Purpose |
|---|---|
| `BUFFER_FEED BUFFER=mellow [DISTANCE=<mm>] [SPEED=<mm/s>] [TIMEOUT=<s>]` | Feed filament forward (omit `DISTANCE` for continuous feed until stopped/timeout) |
| `BUFFER_RETRACT BUFFER=mellow [DISTANCE=<mm>] [SPEED=<mm/s>] [TIMEOUT=<s>]` | Retract filament backward (omit `DISTANCE` for continuous retract until stopped/timeout) |

#### Load, Unload, Sync, and State Recovery

| Command | Purpose |
|---|---|
| `BUFFER_LOAD_FILAMENT BUFFER=mellow [ALLOW_DISTANCE=1] [EXTRUDER=...] [AUTO_HEAT_TARGET=250] [TEMP_WINDOW=5]` | Full Python load workflow (uses `load_endstop_sensor` automatically if configured; requires `ALLOW_DISTANCE=1` without a sensor) |
| `BUFFER_UNLOAD_FILAMENT BUFFER=mellow [...]` | Full Python unload workflow with guaranteed cleanup (`SYNC`, G-Code state) |
| `BUFFER_LOAD_PHASE1 BUFFER=mellow [DISTANCE=<mm>] [SPEED=<mm/s>]` | Low-level: fast feed to just before the toolhead (90..110% window when an endstop sensor is configured) |
| `BUFFER_LOAD_PHASE3 BUFFER=mellow [MAX_DISTANCE=<mm>] [SPEED=<mm/s>] [STABLE_TIMEOUT=<s>] [OVERFLOW_OK=0\|1] [CHUNK_DISTANCE=<mm>]` | Low-level: fill buffer until `HALL2` (or stable `HALL1` with `OVERFLOW_OK=1`) |
| `BUFFER_LOAD_SYNCED BUFFER=mellow [EXTRUDER=extruder] [DISTANCE=<mm>] [SPEED=<mm/s>]` | Final synchronized extruder push with guaranteed `UNSYNC` and E-mode restore |
| `BUFFER_UNLOAD_PHASE3 BUFFER=mellow [MAX_DISTANCE=<mm>] [SPEED=<mm/s>]` | Low-level: chunked retract until entrance sensor clears |
| `BUFFER_SYNC_TO_EXTRUDER BUFFER=mellow [EXTRUDER=extruder]` | Bind buffer stepper to extruder trapq |
| `BUFFER_UNSYNC BUFFER=mellow` | Return buffer stepper to its own trapq |
| `BUFFER_RESTORE_STATE BUFFER=mellow` | Best-effort restore of a saved `buffer_feeder_op_<name>` G-Code state slot |
| `BUFFER_SAVE_MACRO_STATE BUFFER=mellow` / `BUFFER_RESTORE_MACRO_STATE BUFFER=mellow` | Internal state save/restore helpers for macros |

#### Calibration, Runout Control, and Benchmarks

| Command | Purpose |
|---|---|
| `MEASURE_LOAD_START BUFFER=mellow` / `MEASURE_LOAD_STOP BUFFER=mellow` | Measurement mode for `load_fast_distance` (Feed button starts/stops feed) |
| `CALIBRATE_FEEDER_SYNC BUFFER=mellow` | Intentional no-op (directs to `MEASURE_LOAD_START`, since the feeder runs decoupled in `AUTO`) |
| `ENABLE_RUNOUT_SENSOR BUFFER=mellow` / `DISABLE_RUNOUT_SENSOR BUFFER=mellow` | Sets `print_running=1` / `0` (controls runout `PAUSE`) |
| `BUFFER_STATE_DUMP BUFFER=mellow` | Print complete internal state, sensors, guards, and flags |
| `BUFFER_SET BUFFER=mellow [KEY=VALUE ...]` | Live runtime tuning without restart (no args prints all current values) |
| `BUFFER_PREP_BASELINE BUFFER=mellow [CHUNK_MM=5] [SPEED=...] [MAX_DISTANCE=200] [SETTLE_MS=150]` | Move buffer into the neutral sensor zone (all three Hall sensors off) |
| `BUFFER_BENCH_MODE BUFFER=mellow ENABLE=1\|0 [DURATION=900] [REASON=...]` | Enable/disable benchmark mode (suppresses `JAM`/`CLOG`, attaches `buffer_baseline.log`) |
| `BUFFER_BENCHMARK_MARK BUFFER=mellow EVENT=<...>` | Emit stable benchmark markers (`SUITE_START/END`, `CASE_START/END`, `MEASURE_START/END`) |
| `BUFFER_RUN_BASELINE BUFFER=mellow [...]` | Python implementation behind the `BUFFER_BASELINE_RUN` macro |

### Live Runtime Tuning with `BUFFER_SET`

Calling `BUFFER_SET` with no arguments lists all 18 runtime parameters and their current values. Changes take effect immediately and are **not persistent** — copy values that work well into `lll.cfg`.

Examples:

```gcode
BUFFER_SET BUFFER=mellow
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1
BUFFER_SET BUFFER=mellow DEBUG_EVENTS=1 DEBUG_METRICS=1
BUFFER_SET BUFFER=mellow HIGH_FLOW_MM3S=30 LEAD_TIME=0.10 SPEED=40
```

All supported `BUFFER_SET` parameters:

| Parameter | Internal Attribute | Type / Bounds | Effect |
|---|---|---|---|
| `CHUNK_MM` | `flush_callback_chunk_mm` | float (`> 0`) | Flush-callback chunk size (`mm`) |
| `SPEED` | `feed_speed` | float (`> 0`) | Maximum `AUTO` feed speed (`mm/s`) |
| `ACCEL` | `accel` | float (`> 0`) | Buffer stepper acceleration (`mm/s²`) |
| `INTERRUPT_CHUNK_MM` | `interrupt_chunk_mm` | float (`> 0`) | Safety sub-chunk (`mm`; capped at `max_move_chunk_mm`) |
| `LEAD_TIME` | `lead_time` | float (`> 0`) | Scheduling lookahead (`s`; warns outside `0.05..1.0 s`) |
| `MAX_MOVE_CHUNK_MM` | `max_move_chunk_mm` | float (`> 0`) | Maximum single move chunk (`mm`; also caps `interrupt_chunk_mm` if needed) |
| `FEED_SPEED_GAIN` | `feed_speed_gain` | float (`>= 1.0`) | Proportional gain in the middle zone |
| `HALL3_DEMAND_GAIN` | `hall3_demand_gain` | float (`>= 1.0`) | Demand gain while `HALL3` is active with live extrusion |
| `JAM_ACTION` | `jam_action` | string | G-Code command executed on `JAM` (runtime aliases `NONE` / `DISABLED` disable it) |
| `MIN_FEED_FLOOR` | `min_feed_floor` | float (`> 0`) | Minimum feed floor (`mm/s`) |
| `FILAMENT_DIAMETER` | `filament_diameter` | float (`> 0`) | Filament diameter for volumetric flow calculation (`mm`) |
| `SENSOR_MESSAGES` | `buffer_sensor_messages` | `0` / `1` | Toggle normal HALL1/2/3 and entrance messages in the console |
| `DEBUG_EVENTS` | `buffer_debug_events` | `0` / `1` | Toggle decision/event logging (`buffer_event[...]`) to `klippy.log` |
| `DEBUG_METRICS` | `buffer_debug_metrics` | `0` / `1` | Toggle 1 Hz metric logging (`buffer_metrics: ...`) to `klippy.log` |
| `STRICT_START_GUARD` | `strict_print_start_guard` | `0` / `1` | Block `AUTO` streaming at print start until real extrusion is seen |
| `CRITICAL_GUARD_S` | `critical_action_guard_s` | float (`>= 0`) | Guard window after critical actions like print start/sync/flush (`s`) |
| `CONSERVATIVE_MODE` | `buffer_conservative_mode` | `0` / `1` | Defensive mode (raises guard window to at least `0.75 s`) |
| `HIGH_FLOW_MM3S` | `high_flow_mm3s_threshold` | float (`>= 0`) | Threshold for middle-zone high-flow carry (`mm³/s`) |

---

## Diagnostics, Status, and Logs

### Quickest Health Check

```gcode
BUFFER_STATE_DUMP BUFFER=mellow
```

Prints the main `state`, all four sensors (`HALL3`/`HALL2`/`HALL1`/entrance), both buttons, `continuous_feed`, `pending_remaining`, `print_phase` (with `seen_extrusion` and `guard_left`), `jam_active`, `bang_bang_suspended`, `auto_off_by_user`, `synced_to_extruder`, `macro_state_saved`, `post_full_bias_clamp`, `benchmark_mode`, and active debug flags.

### Toggling Console Sensor Messages

The `HALL3 (leer): ausgeloest` and `freigegeben` messages report the two edges of the sensor signal as the buffer feeds. For quiet operation set `buffer_sensor_messages: False` under `[buffer_feeder mellow]` in `~/printer_data/config/lll.cfg`. Older copies without that key also default to `False` on `main`. Save and restart Klipper while idle.

For live diagnostics choose **one** line. `1` shows transitions and `0` silences them until the next restart.

```gcode
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=0
```

- With `SENSOR_MESSAGES=1`, every debounced transition after the 2-second boot grace prints a status line (for example `Buffer [mellow] HALL3 (leer): ausgeloest` / `freigegeben`).
- With `SENSOR_MESSAGES=0`, warnings, `HALL1 OVERFLOW`, `JAM`, `RUNOUT`, and stop messages remain **always** enabled; if `DEBUG_EVENTS=1` is also set, normal transitions are still logged to `klippy.log` as `buffer_event[sensor]`.

### `HALL3` Diagnostics and Refill Semantics

A common surprise when bench-testing while idle: **an active `HALL3` (`hall_empty`) alone does NOT start feeding in the default `AUTO` path.** That is intentional:

- The buffer arm can rest at `HALL3` while the printer is idle or heating up.
- `FeedSpeedController.compute_target_speed()` returns `0.0 mm/s` on `HALL3` until `velocity_tracker` is ready and measured extruder velocity is `> 0`.
- In addition, the flush callback checks print-phase permission (`print_phase` must be `active` or `manual`; `starting`, `guarded`, `paused`, and `inactive` suppress submission).
- Once the extruder actually extrudes, `hall3_refill_speed()` sets the target speed: `min(min_feed_floor, feed_speed)` below `min_feed_floor`, and `min(max(velocity * hall3_demand_gain, min_feed_floor), feed_speed)` above it.
- Right after stopping on `HALL2`, a **post-full bias clamp** prevents surplus over-feeding in the middle zone and limits brief `HALL3` flicker (< `0.50 s`); once sustained `HALL3` demand resumes, a `1.00 s` recovery window uses smaller 3 mm chunks.

Practical verification steps:

1. Run `BUFFER_STATE_DUMP BUFFER=mellow` and inspect `state`, `hall_empty`, `print_phase`, `seen_extrusion`, and `guard_left`.
2. Enable `BUFFER_SET BUFFER=mellow DEBUG_EVENTS=1 DEBUG_METRICS=1` and extrude briefly with a hot nozzle (`feed_on_manual_extrusion: True` permits `print_phase=manual`).
3. Inspect `klippy.log` for `buffer_metrics:` (`ready=True`, `tracker_vel > 0`, `target_speed > 0`) or `buffer_event[flush_skip_*]` showing why a submit was skipped.

### Status Fields for Macros

Accessed in Jinja templates via `printer["buffer_feeder mellow"].<field>`:

| Field | Meaning |
|---|---|
| `state` | Main buffer state (`INIT`, `IDLE`, `INITIAL_GRIP`, `AUTO`, `MANUAL_FEED`, `MANUAL_RETRACT`, `LOAD_PHASE_1`, `LOAD_PHASE_3`, `UNLOAD_PHASE_3`, `OVERFLOW`, `RUNOUT`, `JAM`) |
| `hall_empty` / `hall_full` / `hall_overflow` | Debounced state of `HALL3` / `HALL2` / `HALL1` |
| `entrance_detected` | Filament detected at buffer entrance |
| `feed_button_pressed` / `retract_button_pressed` | Current button states |
| `continuous_feed` / `feed_direction` | Active feed/stream flag (`True`/`False`) and direction (`+1`/`-1`/`0`) |
| `jam_active` / `fault_overflow` / `halt_requested` | Active fault and halt flags |
| `bang_bang_suspended` | `AUTO` suspended while print is paused |
| `print_phase` | `inactive`, `starting`, `guarded`, `active`, `paused`, or `manual` |
| `print_extrusion_seen` | Whether real extrusion has been seen in the current print |
| `critical_action_guard_remaining_s` / `critical_action_guard_reason` | Remaining duration and reason of an active guard window |
| `extruder` / `synced_to_extruder` | Assigned extruder / currently synced extruder (`None` when unsynced) |
| `benchmark_mode_active` / `benchmark_mode_left_s` | Benchmark mode status and remaining duration |
| `macro_state_saved` | Whether a `buffer_feeder_op_<name>` G-Code state slot is currently saved |
| `buffer_sensor_messages` / `buffer_debug_events` / `buffer_debug_metrics` | Active console/debug flags (plus all other status keys from `TUNING_PARAMETERS`) |

### Debug Logs and Baseline Logfile

- **`buffer_debug_events`** (`DEBUG_EVENTS=1`): Writes rate-limited decision events (`buffer_event[...]`) to `klippy.log` (`flush_submit`, `flush_skip_*`, `print_phase`, `guard_arm`, `high_flow_*`, `sensor`).
- **`buffer_debug_metrics`** (`DEBUG_METRICS=1`): Writes 1 Hz telemetry (`buffer_metrics: ...`) with sensor states, `tracker_vel`, `flow`, `high_flow`, `target_speed`, `pending_remaining`, and `hall1_persist` to `klippy.log`.
- **Dedicated baseline logfile (`~/printer_data/logs/buffer_baseline.log`, configurable via `baseline_log_path`):** While `BUFFER_BENCH_MODE ENABLE=1` is active (for example during `BUFFER_BASELINE_RUN`), buffer log lines are also mirrored into this file.

Recommended debugging workflow:

1. Reproduce the issue.
2. Enable `BUFFER_SET BUFFER=mellow DEBUG_EVENTS=1` (and `DEBUG_METRICS=1` if needed).
3. Repeat the test and save `klippy.log`.
4. Turn debug flags back off (`DEBUG_EVENTS=0 DEBUG_METRICS=0`).

---

## Faults and Troubleshooting

### Plugin Fails to Start Because of `motion_queuing`

To feed in parallel without stalling your toolhead, this plugin relies on Klipper's internal `motion_queuing` subsystem. If your Klipper build is too old or comes from a fork without it, Klipper refuses to start. Check which of the three error messages applies:

1. **`buffer_feeder requires Klipper's motion_queuing module` or `Unable to load module 'motion_queuing'` (most common)**
   - The Klipper installation in use lacks `klippy/extras/motion_queuing.py`.
   - Check the Klipper path and compatibility with your distribution before switching to a supported mainline Klipper build.
2. **`buffer_feeder requires a newer motion_queuing API. Missing: ...`**
   - **Cause:** `motion_queuing` exists, but is missing required methods (`allocate_trapq`, `lookup_trapq_append`, `check_step_generation_scan_windows`, `note_mcu_movequeue_activity`).
   - **Fix:** Update mainline Klipper further.
3. **`use_flush_callback_bang_bang requires Klipper's motion_queuing.register_flush_callback() API` (or `can_add_trapq=True`)**
   - **Cause:** `motion_queuing` exists, but is too old for the flush-callback path enabled by `use_flush_callback_bang_bang: True` in `lll.cfg`.
   - **Fix:** Updating mainline Klipper is recommended. **Only in this 3rd case**, you can temporarily test `use_flush_callback_bang_bang: False` in `lll.cfg` (legacy reactor-timer path; does **not** help with Case 1 or Case 2).

**Special case: RatOS v2.1.x**

- RatOS v2.1.x intentionally pins its `Rat-OS/klipper` fork (`ratos/v2.1.x`, based on Klipper `v0.12.0` plus custom patches) without `motion_queuing.py`.
- `motion_queuing.py` **cannot** simply be copied into Klipper v0.12 — it is the core scheduler split out in v0.13 and tightly coupled to `toolhead.py`, `stepper.py`, `mcu.py`, and C `chelper`.
- Manually swapping mainline Klipper onto a live RatOS v2.1 install is **not recommended**, as RatOS config options and extensions can break (use a separate SD card image if you want to experiment).
- Standard mainline printers (e.g. Voron 2.4) do not need RatOS patches — stay on unmodified mainline Klipper.

**Quick SSH check:**

```bash
ls ~/klipper/klippy/extras/motion_queuing.py
grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
git -C ~/klipper log -1 --oneline
```

When reporting an issue, always include the exact error message, `klippy.log`, and the output of `git -C ~/klipper log -1 --oneline` (or note if you run vendor firmware / Kalico).

### `JAM` Faults and Recovery

The plugin defines six `JAM` triggers (default action during prints: `jam_action: PAUSE`):

| JAM Kind | Trigger Condition | Typical Cause & Action |
|---|---|---|
| `CLOG` | `HALL2` active (without `HALL3`) for `>= jam_clog_dwell_time` (`60 s`) while extruder advances `>= jam_clog_extrude_min` (`30 mm`) | Clogged nozzle, grinding extruder, or a second parked buffer watching the same extruder. |
| `SUPPLY` | `HALL3` active while feeding for `>= jam_supply_dwell_time` (`240 s` in `lll.cfg`), or under `auto_refill_mcu_stop` when feed surplus reaches `auto_refill_jam_surplus_mm` without hitting `HALL2` | Tangled/blocked spool, high PTFE friction, slipping buffer drive gear. |
| `SAFETY_TIMEOUT` | `max_feed_time` (`180 s` in `lll.cfg`) reached in continuous feed without `HALL2` | Motor stall, empty spool, or limit too low for a very long initial Bowden fill. |
| `SAFETY_DISTANCE` | `max_feed_distance` (`4000 mm` in `lll.cfg`) reached in continuous feed without `HALL2` | Slipping gear, kinked filament, or limit too low for your filament path. |
| `LOAD_TIMEOUT` | `BUFFER_LOAD_PHASE3` hits `MAX_DISTANCE` (`load_buffer_max`, default `2000 mm`) without `HALL2` | Filament not reaching buffer or `HALL2` not triggering. |
| `HALL2_STOP` | Only with `auto_refill_mcu_stop: True`: MCU endstop cycle error or `HALL2` active without MCU stop confirmation | Check wiring/MCU timing and save `klippy.log`. |

**Recovering from a `JAM`:**

1. Fix the mechanical cause (spool, PTFE path, nozzle).
2. Run `CLEAR_JAM` (or `BUFFER_CLEAR_JAM BUFFER=mellow`) — or run `UNLOAD_FILAMENT` directly (unloading is allowed as a recovery path from `JAM` and clears recovery flags on success).
3. If the print was paused by a `JAM`, calling `RESUME` also clears the `JAM` lockout and returns to `AUTO` when filament is present.
4. For repeated false alarms, check the measurements and thresholds for `CLOG` and `SUPPLY`. `BUFFER_SET BUFFER=mellow JAM_ACTION=NONE` suppresses only the follow-up command (normally `PAUSE`). Detection and the feeder stop remain active. `BUFFER_SET BUFFER=mellow JAM_ACTION=PAUSE` restores the default action.

### `HALL1` Overflow and 30-Second Pause During Loading

- **During normal operation / `AUTO`:** `HALL1` together with `HALL2` enters `OVERFLOW` immediately and disables the motor. Standalone `HALL1` blocks new forward submits immediately and escalates to `OVERFLOW` after `hall1_persist_timeout` (default `2.0 s`).
- **Recovery:** Forward commands and the Feed button are blocked; the **Retract button** and **`UNLOAD_FILAMENT`** remain allowed. Once `HALL1` clears, the `OVERFLOW` lockout releases automatically.
- **Fast feed with `LOAD_FILAMENT`** pauses on `HALL1` and resumes with the remaining distance once clear. If `HALL1` stays active for about 30 seconds, the load aborts. Check the filament path. Calling `BUFFER_LOAD_PHASE1` directly with a toolhead sensor does not provide this pause.

### Filament Runout at Buffer Entrance

When `entrance_pin` reports no filament (outside active LOAD/UNLOAD/manual motion):

- **During a print with `runout_pause: False` (default — for printers with an external toolhead filament sensor):** The buffer continues for `runout_follow_mm` (default `100 mm`) of measured extrusion, then stops and enters `IDLE`.
- **During a print with `runout_pause: True`:** Immediately halts, disables the stepper, enters `RUNOUT`, and triggers `PAUSE`. Re-inserting filament moves to `IDLE` with recovery armed (`runout_recovery_pending`); calling `RESUME` runs initial grip + fill automatically.
- **Outside a print:** Stops the stepper and returns to `IDLE`.

### Toolhead Sensor Errors and Distance Mode

- **`Druckkopfsensor '...' konnte nicht geladen werden` at Klipper startup:** Verify `[filament_switch_sensor <name>]` with a valid `switch_pin` exists and matches `load_endstop_sensor:` exactly (or remove `load_endstop_sensor` if you do not use one).
- **`LOAD: no load_endstop_sensor. Use LOAD_FILAMENT for distance mode.`:** You called `BUFFER_LOAD_FILAMENT` directly without a configured `load_endstop_sensor`. Use the `LOAD_FILAMENT` macro (or pass `ALLOW_DISTANCE=1` explicitly).
- **Sensor fails to trigger on `LOAD` or fails to clear on `UNLOAD`:** Check `switch_pin` polarity, wiring, filament path, and `load_fast_distance` (110% cap) or `unload_sync_distance` (`SYNC_DIST`).

### Other Common Issues

- **Printhead pauses briefly during `LOAD_FILAMENT` / `UNLOAD_FILAMENT`:** Expected. Switching trapqs (`BUFFER_SYNC_TO_EXTRUDER` / `BUFFER_UNSYNC`) requires Klipper to flush internally (`flush_step_generation`). This does not happen during normal `AUTO` printing.
- **Buffer feeds too early or does not start immediately at print start:** `strict_print_start_guard: True` holds `AUTO` streaming in `print_phase=starting` until real extrusion begins. Check `print_phase` via `BUFFER_STATE_DUMP` and enable `DEBUG_EVENTS=1` if needed.
- **Buffer cannot keep up at high flow:** Check `feed_speed`, `min_feed_floor`, `feed_speed_gain`, `hall3_demand_gain`, `flush_callback_chunk_mm`, `interrupt_chunk_mm`, `high_flow_mm3s_threshold`, and mechanical friction/calibration. Use `tools/buffer_baseline_suite.py` for systematic testing.
- **Sensors appear inverted:** Check wiring, do not blindly flip the `^!` convention in `lll.cfg`, and test by moving the buffer arm through all zones with `BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1` and `BUFFER_STATE_DUMP BUFFER=mellow`.
- **`Exception in flush_handler`, `stepcompress ... Invalid sequence`, or `Timer too close`:** Save `klippy.log` **before** restarting Klipper! Look for the Python traceback directly above the shutdown plus markers such as `Exception in flush_handler`, `Invalid sequence`, and `Timer too close`.
- **Sync or E-mode stuck after an aborted LOAD/UNLOAD:** Run `BUFFER_UNSYNC BUFFER=mellow`, `BUFFER_RESTORE_STATE BUFFER=mellow`, and `STOP_BUFFER_FILL BUFFER=mellow` if needed.

---

## 6-Module Architecture in `klipper_extras`

The extension is organized into six focused files under `klipper_extras/`. The four helper modules intentionally start with an underscore (`_`) so Klipper's `load_config_prefix` discovery skips them and loads only `buffer_feeder.py` as the `[buffer_feeder <name>]` entry point:

| Module | Responsibility |
|---|---|
| `klipper_extras/buffer_feeder.py` | Klipper entry point (`load_config_prefix`, `BufferFeeder`): lifecycle (`klippy:connect`/`ready`/`shutdown`), mux command registration (`register_mux_command`), 50 Hz `_main_tick` & 1 Hz `_jam_tick`, status export (`get_status`), and symlink package path resolution for Moonraker. |
| `klipper_extras/_buffer_config.py` | State and timing constants (`STATE_*`, `Hall1Context`, `SubmitResult`), config parsing (`BufferConfigValues`), runtime defaults (`BufferRuntimeState`), all 18 `BUFFER_SET` parameters (`TUNING_PARAMETERS`, `apply_runtime_tuning`), and C API helper (`cartesian_stepper_args`). |
| `klipper_extras/_buffer_motion.py` | Motion and speed-control layer: `ExtruderVelocityTracker`, `FeedSpeedController` (HALL3/middle zone, high-flow carry, post-full bias clamp), `AutoRefill` (optional MCU-local `HALL2` stop), `PendingStreamLifecycle`, `DisableCoordinator` (stepgen safety on motor disable / `M18`/`M84`), `SyncCoordinator` (own trapq vs. extruder sync), anchor planning, and `MotionMixin` (`_on_mcu_flush`, `_submit_move`, `_halt_motion`). |
| `klipper_extras/_buffer_sensors.py` | Sensors, safety, and session watchdog: `HallSensorMonitor` (debouncing for Hall/entrance/buttons + gestures), `LoadEndstopMonitor` (distance tracking & 30 s HALL1 pause), `FaultManager` (`HALL1` policy, `OVERFLOW`, auto-ready checks), and `SessionWatchdogMixin` (`idle_timeout`, `print_phase`, `critical_action_guard`, park-full, idle watchdog). |
| `klipper_extras/_buffer_workflows.py` | Operator workflows and diagnostics: `CleanupCoordinator` (`gcode_state_scope`, `sync_scope`, `full_reset_to_idle`, `clear_jam`), `ToolheadSensorWorkflow` (sensor-driven LOAD/UNLOAD), `BaselineLogfile` (`buffer_baseline.log`), and `WorkflowsMixin` (`BUFFER_STATE_DUMP`, `LOAD`/`UNLOAD`, `BENCH_MODE`, `BASELINE_RUN`). |
| `klipper_extras/__init__.py` | Local Python package marker for tests and host tools (**intentionally not symlinked** into `klippy/extras/` by `install.sh` or `update.sh`). |

Data-flow summary:

- **Normal print path (`AUTO`):** Own `trapq` -> `ExtruderVelocityTracker` + `FeedSpeedController` -> `_on_mcu_flush` -> `_submit_move` without `flush_step_generation()`.
- **Special path (`LOAD`/`UNLOAD`):** `CleanupCoordinator` saves G-Code state and `SyncCoordinator` temporarily binds to the extruder trapq via `BUFFER_SYNC_TO_EXTRUDER` (with guaranteed `BUFFER_UNSYNC` and state restoration even on errors).

---

## Tests, Tools, and Known Limits

### Unit and Integration Tests with `pytest`

For development, use a separate full clone with `git clone https://github.com/Avatarsia/BufferPLUS-klipper.git`.

The test suite lives in `tests/` (configured via `pytest.ini`) and runs without printer hardware using Klipper fakes (`tests/fakes_klipper.py`):

```bash
pytest
# or compact:
python3 -m pytest tests/ -q
```

It covers the state machine, HALL1/2/3 and entrance logic, button gestures, `BUFFER_SET` runtime tuning, flush-callback streaming, high-flow control, `AutoRefill`, toolhead sensor workflows, multi-buffer/extruder assignment, `LOAD`/`UNLOAD`/`BASELINE` workflows, cleanup guarantees, and (on Linux/POSIX) the full `update.sh` migration suite (`tests/test_update_migration.py`, automatically skipped on Windows).

### Tools and Verification Scripts in `tools`

| Tool | Environment | Purpose |
|---|---|---|
| `tools/buffer_baseline_suite.py` | Host (Python stdlib) | Generates multi-case baseline G-Code suites (`generate`) and analyzes `klippy.log` into CSV/JSON (`analyze`). |
| `tools/migrate_update_config.py` | Printer host (Python 3) | Links `lll_macros.cfg` during installation and updates. Migrates known templates, standard macros and `moonraker.conf` with backups during updates. |
| `tools/run_timing_regressions.py` | Linux + GCC + `cffi`/`pytest` + clean Klipper checkout | Runs `pytest` plus `verify_disable_stepgen.py` and `verify_global_disable_stepgen.py` against real Klipper C libraries (`trapq`/`itersolve`/`steppersync`) (`--klipper-path`, pinned baseline commit; optional `--check-unguarded`). |
| `tools/verify_disable_stepgen.py` / `tools/verify_global_disable_stepgen.py` | Linux + Klipper C | Component regressions for delayed step generation and global motor disable (`M18`/`M84`). |
| `tools/verify_headless_workflows.py` | Linux + built Klipper Linux-process checkout | Headless Klippy regression with two file-output MCUs, real macros, reactor, motion queues, and C `stepcompress`. |
| `tools/verify_hall2_host_reanchor.py` | Linux + Klipper C | Verifies host-side stop/restart re-anchoring against stock Klipper C. |
| `tools/verify_hall2_mcu_stop.sh` / `tools/verify_hall2_mcu_stop.c` | Linux + GCC + Klipper firmware sources | Verifies the MCU-side `HALL2` endstop stop path against Klipper firmware C sources. |

### Automated Baseline Tests with `buffer_baseline_suite.py`

**Before running the generated file**, check travel limits, temperature and flow for your printer. The suite homes if needed, heats and extrudes. It turns `AUTO` off at the end. Tuning overrides such as `SPEED` and `FEED_SPEED_GAIN` may remain active. Check them with `BUFFER_SET BUFFER=mellow` afterwards. If you see `Restore unvollstaendig`, inspect `klippy.log` first.

Example generating 24 cases

```bash
python3 tools/buffer_baseline_suite.py generate \
  --flows 24 30 40 \
  --feed-speed-gains 1.10 1.20 \
  --min-feed-floors 10 12 \
  --high-flow-thresholds 20 24 \
  --speeds 100 \
  --durations 60
```

Default generator outputs:

- G-Code: `~/printer_data/gcodes/buffer_baseline_suite.gcode`
- Manifest: `~/printer_data/config/buffer_baseline_suite_manifest.csv`

Each case invokes `BUFFER_BASELINE_RUN` (including moving the buffer into the neutral sensor zone first) and logs stable markers (`BFX_SUITE_START/END`, `BFX_CASE_START/END`, `BFX_MEASURE_START/END`).

Log analysis example:

```bash
python3 tools/buffer_baseline_suite.py analyze \
  --log ~/printer_data/logs/klippy.log
```

Default analysis outputs:

- Summary: `~/printer_data/config/buffer_baseline_summary.csv`
- Samples: `~/printer_data/config/buffer_baseline_samples.csv`
- JSON: `~/printer_data/config/buffer_baseline_summary.json`

The summary reports `min_feed_floor` clamping, `target_speed` behavior, `HALL3`/`HALL2`/`HALL1` frequencies, high-flow share, and log errors (`Invalid sequence`, `Exception in flush_handler`, `Timer too close`, shutdowns, lost MCU communication). When `BFX_MEASURE_START`/`BFX_MEASURE_END` markers are present, only the measurement window is evaluated.

### Known Limits

- **Not an MMU / automatic filament changer for 1 toolhead:** Multi-buffer support is built for 1 buffer per dedicated extruder (e.g. IDEX or toolchanger), not automatic multi-color changes on a single extruder.
- **Mainline Klipper dependency:** Requires recent mainline Klipper with `motion_queuing` (`register_flush_callback(..., can_add_trapq=True)`). Older builds (v0.12), vendor forks, RatOS v2.1.x, and Kalico are not officially supported.
- **No slip encoder / hardware stall detection:** All feed and distance calculations rely on scheduled nominal steps. On the toolhead switch sensor path, sensor latency, 10 ms polling, and already-queued steps produce slight overshoot — the switch is not a hardware-immediate homing endstop.
- **No persistent auto-calibration:** `BUFFER_SET` changes are temporary (lost on restart); `rotation_distance`, `load_fast_distance`, `load_slow_distance`, and `unload_sync_distance` must be maintained in `lll.cfg`.
- **Automated test scope:** `pytest` uses Python fakes without real MCUs; the Linux verification tools in `tools/` exercise real Klipper C code and headless Klippy, but do not simulate USB/UART serial transport, TMC driver behavior, real thermal dynamics, or mechanical filament slip.

---

## Flashing Firmware

> **Board setup only.** Use Moonraker or `./update.sh` for plugin updates. The DFU command includes `mass-erase` and erases the selected controller’s flash. Verify the board, target device and bootloader offset first.

Short summary for the Mellow LLL Plus board (STM32F072):

1. Flash the Katapult bootloader over DFU.
2. Build Klipper firmware with the matching bootloader offset and flash it via Katapult.
3. Set `serial:` under `[mcu LLL_PLUS]` in `~/printer_data/config/lll.cfg` to your USB device path.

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

- Original config idea: [@ss1gohan13](https://github.com/ss1gohan13)
- Hardware and upstream foundation: [Mellow 3D](https://github.com/mellow-3d) and [Fly3DTeam](https://github.com/Fly3DTeam/Buffer)
- Klipper pattern reference: [Happy Hare](https://github.com/moggieuk/Happy-Hare)
- Katapult: [Arksine](https://github.com/Arksine)
- Klipper team

---

## License

This repository is licensed under the GNU GPL v3. See [LICENSE](LICENSE).
