# Mellow LLL Plus Filament Buffer für Klipper

> **Sprache / Language:** Deutsch | [English (README.en.md)](README.en.md)

Diese Erweiterung bindet den Mellow LLL Plus Filament Buffer als Klipper-Plugin ein.

**Kurz für Einsteiger — was ist das, und was ist es NICHT?**

- **Was das Plugin ist:** Ein **aktiver Filament-Nachförderer** (Buffer-Feeder). Er erkennt beim Drucken, wie viel Filament der Druckkopf verbraucht, und schiebt es motorisiert aus dem Buffer nach — damit der Extruder nicht schwer an der Rolle oder durch lange Bowden-Schläuche ziehen muss. Weil der Buffer auf einer eigenen Bewegungsspur (eigene Queue / Trapq) läuft, muss der Druckkopf dafür **nicht** anhalten.
- **Was das Plugin NICHT ist:** Es ist **kein automatischer Farbwechsler / MMU-System** wie **Happy Hare** oder **BoxTurtle (AFC)**.

Wichtig in zwei Sätzen:

- Im normalen Druckbetrieb (`AUTO`) fördert der Buffer parallel über seine eigene Motion-Queue nach, ohne den Druckkopf auszubremsen.
- Beim expliziten Laden und Entladen (`LOAD_FILAMENT` / `UNLOAD_FILAMENT`) wird der Buffer bewusst an den Extruder gekoppelt (`SYNC`). Kurze sichtbare Pausen des Druckkopfs sind in diesen Sonderfällen Absicht und kein Fehler.

Die Datei `lll.cfg` ist die mitgelieferte Beispiel- und Arbeitskonfiguration. Der Python-Code enthält zusätzlich interne Fallback-Defaults, im Alltag ist aber `lll.cfg` die maßgebliche Benutzerkonfiguration.

---

## Inhalt

- [Funktionsweise](#funktionsweise)
- [Voraussetzungen](#voraussetzungen)
- [Einstieg: Installation, Updates und Migration](#einstieg-installation-updates-und-migration)
  - [Option 1: Neuinstallation auf main](#option-1-neuinstallation-auf-main)
  - [Option 2: Bestehende Installation bereits auf main](#option-2-bestehende-installation-bereits-auf-main)
  - [Option 3: Altinstallationen und Migration von früheren Branches](#option-3-altinstallationen-und-migration-von-früheren-branches)
- [Pfade, Symlinks, Config-Backups und Moonraker](#pfade-symlinks-config-backups-und-moonraker)
  - [Standard-Pfade und Umgebungsvariablen](#standard-pfade-und-umgebungsvariablen)
  - [Symlinks in klippy/extras](#symlinks-in-klippyextras)
  - [Config-Backups und automatische Migration](#config-backups-und-automatische-migration)
  - [Moonraker-Integration und Log-Rollover](#moonraker-integration-und-log-rollover)
- [Konfiguration](#konfiguration)
  - [Werte für die Ersteinrichtung](#werte-für-die-ersteinrichtung)
  - [Vorkonfigurierte Werte in lll.cfg und Python-Defaults](#vorkonfigurierte-werte-in-lllcfg-und-python-defaults)
  - [Optional: Druckkopfsensor für Laden und Entladen](#optional-druckkopfsensor-für-laden-und-entladen)
  - [Optional: MCU-lokaler HALL2-Stopp](#optional-mcu-lokaler-hall2-stopp)
  - [Mehrere Buffer (Multi-Buffer)](#mehrere-buffer-multi-buffer)
  - [High-Flow-Regelung und Debug-Schalter](#high-flow-regelung-und-debug-schalter)
- [Bedienung, Taster, Makros und G-Code-Befehle](#bedienung-taster-makros-und-g-code-befehle)
  - [Normale Bedienung](#normale-bedienung)
  - [Hardware-Taster (Buttons)](#hardware-taster-buttons)
  - [Mitgelieferte Makros in lll_macros.cfg](#mitgelieferte-makros-in-lll_macroscfg)
  - [G-Code-Befehle des Plugins](#g-code-befehle-des-plugins)
  - [Laufzeit-Tuning mit BUFFER_SET](#laufzeit-tuning-mit-buffer_set)
- [Diagnose, Status und Logs](#diagnose-status-und-logs)
  - [Schneller Gesundheitscheck](#schneller-gesundheitscheck)
  - [Konsolen-Sensormeldungen umschalten](#konsolen-sensormeldungen-umschalten)
  - [HALL3-Diagnose und Nachförder-Semantik](#hall3-diagnose-und-nachförder-semantik)
  - [Status-Felder für Makros](#status-felder-für-makros)
  - [Debug-Logs und Baseline-Logdatei](#debug-logs-und-baseline-logdatei)
- [Fehlerfälle und Troubleshooting](#fehlerfälle-und-troubleshooting)
  - [Plugin startet nicht wegen motion_queuing](#plugin-startet-nicht-wegen-motion_queuing)
  - [JAM-Fehlerfälle und Wiederherstellung](#jam-fehlerfälle-und-wiederherstellung)
  - [HALL1-Überfüllung und 30-Sekunden-Pause beim Laden](#hall1-überfüllung-und-30-sekunden-pause-beim-laden)
  - [Filament-Runout am Buffer-Eingang](#filament-runout-am-buffer-eingang)
  - [Druckkopfsensor-Fehler und Distanzmodus](#druckkopfsensor-fehler-und-distanzmodus)
  - [Weitere typische Probleme](#weitere-typische-probleme)
- [6-Module-Architektur in klipper_extras](#6-module-architektur-in-klipper_extras)
- [Tests, Werkzeuge und bekannte Grenzen](#tests-werkzeuge-und-bekannte-grenzen)
  - [Unit- und Integrationstests mit pytest](#unit--und-integrationstests-mit-pytest)
  - [Werkzeuge und Verifikations-Skripte in tools](#werkzeuge-und-verifikations-skripte-in-tools)
  - [Serientests mit buffer_baseline_suite.py](#serientests-mit-buffer_baseline_suitepy)
  - [Bekannte Grenzen](#bekannte-grenzen)
- [Firmware flashen](#firmware-flashen)
- [Danksagungen](#danksagungen)
- [Lizenz](#lizenz)

---

## Funktionsweise

Der Mellow LLL Plus Buffer meldet seinen mechanischen Füllstand über drei Hall-Sensoren sowie einen Filamentsensor am Eingang:

| Signal | Config-Pin (`lll.cfg`) | Bedeutung | Reaktion |
|---|---|---|---|
| `HALL3` | `hall_empty_pin` | Buffer ist leer / Arm weit unten | Darf nachfördern, sobald echte Extrusion vorliegt |
| Zwischenzone | kein Hall aktiv | Buffer steht im Arbeitsbereich | Hält oder fördert proportional zum Extruderverbrauch |
| `HALL2` | `hall_full_pin` | Buffer ist voll | Stoppt das Nachfördern |
| `HALL1` | `hall_overflow_pin` | Buffer ist überfüllt / kritischer Anschlag | Sicherheits-Stopp bzw. `OVERFLOW`-Lockout |
| Entrance | `entrance_pin` | Filament am Buffer-Eingang | Erkennt Einlegen (Initial-Grip) und Filamentende (Runout) |

Im Standardbetrieb (`use_flush_callback_bang_bang: True`) arbeitet das Plugin nicht als simples „An/Aus“:

1. Der Extruder zieht Filament ins Hotend.
2. `ExtruderVelocityTracker` beobachtet den tatsächlichen Filamentverbrauch (bevorzugt über Klippers MCU-Positionshistorie `find_past_position`).
3. `FeedSpeedController` berechnet die passende Nachfördergeschwindigkeit aus Sensorzone, linearer Extrudergeschwindigkeit und Volumenstrom (`mm³/s`).
4. Der Buffer schiebt im Flush-Callback (`motion_queuing.register_flush_callback(..., can_add_trapq=True)`) auf seiner eigenen Trapq nach — parallel zum Druckkopf, ohne `SYNC_EXTRUDER_MOTION` oder `MANUAL_STEPPER MOVE`.
5. `HALL2` und `HALL1` begrenzen und sichern das System mechanisch ab.

### Was das Plugin nicht machen soll

- Es soll den Druckkopf während des normalen Drucks nicht absichtlich anhalten.
- Es ist keine zweite XYZ-Kinematik und kein MMU-Controller.
- Es ersetzt weder saubere mechanische Kalibrierung noch einen echten Filament-Encoder oder Hardware-Stall-Detection.

---

## Voraussetzungen

Du benötigst:

- **Aktuelles offizielles Mainline-Klipper** (`Klipper3d/klipper`) mit dem internen Modul `motion_queuing` (`klippy/extras/motion_queuing.py` inklusive `register_flush_callback(..., can_add_trapq=True)`).
  - Die Tests laufen auf **Mainline-Klipper**. Prüfe bei Hersteller-Forks, RatOS und Kalico die tatsächlich installierte API. Fehlt das Modul, startet die Extension nicht. Siehe [Fehlerdiagnose](#plugin-startet-nicht-wegen-motion_queuing).
  - `./install.sh` prüft `motion_queuing.py` automatisch vor der Installation und warnt bei inkompatiblen Ständen.
  - Schneller Check per SSH auf dem Drucker-Host:
    ```bash
    ls ~/klipper/klippy/extras/motion_queuing.py
    grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
    git -C ~/klipper log -1 --oneline
    ```
- Einen funktionierenden `[mcu LLL_PLUS]`-Eintrag (USB-Verbindung zum Buffer-Board) sowie angeschlossenen Stepper, Hall-Sensoren, Eingangssensor und Taster.
- In `printer.cfg` (oder eingebundenen Dateien) mindestens:
  - `[pause_resume]` (für `PAUSE` bei `JAM` oder `runout_pause: True`)
  - `[respond]` (für `M118`-Meldungen der Lade- und Entladeabläufe)
  - `[extruder]` mit ausreichend großem `max_extrude_only_distance`:

```ini
[extruder]
max_extrude_only_distance: 400
```

Warum mindestens `400`? In der Standardkonfiguration beträgt `load_slow_distance` `100 mm`, während `UNLOAD_FILAMENT` im synchronen Rückzug standardmäßig `unload_sync_distance: 400` am Stück zurückzieht. `max_extrude_only_distance` muss mindestens so groß sein wie der längste dieser Wege.

---

## Einstieg: Installation, Updates und Migration

Wähle den Pfad, der zu deinem aktuellen Stand passt. Führe Installation, Updates und Migration immer bei **stillstehendem Drucker** (kein laufender Druck) aus.

### Option 1: Neuinstallation auf `main`

1. **Drucker-Klon anlegen** (Git ab 2.35). Git lädt die benötigten Dateien von `main` und lässt Tests, Dokumentation und Entwicklungswerkzeuge aus.
   ```bash
   cd ~
   git clone --filter=blob:none --no-checkout --single-branch --branch main https://github.com/Avatarsia/BufferPLUS-klipper.git &&
   cd BufferPLUS-klipper &&
   git show HEAD:tools/printer.sparse | git sparse-checkout set --no-cone --stdin &&
   git checkout main
   ```
2. **Interaktiven Installer starten:**
   ```bash
   ./install.sh
   ```
   Der Installer prüft zunächst Klippers `motion_queuing`-Kompatibilität und richtet nach Auswahl (einzeln oder alle fehlenden Schritte auf einmal) idempotent ein:
   - Symlinks für `buffer_feeder.py` und die privaten Sub-Module nach `~/klipper/klippy/extras/`
   - Kopie von `lll.cfg` nach `~/printer_data/config/lll.cfg` (editierbar in Mainsail/Fluidd)
   - Symlink von `~/printer_data/config/lll_macros.cfg` auf die Makrodatei im Repository
   - `[include lll.cfg]` in `~/printer_data/config/printer.cfg` (sicher **vor** einem vorhandenen `SAVE_CONFIG`-Block)
   - optional Einrichtung von `buffer_feeder` im Moonraker Update Manager. Starte Moonraker einmal neu, wenn das Skript die Konfiguration geändert hat.
   - optionalen Klipper-Neustart (`sudo systemctl restart klipper`)
3. **Serial-ID und Pins in `~/printer_data/config/lll.cfg` anpassen** (`serial:` unter `[mcu LLL_PLUS]`). Starte Klipper nach dem Speichern neu, auch wenn der Installer den Dienst bereits neu gestartet hat.
   ```bash
   sudo systemctl restart klipper
   ```
4. **Funktionsprüfung in der Klipper-Konsole:**
   ```gcode
   BUFFER_STATE_DUMP BUFFER=mellow
   ```
   Vor dem ersten `LOAD_FILAMENT` (ohne Druckkopfsensor) `load_fast_distance` per `MEASURE_LOAD_START` ermitteln (siehe [Werte für die Ersteinrichtung](#werte-für-die-ersteinrichtung)).

### Option 2: Bestehende Installation bereits auf `main`

Prüfe bei Bedarf, ob dein Klon auf `main` steht:

```bash
cd ~/BufferPLUS-klipper
git branch --show-current
```

**Reguläre Updates** — Wenn `buffer_feeder` in der Update-Liste steht und die Makrodatei verlinkt ist, wähle den Eintrag im Leerlauf in Mainsail oder Fluidd aus. Moonraker aktualisiert den Git-Klon auf `main` und startet die zugehörige Klipper-Instanz neu. Plugin und Makros laden über ihre Verknüpfungen den neuen Stand. Deine Hardwarewerte bleiben in `lll.cfg`.

**Einmalige Einrichtung** — Wenn im Klon noch `README.md` oder `tests/` liegen, der Moonraker-Eintrag fehlt oder die Makros noch nicht verlinkt sind, führe auf `main` im Leerlauf einmal diese Befehle aus. Das gilt auch, wenn du den neuen Stand schon über Moonraker geladen hast.

```bash
cd ~/BufferPLUS-klipper
./update.sh
```

**Was auf dem Drucker bleibt** — Ab Git 2.35 begrenzen die Skripte einen sauberen `main`-Klon auf die Dateien in [tools/printer.sparse](tools/printer.sparse). Dazu gehören Plugin, Konfiguration, Makros, Installations- und Update-Helfer, Lizenz und Git-Steuerdateien. Der erste Umstieg kann noch Entwicklungsdateien laden. Danach übernimmt Moonraker die Git-Filter. Git behält die Historie und bereits geladene Daten in `.git`. Bei älterem Git bleibt der bisherige Klon erhalten.

**Starte das Update im Leerlauf.** Für BufferPLUS genügt in `printer.cfg` weiterhin `[include lll.cfg]`. Die neue `lll.cfg` lädt die Makros einmal über `[include lll_macros.cfg]`. Pins, Förderwege und Diagnose stellst du in deiner lokalen `lll.cfg` ein. Änderungen an der verlinkten Makrodatei verändern den Git-Klon und blockieren das nächste Update.

`./update.sh` prüft auf ein sauberes Arbeitsverzeichnis, holt `origin/main` per Fast-Forward, startet sich bei einer Änderung an `update.sh` selbst neu, migriert bekannte alte Config-Vorlagen/Standard-Makros sowie den Moonraker-Eintrag (mit Backups), aktualisiert alle Extension-Symlinks, rollt `klippy.log` über Moonraker (abschaltbar) und startet Klipper neu.

Wenn das Skript `moonraker.conf` geändert hat, starte Moonraker einmal über die Oberfläche oder mit `sudo systemctl restart moonraker` neu. Aktualisiere die Update-Liste und prüfe, ob `buffer_feeder` erscheint.

Für Reparaturen und Migrationen bleibt `./update.sh` verfügbar. Moonraker führt bei einem Git-Update kein Shell-Skript aus. Meldet Klipper eine fehlende `lll_macros.cfg`, stellt das Skript die Verknüpfung wieder her. Eigene Makros, die in `lll.cfg` verblieben sind, pflegst du weiterhin selbst.

### Option 3: Altinstallationen und Migration von früheren Branches

> **Wichtig:** Alle früheren Remote-Branches wurden entfernt. Führe auf einem alten Branch **KEIN** `git pull` aus — dieser schlägt fehl, weil der alte Remote-Branch nicht mehr existiert.

#### 1. Vorher prüfen und eigene Konfiguration sichern

Stelle sicher, dass der Drucker steht, sichere deine `~/printer_data/config/lll.cfg` (und ggf. `moonraker.conf`) und prüfe den Zustand deines Klons:

```bash
cd ~/BufferPLUS-klipper
git branch --show-current
git status -sb
```

Nur wenn `git status -sb` **keine** lokalen Änderungen (weder modifizierte, gestagte noch ungetrackte Dateien) zeigt und du auf einem bekannten früheren Branch bist (`refactor/cleanup-all-phases`, `refactor/reduce-codebase-50pct`, `fix/auto-chunk-throughput` oder `fix/pr60-watchdog`), führe den einmaligen Migrationsbefehl aus:

#### 2. Einmalige Migration auf `main` (auch für `--single-branch`-Klone)

```bash
cd ~/BufferPLUS-klipper
git fetch --no-tags --refmap= origin refs/heads/main:refs/remotes/origin/main && git merge --ff-only --no-overwrite-ignore refs/remotes/origin/main && ./update.sh
```

#### 3. Was `update.sh` dabei genau macht

So stellt das neue `update.sh` den Klon auf `main` um.

1. **Branch- und Clean-Prüfung:** Akzeptiert ausschließlich `main` sowie die vier bekannten früheren Branches (`refactor/cleanup-all-phases`, `refactor/reduce-codebase-50pct`, `fix/auto-chunk-throughput`, `fix/pr60-watchdog`). Ein Detached HEAD, ein unbekannter Branch oder lokale/ungetrackte Dateien führen zum sofortigen Abbruch.
2. **Explizites Fetch auf `origin/main`:** Holt `refs/heads/main` direkt nach `refs/remotes/origin/main` (funktioniert auch bei `--single-branch`-Klonen).
3. **Historienprüfung (`--is-ancestor`):** Prüft, dass weder der aktuelle Branch noch ein eventuell vorhandener lokaler `main` eigene Commits außerhalb von `origin/main` enthält.
4. **Wechsel auf `main`:** Existiert lokal bereits `main`, wechselt das Skript per `git checkout --no-overwrite-ignore main` und aktualisiert per `git merge --ff-only --no-overwrite-ignore refs/remotes/origin/main`. Existiert lokal noch kein `main`, legt es ihn aus `refs/remotes/origin/main` an.
5. **Refspec und Upstream-Tracking reparieren:** Bei einem `--single-branch`-Klon eines alten Branches stellt `git remote set-branches origin main` den Fetch-Refspec auf `main` um; ansonsten wird `main` ergänzt, falls noch nicht abgedeckt. Anschließend wird `origin/main` als Upstream für `main` gesetzt (`git branch --set-upstream-to=origin/main main`), damit künftige `git fetch`/`git pull`-Aufrufe sauber laufen.
6. **Selbst-Neustart bei Skript-Update:** Hat sich `update.sh` selbst geändert, startet es die neue Version automatisch per `exec bash` neu, bevor Konfiguration, Symlinks und Dienst-Neustart angefasst werden.
7. **Config-Migration, Symlinks, Log-Rollover und Klipper-Neustart:** Prüft `klippy/extras/` auf Konflikte, ruft `python3 tools/migrate_update_config.py` auf, aktualisiert die Symlinks, rollt `klippy.log` und startet Klipper neu.

Prüfe danach kurz den Branch:

```bash
git branch --show-current
# Erwartete Ausgabe: main
```

Wurde `moonraker.conf` geändert, starte Moonraker einmal neu. Für weitere Updates wählst du `buffer_feeder` in Mainsail oder Fluidd.

#### 4. Abbruchverhalten bei abweichendem oder unsauberem Stand

`update.sh` bricht in folgenden Fällen vor dem Klipper-Neustart ab.

- lokale Änderungen im Repo (modifizierte, gestagte oder ungetrackte Dateien)
- Detached HEAD oder ein unbekannter Branch-Name
- lokale Commits auf dem aktuellen Branch oder auf lokalem `main`, die nicht in `origin/main` enthalten sind
- nicht erreichbarer Remote `origin`
- eine fremde Datei oder ein fremder Symlink unter einem der Modulnamen in `~/klipper/klippy/extras/`
- eine fremde Datei oder ein fremder Symlink unter `lll_macros.cfg`, wenn die Verknüpfung benötigt wird
- ein Fehler beim Prüfen oder Sichern von `lll.cfg` oder `moonraker.conf`

**Prüfe nach einem Abbruch den erreichten Stand.** Git kann bereits auf `main` stehen. Die Config-Dateien werden einzeln aktualisiert. Scheitert die Änderung an `moonraker.conf`, kann `lll.cfg` schon aktualisiert sein. Vergleiche die Dateien mit ihren `*.bak.*`-Sicherungen, behebe die Ursache und starte `./update.sh` erneut.

**Wichtig:** Verwende bei einem solchen Abbruch **keine destruktiven Git-Befehle** (kein `git reset --hard`, kein `git clean`, kein gewaltsames Überschreiben). Prüfe stattdessen in Ruhe mit `git status -sb`, `git diff` und `git log --oneline -n 5`, was lokal geändert wurde, sichere deine `~/printer_data/config/lll.cfg` sowie eventuelle eigene Dateien, und klone das Repository bei Bedarf sauber neu auf `main` (Option 1), um deine gesicherten Pins und Kalibrierwerte zu übernehmen.

---

## Pfade, Symlinks, Config-Backups und Moonraker

### Standard-Pfade und Umgebungsvariablen

Sowohl `install.sh` als auch `update.sh` lassen sich bei abweichenden Verzeichnissen oder Service-Namen über Umgebungsvariablen steuern:

| Variable | Standardwert | Genutzt von | Zweck |
|---|---|---|---|
| `KLIPPER_DIR` | `~/klipper` | `install.sh`, `update.sh` | Klipper-Installationsverzeichnis (`klippy/extras/`) |
| `PRINTER_CFG_DIR` | `~/printer_data/config` | `install.sh`, `update.sh` | Zielverzeichnis für `lll.cfg` und `printer.cfg` |
| `MOONRAKER_CONF` | `${PRINTER_CFG_DIR}/moonraker.conf` | `install.sh`, `update.sh` | Pfad zur `moonraker.conf` (auch für ausgelagerte Dateien) |
| `ENABLE_MOONRAKER_UPDATER` | `1` | `update.sh` | Mit `0` bleibt die Moonraker-Konfiguration unverändert. |
| `KLIPPER_SERVICE` | `klipper` | `install.sh`, `update.sh` | systemd-Servicename für den Neustart |
| `MOONRAKER_URL` | `http://127.0.0.1:7125` | `update.sh` | Basis-URL für das `klippy.log`-Rollover |
| `ROLLOVER_KLIPPY_LOG` | `1` | `update.sh` | `1` = `klippy.log` vor Neustart rollen, `0` = überspringen |
| `ENABLE_SPARSE_CHECKOUT` | `1` | `install.sh`, `update.sh` | `0` lässt die bestehende Git-Dateiauswahl und Download-Filter unverändert. |

Beispiele:

```bash
ROLLOVER_KLIPPY_LOG=0 ./update.sh
MOONRAKER_URL=http://127.0.0.1:7125 MOONRAKER_CONF=~/printer_data/config/moonraker.conf ./update.sh
ENABLE_SPARSE_CHECKOUT=0 ./update.sh
```

### Symlinks in `klippy/extras`

- `install.sh` und `update.sh` verlinken `klipper_extras/buffer_feeder.py` sowie alle Sidecar-Module (`_buffer_config.py`, `_buffer_motion.py`, `_buffer_sensors.py`, `_buffer_workflows.py`) flach als Symlinks in `${KLIPPER_DIR}/klippy/extras/`.
- `klipper_extras/__init__.py` wird **bewusst nicht** verlinkt, weil Klipper bereits sein eigenes `klippy/extras/__init__.py` besitzt.
- Beide Skripte entfernen verwaiste Symlinks, die in das `klipper_extras/`-Verzeichnis dieses Klons zeigen. Prüfe vor dem Bestätigen, ob der Installer bestehende Modulverknüpfungen auf einen anderen Klon ersetzen würde.
- **Konfliktschutz:** Existiert in `klippy/extras/` bereits eine reguläre Datei unter einem Modulnamen, legt der interaktive Installer `./install.sh` ein Backup (`<datei>.bak`) an und ersetzt sie durch den Symlink. Das nicht-interaktive `./update.sh` bricht bei einer fremden Datei oder einem fremden Symlink mit Fehler ab, ohne etwas zu überschreiben.
- **Direktes Laden neben dem Symlink-Ziel:** `buffer_feeder.py` löst beim Import über `os.path.realpath(__file__)` automatisch das reale Repo-Verzeichnis als Paketpfad auf. Dadurch findet Klipper auch nach einem reinen Git-Update über Moonraker alle privaten Sidecar-Module, ohne dass `install.sh` erneut laufen oder ein `install_script` eingetragen sein muss.

### Config-Backups und automatische Migration

- **`lll.cfg` als bearbeitbare Kopie:** `lll.cfg` wird nach `~/printer_data/config/lll.cfg` **kopiert** (kein Symlink), damit Mainsail und Fluidd die Datei direkt bearbeiten können. Findet `install.sh` noch einen alten Symlink, schlägt es vor, ihn (nach Backup `lll.cfg.bak.<Zeitstempel>`) durch eine Kopie zu ersetzen.
- **Interaktiver Abgleich (`install.sh`):** Weicht deine lokale `lll.cfg` von der Repo-Vorlage ab, zeigt `install.sh` ein `diff -u` (gekürzt auf 60 Zeilen) und lässt dich wählen: lokale Datei behalten (`k`, Standard — auch im Alles-auf-einmal-Modus) oder Repo-Vorlage übernehmen (`r`, mit vorherigem Backup `lll.cfg.bak.<YYYYMMDD-HHMMSS>`).
- **Sicherer Include in `printer.cfg` (`install.sh`):** Vor dem Einfügen von `[include lll.cfg]` legt `install.sh` ein Backup `printer.cfg.bak.<YYYYMMDD-HHMMSS>` an. Ist in `printer.cfg` ein `#*# <------ SAVE_CONFIG ----->`-Block vorhanden, wird `[include lll.cfg]` **davor** eingefügt, damit ein späteres `SAVE_CONFIG` den Include-Eintrag nicht überschreibt. `[pause_resume]` wird geprüft, aber nicht automatisch eingefügt, weil es häufig in einer anderen eingebundenen Makro-Datei steht.
- **Konservative Config-Migration (`update.sh` -> `tools/migrate_update_config.py`):**
  - Benutzer-INI-Dateien werden **niemals** durch einen INI-Parser neu serialisiert; Kommentare, Formatierung, Pins und Kalibrierwerte bleiben exakt erhalten.
  - Fehlt `~/printer_data/config/lll.cfg`, wird die aktuelle Vorlage kopiert.
  - Entspricht `lll.cfg` exakt einer bekannten unveränderten älteren Repo-Vorlage (und ist kein Symlink), legt das Skript ein Backup (`lll.cfg.bak.*`) im selben Ordner an und ersetzt sie atomar durch die aktuelle Vorlage.
  - Bei eigenen Hardwarewerten und einem unveränderten Standard-Makroblock am Dateiende sichert das Skript `lll.cfg` und ersetzt nur diesen Block durch `[include lll_macros.cfg]`. Deine Einstellungen bleiben erhalten. Künftige Updates liefern die Makros über den Symlink und stellen ihn bei Bedarf wieder her.
  - Bei eigenen Makros, geänderten Makrovariablen oder zusätzlichen Abschnitten am Dateiende bleiben die Makros in `lll.cfg`. Das Skript kann nach einem Backup weiterhin bekannte unveränderte `gcode:`-Blöcke von `LOAD_FILAMENT` und `BUFFER_BASELINE_RUN` erneuern, sofern alle benötigten `variable_*`-Einträge vorhanden sind. Eigener Code und Variablenwerte bleiben erhalten. Vergleiche deine Makros vor einer manuellen Umstellung mit `lll_macros.cfg`.
  - Die Skripte sichern `moonraker.conf` vor Änderungen und ergänzen fehlende Abschnitte oder Optionen für `buffer_feeder`. Sie prüfen Includes auf Konflikte. Falls ein ausgelagerter Eintrag angepasst werden muss, ändere ihn direkt in der eingebundenen Datei. Lege keinen zweiten Eintrag an.

### Moonraker-Integration und Log-Rollover

Prüfe für die manuelle Einrichtung `~/printer_data/config/moonraker.conf` einschließlich der Includes. Jeder Abschnitt darf nur einmal vorhanden sein. Verwende den tatsächlichen Pfad zu deinem Klon.

```ini
[update_manager]

[update_manager buffer_feeder]
type: git_repo
path: ~/BufferPLUS-klipper
origin: https://github.com/Avatarsia/BufferPLUS-klipper.git
primary_branch: main
managed_services: klipper
```

Nach einer Änderung an `moonraker.conf` Moonraker neu starten (`sudo systemctl restart moonraker`). Auch bei mehreren Druckern bleibt `managed_services: klipper` stehen. [Moonraker](https://moonraker.readthedocs.io/en/latest/configuration/#git-repo-configuration) ermittelt den passenden Dienstnamen. Die Option `install_script` führt `update.sh` nicht aus.

Vor dem Klipper-Neustart sendet `update.sh` standardmäßig einen `POST`-Aufruf an `${MOONRAKER_URL}/server/logs/rollover` (`{"application":"klipper"}`), damit nach dem Update ein frisches `klippy.log` beginnt. Ist `curl` nicht vorhanden oder Moonraker nicht erreichbar, wird der Schritt ohne Fehler übersprungen; mit `ROLLOVER_KLIPPY_LOG=0 ./update.sh` lässt er sich gezielt deaktivieren.

---

## Konfiguration

### Werte für die Ersteinrichtung

Diese vier Parameter hängen direkt von deiner Mechanik und Bowden-Länge ab und sollten für jeden Drucker geprüft werden:

| Parameter | Section | Bedeutung |
|---|---|---|
| `rotation_distance` | `[buffer_feeder mellow]` | Förderstrecke je Motorumdrehung (in `lll.cfg`: `18.86` bei `gear_ratio: 50:17`, `microsteps: 16`) |
| `load_fast_distance` | `[buffer_feeder mellow]` | Schnelllade-Strecke vom Buffer bis kurz vor den Toolhead (Python-Default: `1000.0 mm`) |
| `load_slow_distance` | `[buffer_feeder mellow]` | Synchroner langsamer Einzug durch Heatbreak/Hotend (in `lll.cfg`: `100 mm`, Python-Default: `180 mm`) |
| `unload_sync_distance` | `[buffer_feeder mellow]` | Synchroner Extruder-Rückzug beim Entladen (Python-Default: `400.0 mm`) |

**Kalibrierung von `load_fast_distance` ohne Druckkopfsensor:**

1. `MEASURE_LOAD_START BUFFER=mellow` in der Konsole ausführen.
2. **Feed-Taster** am Buffer einmal kurz drücken -> Feeder startet mit `manual_speed`.
3. Sobald das Filament kurz vor dem Extruder/Hotend ankommt, **Feed-Taster** erneut kurz drücken (oder `MEASURE_LOAD_STOP BUFFER=mellow` ausführen).
4. Die angezeigte Distanz minus ca. `10–20 mm` Sicherheitsreserve in `lll.cfg` als `load_fast_distance` eintragen. Bleibt `load_fast_distance` auf dem Default `1000 mm`, gibt `LOAD_FILAMENT` vor dem Laden eine Warnung aus.

### Vorkonfigurierte Werte in `lll.cfg` und Python-Defaults

Die mitgelieferte `lll.cfg` ist bereits auf das Mellow LLL Plus Board (STM32F072 + TMC2208) und den `motion_queuing`-Druckpfad abgestimmt:

| Parameter | Wert in `lll.cfg` | Python-Fallback (`_buffer_config.py`) | Bedeutung |
|---|---:|---:|---|
| `feed_speed` | `32` | `30.0` | Obere Nachfördergeschwindigkeit im `AUTO`-Betrieb (`mm/s`) |
| `min_feed_floor` | `10.0` | `15.0` | Niedrigerer `HALL3`-Mindestwert, damit mittlere/hohe Flows früher dynamisch regeln |
| `lead_time` | `0.12` | `0.3` | Zeitlicher Vorlauf geplanter Buffer-Moves (`s`) |
| `use_flush_callback_bang_bang` | `True` | `False` | Moderner Flush-Callback-Druckpfad über `motion_queuing` |
| `flush_callback_chunk_mm` | `45.0` | `15.0` | Konfigurierte Chunk-Größe für den Flush-Callback-Pfad (`mm`) |
| `interrupt_chunk_mm` | `3` | `9.0` | Kleine Sicherheits-Teilstücke für schnelles Stoppen bei `HALL2`/`HALL1` (`mm`) |
| `idle_anchor_mode` | `silent` | `move` | Keine periodischen 0,05-mm-Watchdog-Anker im Leerlauf |
| `idle_motor_disable` | `True` | `False` | Schaltet den Buffer-Motor im bekannten Standby automatisch ab |
| `grip_duration` | `5` | `10.0` | Dauer des Initial-Grips beim Einlegen (`s` bei `grip_speed`, Default `55 mm/s`) |
| `load_slow_distance` | `100` | `180.0` | Synchroner Einzug ins Hotend (`mm`) |
| `max_feed_time` | `180` | `60.0` | Sicherheits-Zeitlimit für Dauerlauf/Suchläufe (`s`) |
| `max_feed_distance` | `4000` | `3000.0` | Sicherheits-Distanzlimit (`mm`) |
| `jam_supply_dwell_time` | `240` | `120.0` | Verweilzeit auf `HALL3` im aktiven Druck bis `JAM SUPPLY` (`s`) |
| `buffer_debug_metrics` | `True` | `False` | 1-Hz-Messwert-Logging ins `klippy.log` (für ruhigen Dauerbetrieb auf `False` stellen) |
| `buffer_sensor_messages` | `False` | `False` | Unterdrückt normale HALL/Entrance-Wechsel in der Konsole |

Wichtige weitere Python-Defaults (gelten automatisch, solange sie nicht in `lll.cfg` überschrieben werden):

| Parameter | Python-Default | Bedeutung |
|---|---:|---|
| `strict_print_start_guard` | `True` | Blockiert `AUTO`-Streaming zu Druckbeginn bis echte Extrusion erkannt wird |
| `high_flow_mm3s_threshold` | `24.0` | Volumenstrom-Schwelle für High-Flow-Carry in der Zwischenzone (`mm³/s`) |
| `feed_speed_gain` | `1.10` | Proportionalfaktor in der Zwischenzone (`>= 1.0`) |
| `hall3_demand_gain` | `1.5` | Verstärkungsfaktor bei aktivem `HALL3` und echter Extrusion (`>= 1.0`) |
| `feed_hysteresis_stop_factor` | `0.7` | Stopp-Hysterese relativ zu `min_feed_floor` (`0.1..1.0`) |
| `hall_debounce_ms` | `50` | Entprellzeit für Hall- und Entrance-Sensoren (`ms`; Buttons fest `10 ms`) |
| `hall1_persist_timeout` | `2.0` | Eskalationszeit für alleiniges `HALL1` im `AUTO`-Modus (`s`) |
| `jam_clog_dwell_time` / `jam_clog_extrude_min` | `60.0` / `30.0` | Schwellen für `JAM CLOG` (`s` auf `HALL2` / `mm` Extrusion) |
| `park_full_on_print_end` / `park_full_max_mm` | `True` / `150.0` | Einmaliges Nachfüllen auf `HALL2` nach Druckende (`complete`/`cancelled`) |
| `auto_engage_on_boot` / `auto_engage_on_print_start` | `True` / `True` | Automatisches Aktivieren von `AUTO` bei Start/Druckstart |
| `feed_on_manual_extrusion` | `True` | `AUTO` fördert auch bei manueller Extrusion außerhalb eines Drucks |
| `min_temp` | `180.0` | Mindesttemperatur für Lade-/Entladeabläufe (`°C`, zusätzlich zu Klippers `min_extrude_temp`) |

### Optional: Druckkopfsensor für Laden und Entladen

Ein Klipper-Schaltsensor (`[filament_switch_sensor ...]`) kurz vor den Extruderzahnrädern kann die Umschaltung beim Laden und Entladen präzise steuern. Aktivierung in `[buffer_feeder mellow]`:

```ini
load_endstop_sensor: filament_switch_sensor toolhead
load_fast_distance: 1000
load_sensor_to_extruder: 10
```

Voraussetzungen und Regeln:

- `[filament_switch_sensor toolhead]` muss einmal in `printer.cfg` oder einer eingebundenen Datei mit passendem `switch_pin` existieren. Kein Motion-Sensor; der Pin wird nicht noch einmal im Buffer definiert.
- Ohne `load_endstop_sensor` bleibt der distanzbasierte Lade-/Entladeablauf aktiv. Ist `load_endstop_sensor` gesetzt, aber fehlerhaft oder fehlt die Section, bricht Klipper beim Start mit einer klaren Fehlermeldung ab — es gibt keinen stillen Fallback auf distanzbasiertes Laden.
- Ein `insert_gcode` dieses Sensors darf keinen zweiten Ladeablauf starten. Während des Sensor-Workflows bleibt die Sensorauswertung aktiv, während automatische Insert-/Runout-Aktionen temporär unterdrückt (`min_event_systime = NEVER`) und nach Erfolg oder Fehler wiederhergestellt werden.

Ablauf mit Druckkopfsensor:

- **`LOAD_FILAMENT`:** Fördert schnell (Chunks begrenzt auf `min(3, interrupt_chunk_mm, max_move_chunk_mm)` mm) bis zur Sensormeldung, zieht eventuellen nominalen Nachlauf ab und schiebt den Rest von `load_sensor_to_extruder` (Default `10 mm`) langsam nach. Anschließend laden Buffer und Extruder synchron um `load_slow_distance` bei `load_slow_speed` (ohne vorherige `HALL2`-Staging-Phase). Ist der Sensor zu Beginn bereits belegt, werden Schnellladen und Offset-Vorschub übersprungen.
  - Eine frühere Auslösung beendet das Schnellladen sauber; ohne Auslösung bricht die Suche spätestens bei **110 %** von `load_fast_distance` (oder bei `max_feed_time`) ab. Der Low-Level-Befehl `BUFFER_LOAD_PHASE1` behält sein Prüf-Fenster von **90..110 %** (überschreibbar per `DISTANCE`).
  - Löst `HALL1` während des Schnellladens bis zum Sensor aus, pausiert der Vorschub und fährt nach Freigabe mit der Reststrecke fort. Erst wenn `HALL1` ununterbrochen länger als **30 Sekunden** aktiv bleibt, wird abgebrochen (`max_feed_time` pausiert während dieser `HALL1`-Pausen; die 110-%-Distanzgrenze bleibt über alle Fortsetzungen erhalten). Nach Sensorankunft sowie bei `JAM`, `HALT` oder Sensorfehlern gelten sofortige Abbrüche.
- **`UNLOAD_FILAMENT`:** Überwacht den Sensor zwischen kurzen abgeschlossenen 1-mm-Zügen während Tip-Forming und synchronem Rückzug (im Recovery aus `JAM`/`OVERFLOW` entfallen die Tip-Cycles automatisch). Sobald der Sensor frei meldet, endet `SYNC` und der Buffer zieht das Filament allein bis zum freien Eingangssensor zurück. Ist der Sensor anfangs bereits frei, wird der synchrone Teil übersprungen. `SYNC_DIST` bzw. `unload_sync_distance` begrenzt die Suche und bricht mit Fehler ab, falls der Sensor nicht frei wird.

Hinweis zur Physik: Die Distanz wird aus geplanten Sollbewegungen berechnet (keine Schlupfmessung). Sensorlatenz, 10-ms-Polling und bereits geplante Steps verursachen leichten Nachlauf — der Sensor ist kein sofort stoppender Hardware-Homing-Endstop und muss vor einem mechanischen Anschlag sitzen.

### Optional: MCU-lokaler `HALL2`-Stopp

Für Setups, bei denen der Stopp an `HALL2` direkt auf der Buffer-MCU statt über den Host-Takt erfolgen soll, existiert der optionale Modus `AutoRefill`:

```ini
[buffer_feeder mellow]
use_flush_callback_bang_bang: True
auto_refill_mcu_stop: True
auto_refill_jam_surplus_mm: 15.0
```

- `auto_refill_mcu_stop: True` erfordert zwingend `use_flush_callback_bang_bang: True`, einen positiven Wert für `auto_refill_jam_surplus_mm` und dass `hall_full_pin` (`HALL2`) sowie der Buffer-Stepper auf **derselben MCU** liegen.
- Beim Nachfördern aus `HALL3` wird `HALL2` als MCU-lokaler Endstop scharfgeschaltet und die Bewegung in kontinuierliche 3-mm-Segmente unterteilt. Bei Auslösung stoppt die Buffer-MCU unmittelbar und der Host synchronisiert Position und Queue neu.
- Bleibt `HALL2` nach `jam_supply_dwell_time` frei, löst `JAM SUPPLY` erst aus, wenn der tatsächliche Förderüberschuss (gefördert minus extrudiert) mindestens `auto_refill_jam_surplus_mm` beträgt; bei zu kleiner Reserve wird stattdessen eine Konsolenmeldung ausgegeben (`HALL2 frei: zu wenig Foerderreserve`).

### Mehrere Buffer (Multi-Buffer)

Kurzübersicht für verschiedene Drucker-Setups:

| Dein Setup | Funktioniert das? | Wie? |
|---|---|---|
| **1 Druckkopf + 1 Buffer** | **Ja (Standard)** | Einfach `lll.cfg` nutzen. |
| **Mehrere Druckköpfe / Extruder + je 1 Buffer** (z. B. IDEX oder Toolchanger mit `extruder` und `extruder1`) | **Ja, direkt eingebaut** | Jeder `[buffer_feeder NAME]` bekommt sein eigenes `extruder:`. **Kein Happy Hare nötig.** |
| **1 Druckkopf (1 Extruder) + mehrere Buffer** (z. B. über Y-Splitter / 4-in-1-Hub in *einen* Druckkopf) | **Kein automatischer Farbwechsel** | Das Plugin ist kein MMU-Controller und **nicht** passiv (siehe unten). |

#### Häufige Frage: 1 Druckkopf mit mehreren Buffern (Happy Hare oder passiv?)

Mit diesem Klipper-Plugin arbeitet ein Buffer **nicht** passiv im Hintergrund:

- Jeder konfigurierte `[buffer_feeder]` überwacht aktiv seinen zugewiesenen Extruder.
- Standardmäßig geht jeder Buffer beim Start (`auto_engage_on_boot: True`) und bei Druckstart (`auto_engage_on_print_start: True`) in `AUTO` und überwacht auf `CLOG`/`JAM`.
- Hängen mehrere Buffer gleichzeitig im `AUTO`-Modus an demselben `extruder`, sieht auch ein geparkter Buffer jede Extrusion — er würde unnötig fördern oder (wenn er voll auf `HALL2` steht) nach 60 s und 30 mm Extrusion fälschlich einen `CLOG`-JAM melden und den Druck pausieren.

Drei saubere Wege für dieses Szenario:

1. **Automatische Farb-/Materialwechsel im Druck (`T0`, `T1`, …):** Dafür brauchst du ein MMU-System wie **Happy Hare** oder **AFC** (Happy Hare und `[buffer_feeder]` dürfen niemals gleichzeitig dieselben Stepper-Pins steuern).
2. **Manueller Spulenwechsel zwischen Drucken (z. B. über Splitter):** Mehrere `[buffer_feeder]`-Sections auf demselben `extruder` anlegen, aber `auto_engage_on_boot: False` und `auto_engage_on_print_start: False` setzen. Vor dem Druck immer nur den aktiven Buffer einschalten (`BUFFER_AUTO_ON BUFFER=<aktiv>`) und alle unbenutzten ausschalten (`BUFFER_AUTO_OFF BUFFER=<inaktiv>`).
3. **Rein passive, autonome Buffer** (z. B. vor einer MMU): Dafür ist die originale Standalone-Stock-Firmware von Mellow auf dem Buffer-Board gedacht, nicht diese Klipper-Extension.

#### Konfiguration für mehrere Extruder (1 Buffer pro Extruder)

Jede `[buffer_feeder NAME]`-Instanz kann mit `extruder:` einem eigenen Klipper-Extruder zugeordnet werden (Default: `extruder`):

```ini
[buffer_feeder mellow]
extruder: extruder
# Stepper-, Sensor-Pins und weitere Optionen für den ersten Buffer

[buffer_feeder mellow2]
extruder: extruder1
# Eigene Stepper-, Sensor-Pins und weitere Optionen für den zweiten Buffer
```

- Beide Extruder müssen in Klipper konfiguriert sein; unbekannte oder ungeeignete Objekte werden beim Connect abgelehnt.
- Jeder Buffer braucht eigene Pins und eine eigene TMC-Section (z. B. `[tmc2208 buffer_feeder mellow2]`); separate Boards erhalten eigene `[mcu ...]`-Namen und Serial-Adressen.
- Vervielfache nur die Hardware-Abschnitte. `[include lll_macros.cfg]` steht für alle Buffer gemeinsam nur einmal in `lll.cfg`.
- `AUTO`-Demand, Temperaturprüfung, `CLOG`-Erkennung und Runout-Nachlauf beziehen sich auf den jeweils zugeordneten Extruder; Druckstatus, Druckende und `PAUSE` gelten druckerweit.

```gcode
BUFFER_AUTO_ON BUFFER=mellow
BUFFER_AUTO_ON BUFFER=mellow2
BUFFER_STATE_DUMP BUFFER=mellow2

# Vor LOAD/UNLOAD den passenden Extruder aktivieren:
ACTIVATE_EXTRUDER EXTRUDER=extruder1
LOAD_FILAMENT BUFFER=mellow2
UNLOAD_FILAMENT BUFFER=mellow2
```

Hinweise bei mehreren Instanzen:

- Bei genau einer Buffer-Instanz registriert das Plugin alle Befehle zusätzlich ohne `BUFFER=` als Default. Sobald **mehrere** `[buffer_feeder ...]`-Instanzen existieren, benötigen direkte Plugin-Commands immer `BUFFER=<NAME>`.
- Die Makros `LOAD_FILAMENT`, `UNLOAD_FILAMENT`, `CLEAR_JAM` und `BUFFER_BASELINE_RUN` akzeptieren `BUFFER=` und verwenden ohne Angabe `mellow`.
- Workflows mit `G1 E` lehnen einen abweichenden aktiven Extruder vor dem Heizen und Fördern ab (es erfolgt kein automatischer Toolwechsel). Ein explizites `EXTRUDER=` gilt nur für den jeweiligen Befehl und ändert nicht die `AUTO`-Zuordnung.
- **Eigene Makros:** Der interne G-Code-State-Slot heißt `buffer_feeder_op_<Buffername>` (z. B. `buffer_feeder_op_mellow2`). Bevorzugt `BUFFER_SAVE_MACRO_STATE`, `BUFFER_RESTORE_MACRO_STATE` und `BUFFER_RESTORE_STATE` mit `BUFFER=<NAME>` nutzen.

### High-Flow-Regelung und Debug-Schalter

Oberhalb von `high_flow_mm3s_threshold` (Default `24.0 mm³/s`, Exit-Hysterese `1.0 mm³/s`) hält der Controller eine begonnene Nachförder-Episode in der Zwischenzone per High-Flow-Carry (`0.75 s` Grace) weiter proportional aktiv, auch wenn die lineare Extrudergeschwindigkeit noch unter `min_feed_floor` liegt.

Praktischer Hintergrund: `24 mm³/s` bei `1.75 mm` Filament entsprechen nur ca. `10 mm/s` linearer Extrudergeschwindigkeit. Deshalb ist `min_feed_floor` in `lll.cfg` auf `10.0` gesetzt, sodass der Buffer ab ca. `24–30 mm³/s` sauber aus dem festen `HALL3`-Minimum in die dynamische Nachführung übergeht.

| Debug-Parameter | Wirkung |
|---|---|
| `buffer_debug_events` | Schreibt Entscheidungs- und Sensor-Ereignisse (`buffer_event[...]`) ins `klippy.log` |
| `buffer_debug_metrics` | Schreibt 1-Hz-Telemetrie (`buffer_metrics: ...`) ins `klippy.log` |
| `buffer_sensor_messages` | Schaltet normale HALL1/2/3- und Entrance-Meldungen in der Konsole an/aus |

---

## Bedienung, Taster, Makros und G-Code-Befehle

### Normale Bedienung

- **Normaler Druck:** Filament steckt im Buffer. Nach Druckstart wartet das Plugin (dank `strict_print_start_guard: True`) auf echte Extruderbewegung und startet dann automatisch die parallele Nachförderung. Am Druckende (`complete`/`cancelled`) füllt `park_full_on_print_end: True` den Buffer einmalig bis `HALL2` auf, damit der Arm sauber geparkt steht.
- **Filament laden:** `LOAD_FILAMENT` (heizt bei Bedarf auf `AUTO_HEAT_TARGET` vor, schiebt bis kurz vor den Toolhead bzw. bis zum Druckkopfsensor, füllt im Distanzmodus den Buffer bis `HALL2` und zieht dann synchron ins Hotend ein).
- **Filament entladen:** `UNLOAD_FILAMENT` (heizt bei Bedarf vor, formt die Spitze, kühlt optional ab, zieht synchron über den Extruder zurück und fährt anschließend über den Buffer bis zum freien Eingangssensor zurück).
- **Manuell greifen/füllen:** `FORCE_BUFFER_FILL BUFFER=mellow` (Abbruch mit `STOP_BUFFER_FILL BUFFER=mellow`).
- **JAM zurücksetzen:** `CLEAR_JAM` bzw. `BUFFER_CLEAR_JAM BUFFER=mellow`.

### Hardware-Taster (Buttons)

Die beiden Taster am Buffer (`feed_button_pin` = `PB12`, `retract_button_pin` = `PB13`) werden unabhängig von den Hall-Sensoren mit **10 ms** entprellt:

| Geste | Verhalten |
|---|---|
| **Kurzer Einzelklick** | **Keine Bewegung** (Fehlklick-Schutz; meldet nach `triple_click_window` `short click - no action`). **Ausnahme:** Im Modus `MEASURE_LOAD_START` startet und stoppt ein Klick auf den **Feed-Taster** den Messvorschub. |
| **Halten (>= 350 ms)** | Startet Dauerlauf mit `manual_speed` (`15 mm/s`) bis zum Loslassen. Nach Loslassen Rückkehr zu `AUTO` nach `reenable_cooldown` (`1.0 s`), sofern bereit. |
| **Doppelklick** | Löst nach Ablauf von `triple_click_window` (Default `1.5 s`) einen einzelnen Puls aus (`manual_chunk_distance`, Default `10 mm`, bei `manual_speed`). |
| **Dreifachklick (Triple-Click)** | Löst beim Loslassen des dritten Klicks sofort nur den Burst aus (`burst_distance`, Default `1300 mm`, bei `burst_speed`, Default `50 mm/s`, Cooldown `0.5 s`). **Feed-Burst ist ab Werk deaktiviert** (`feed_burst_enabled: False`). **Retract-Burst ist aktiv**, stoppt automatisch sobald der Eingangssensor frei wird, und kehrt danach in `IDLE` zurück. |

**Sicherheits-Sperren bei Tastern:**

- Taster werden ignoriert in `JAM`, `LOAD_PHASE_1`, `LOAD_PHASE_3`, `UNLOAD_PHASE_3`, `INITIAL_GRIP`, bei aktivem `SYNC` oder `HALT`.
- Bei `HALL1 OVERFLOW` ist der **Feed-Taster** gesperrt; der **Retract-Taster bleibt erlaubt**, damit du die Überfüllung direkt am Gerät lösen kannst.

### Mitgelieferte Makros in `lll_macros.cfg`

| Makro | Interner Aufruf & wichtige Parameter |
|---|---|
| `LOAD_FILAMENT` | Ruft `BUFFER_LOAD_FILAMENT` mit `ALLOW_DISTANCE=1`, `AUTO_HEAT_TARGET` (Default `250`), `TEMP_WINDOW` (Default `5`) auf. Akzeptiert `BUFFER=` (Default `mellow`), `EXTRUDER=` sowie Override-Parameter. |
| `UNLOAD_FILAMENT` | Ruft `BUFFER_UNLOAD_FILAMENT` auf. Akzeptiert `BUFFER=`, `EXTRUDER=`, `AUTO_HEAT_TARGET` (`250`), `TEMP_WINDOW` (`5`), `TIP_CYCLES` (`6`), `TIP_PUSH` (`8`), `TIP_PULL` (`14`), `TIP_SPEED` (`20`), `USE_COOLING_MOVE` (`1`), `COOL_TEMP` (`170`), `COOL_TEMP_MAX` (`COOL_TEMP + 10`), `TIP_FINAL_RETRACT` (`50`), `TIP_FINAL_SPEED` (`50`), `SYNC_DIST` (`unload_sync_distance`), `FAST_SPD` (`unload_fast_speed`), `MAX_DISTANCE` (`unload_fast_max`). |
| `CLEAR_JAM` | Ruft `BUFFER_CLEAR_JAM BUFFER=mellow` auf. |
| `BUFFER_BASELINE_RUN` | Ruft `BUFFER_RUN_BASELINE` für reproduzierbare Konstant-Flow-Tests auf (`TEMP=250`, `FLOW=30`, `DURATION=60`, `X=160`, `Y=160`, `Z=200`, `CHUNK_E=100`, `TRAVEL_F=12000`, `DEFAULT_FILAMENT_DIAMETER=1.75`, `PREP_*`, `TAIL_DURATION=2.0` + optionale `BUFFER_SET`-Overrides und `CASE_ID`). Die Bereinigung versucht, Debug-Flags, Druckstatus, Filamentdurchmesser, `JAM_ACTION`, `HALL3_DEMAND_GAIN` und G-Code-State wiederherzustellen. Sie schaltet den Bench-Modus aus. |
| `_SAVE_E_MODE` / `_RESTORE_E_MODE` | Interne Hilfsmakros rund um `BUFFER_SAVE_MACRO_STATE` (+ `M83`) und `BUFFER_RESTORE_MACRO_STATE`. |

### G-Code-Befehle des Plugins

Alle Befehle werden als Klipper-Mux-Commands mit `BUFFER=<NAME>` registriert. Bei genau einer Buffer-Instanz sind sie auch ohne `BUFFER=` nutzbar; in den Beispielen wird `BUFFER=mellow` explizit angegeben.

#### Alltag und Steuerung

| Command | Zweck |
|---|---|
| `BUFFER_AUTO_ON BUFFER=mellow` | `AUTO`-Betrieb einschalten (prüft auf `HALL1`, `JAM`, Busy-Phase, Pause) |
| `BUFFER_AUTO_ON_IF_READY BUFFER=mellow` | Schaltet `AUTO` nur ein, wenn bereit; überspringt sonst ohne Fehler |
| `BUFFER_AUTO_OFF BUFFER=mellow [ABORT_WORKFLOW=1\|0]` | `AUTO` aus (sticky), räumt Recovery-Flags auf (`ABORT_WORKFLOW=1` bricht laufende Workflows ab) |
| `BUFFER_HALT BUFFER=mellow` | Sofortstopp (sticky; bricht aktive Workflows ab, erhält bestehendes `OVERFLOW`/`JAM`-Lockout) |
| `BUFFER_WAIT_IDLE BUFFER=mellow` | Wartet, bis Bewegungen und Busy-Phasen abgeschlossen sind |
| `FORCE_BUFFER_FILL BUFFER=mellow` | Startet Initial-Grip + Follow-Feed manuell (wenn Filament am Eingang anliegt) |
| `STOP_BUFFER_FILL BUFFER=mellow` | Bricht laufende Fill-/Grip-/Manual-Schleifen ab und geht in `IDLE` |
| `BUFFER_CLEAR_JAM BUFFER=mellow` | Hebt `JAM`-Lockout nach Ursachenbehebung auf |

#### Direkte Bewegung

| Command | Zweck |
|---|---|
| `BUFFER_FEED BUFFER=mellow [DISTANCE=<mm>] [SPEED=<mm/s>] [TIMEOUT=<s>]` | Filament vorwärts fördern (ohne `DISTANCE` Dauerlauf bis Stopp/Timeout) |
| `BUFFER_RETRACT BUFFER=mellow [DISTANCE=<mm>] [SPEED=<mm/s>] [TIMEOUT=<s>]` | Filament rückwärts fördern (ohne `DISTANCE` Dauerlauf bis Stopp/Timeout) |

#### Laden, Entladen, Sync und State-Recovery

| Command | Zweck |
|---|---|
| `BUFFER_LOAD_FILAMENT BUFFER=mellow [ALLOW_DISTANCE=1] [EXTRUDER=...] [AUTO_HEAT_TARGET=250] [TEMP_WINDOW=5]` | Vollständiger Python-Lade-Workflow (mit `load_endstop_sensor` automatisch sensorgeführt; ohne Sensor ist `ALLOW_DISTANCE=1` erforderlich) |
| `BUFFER_UNLOAD_FILAMENT BUFFER=mellow [...]` | Vollständiger Python-Entlade-Workflow mit garantiertem Cleanup (`SYNC`, G-Code-State) |
| `BUFFER_LOAD_PHASE1 BUFFER=mellow [DISTANCE=<mm>] [SPEED=<mm/s>]` | Low-Level: schneller Vorlauf bis kurz vor den Toolhead (mit Endstop 90..110-%-Prüffenster) |
| `BUFFER_LOAD_PHASE3 BUFFER=mellow [MAX_DISTANCE=<mm>] [SPEED=<mm/s>] [STABLE_TIMEOUT=<s>] [OVERFLOW_OK=0\|1] [CHUNK_DISTANCE=<mm>]` | Low-Level: Buffer bis `HALL2` (bzw. mit `OVERFLOW_OK=1` auch stabiles `HALL1`) füllen |
| `BUFFER_LOAD_SYNCED BUFFER=mellow [EXTRUDER=extruder] [DISTANCE=<mm>] [SPEED=<mm/s>]` | Finaler synchroner Extruder-Push mit garantiertem `UNSYNC` und E-Mode-Restore |
| `BUFFER_UNLOAD_PHASE3 BUFFER=mellow [MAX_DISTANCE=<mm>] [SPEED=<mm/s>]` | Low-Level: rückwärts fördern in Chunks bis Eingangssensor frei ist |
| `BUFFER_SYNC_TO_EXTRUDER BUFFER=mellow [EXTRUDER=extruder]` | Buffer-Stepper an Extruder-Trapq koppeln |
| `BUFFER_UNSYNC BUFFER=mellow` | Buffer-Stepper zurück auf die eigene Trapq schalten |
| `BUFFER_RESTORE_STATE BUFFER=mellow` | Best-Effort-Wiederherstellung des gespeicherten `buffer_feeder_op_<name>`-G-Code-States |
| `BUFFER_SAVE_MACRO_STATE BUFFER=mellow` / `BUFFER_RESTORE_MACRO_STATE BUFFER=mellow` | Interne State-Markierung und -Wiederherstellung für Makros |

#### Kalibrierung, Runout-Steuerung und Benchmarks

| Command | Zweck |
|---|---|
| `MEASURE_LOAD_START BUFFER=mellow` / `MEASURE_LOAD_STOP BUFFER=mellow` | Messmodus für `load_fast_distance` (Feed-Taster startet/stoppt den Vorschub) |
| `CALIBRATE_FEEDER_SYNC BUFFER=mellow` | Bewusst No-op (verweist auf `MEASURE_LOAD_START`, da Feeder im `AUTO`-Betrieb entkoppelt läuft) |
| `ENABLE_RUNOUT_SENSOR BUFFER=mellow` / `DISABLE_RUNOUT_SENSOR BUFFER=mellow` | Setzt `print_running=1` bzw. `0` (steuert Runout-`PAUSE`) |
| `BUFFER_STATE_DUMP BUFFER=mellow` | Gibt kompletten internen Zustand, Sensoren, Guards und Flags aus |
| `BUFFER_SET BUFFER=mellow [KEY=VALUE ...]` | Laufzeit-Tuning ohne Neustart (ohne Argumente: zeigt aktuelle Werte) |
| `BUFFER_PREP_BASELINE BUFFER=mellow [CHUNK_MM=5] [SPEED=...] [MAX_DISTANCE=200] [SETTLE_MS=150]` | Bringt den Buffer in die neutrale Sensorzone (alle drei Hall-Sensoren aus) |
| `BUFFER_BENCH_MODE BUFFER=mellow ENABLE=1\|0 [DURATION=900] [REASON=...]` | Aktiviert/deaktiviert Benchmark-Modus (unterdrückt `JAM`/`CLOG`, hängt `buffer_baseline.log` an) |
| `BUFFER_BENCHMARK_MARK BUFFER=mellow EVENT=<...>` | Schreibt stabile Benchmark-Marker (`SUITE_START/END`, `CASE_START/END`, `MEASURE_START/END`) ins Log |
| `BUFFER_RUN_BASELINE BUFFER=mellow [...]` | Python-Implementierung hinter dem Makro `BUFFER_BASELINE_RUN` |

### Laufzeit-Tuning mit `BUFFER_SET`

`BUFFER_SET` ohne Argumente gibt alle 18 Laufzeitparameter mit ihren aktuellen Werten aus. Änderungen gelten sofort, sind aber **nicht persistent** — bewährte Werte müssen anschließend in `lll.cfg` eingetragen werden.

Beispiele:

```gcode
BUFFER_SET BUFFER=mellow
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1
BUFFER_SET BUFFER=mellow DEBUG_EVENTS=1 DEBUG_METRICS=1
BUFFER_SET BUFFER=mellow HIGH_FLOW_MM3S=30 LEAD_TIME=0.10 SPEED=40
```

Alle verfügbaren `BUFFER_SET`-Parameter:

| Parameter | Internes Attribut | Typ / Bereich | Wirkung |
|---|---|---|---|
| `CHUNK_MM` | `flush_callback_chunk_mm` | float (`> 0`) | Flush-Callback-Chunk-Größe (`mm`) |
| `SPEED` | `feed_speed` | float (`> 0`) | Maximale Nachfördergeschwindigkeit im `AUTO`-Betrieb (`mm/s`) |
| `ACCEL` | `accel` | float (`> 0`) | Beschleunigung des Buffer-Steppers (`mm/s²`) |
| `INTERRUPT_CHUNK_MM` | `interrupt_chunk_mm` | float (`> 0`) | Sicherheits-Sub-Chunk (`mm`; automatisch auf `max_move_chunk_mm` begrenzt) |
| `LEAD_TIME` | `lead_time` | float (`> 0`) | Planungsvorlauf (`s`; Warnung außerhalb `0.05..1.0 s`) |
| `MAX_MOVE_CHUNK_MM` | `max_move_chunk_mm` | float (`> 0`) | Maximale Einzelmove-Größe (`mm`; kappt ggf. `interrupt_chunk_mm` mit) |
| `FEED_SPEED_GAIN` | `feed_speed_gain` | float (`>= 1.0`) | Proportionalfaktor in der Zwischenzone |
| `HALL3_DEMAND_GAIN` | `hall3_demand_gain` | float (`>= 1.0`) | Verstärkungsfaktor bei aktivem `HALL3` und Extrusion |
| `JAM_ACTION` | `jam_action` | String | Auszuführendes G-Code-Kommando bei `JAM` (Laufzeit-Aliase `NONE` / `DISABLED` zum Abschalten) |
| `MIN_FEED_FLOOR` | `min_feed_floor` | float (`> 0`) | Mindest-Nachfördergeschwindigkeit (`mm/s`) |
| `FILAMENT_DIAMETER` | `filament_diameter` | float (`> 0`) | Filamentdurchmesser für die Volumenstrom-Berechnung (`mm`) |
| `SENSOR_MESSAGES` | `buffer_sensor_messages` | `0` / `1` | Normale HALL1/2/3- und Entrance-Wechsel in der Konsole an/aus |
| `DEBUG_EVENTS` | `buffer_debug_events` | `0` / `1` | Ereignis-Logging (`buffer_event[...]`) ins `klippy.log` |
| `DEBUG_METRICS` | `buffer_debug_metrics` | `0` / `1` | 1-Hz-Metrik-Logging (`buffer_metrics: ...`) ins `klippy.log` |
| `STRICT_START_GUARD` | `strict_print_start_guard` | `0` / `1` | Sperrt `AUTO`-Streaming zu Druckbeginn bis echte Extrusion gesehen wurde |
| `CRITICAL_GUARD_S` | `critical_action_guard_s` | float (`>= 0`) | Schutzfenster nach kritischen Aktionen wie Druckstart/Sync/Flush (`s`) |
| `CONSERVATIVE_MODE` | `buffer_conservative_mode` | `0` / `1` | Defensiver Modus (hebt Schutzfenster auf mindestens `0.75 s`) |
| `HIGH_FLOW_MM3S` | `high_flow_mm3s_threshold` | float (`>= 0`) | Schwelle für High-Flow-Carry in der Zwischenzone (`mm³/s`) |

---

## Diagnose, Status und Logs

### Schneller Gesundheitscheck

```gcode
BUFFER_STATE_DUMP BUFFER=mellow
```

Zeigt auf einen Blick den Hauptzustand (`state`), alle vier Sensoren (`HALL3`/`HALL2`/`HALL1`/Entrance), beide Taster, `continuous_feed`, `pending_remaining`, `print_phase` inkl. `seen_extrusion` und `guard_left`, `jam_active`, `bang_bang_suspended`, `auto_off_by_user`, `synced_to_extruder`, `macro_state_saved`, `post_full_bias_clamp`, `benchmark_mode` und aktive Debug-Flags.

### Konsolen-Sensormeldungen umschalten

Die Meldungen `HALL3 (leer): ausgeloest` und `freigegeben` melden einen Wechsel des Sensorsignals. Beim Drucken kann der Arm die Schaltschwelle wiederholt passieren. Für dauerhaft ruhigen Betrieb setze `buffer_sensor_messages: False` unter `[buffer_feeder mellow]` in `~/printer_data/config/lll.cfg`. Fehlt der Eintrag in einer älteren Kopie, gilt auf `main` ebenfalls `False`. Speichere und starte Klipper im Leerlauf neu.

Für eine Diagnose ohne Neustart wähle **eine** Zeile. `1` zeigt die Wechsel, `0` schaltet die Meldungen bis zum nächsten Neustart aus.

```gcode
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=0
```

- Bei `SENSOR_MESSAGES=1` gibt jeder entprellte Zustandswechsel nach Ende der 2-Sekunden-Boot-Grace eine Meldung aus (z. B. `Buffer [mellow] HALL3 (leer): ausgeloest` / `freigegeben`).
- Bei `SENSOR_MESSAGES=0` bleiben Warnungen, `HALL1 OVERFLOW`, `JAM`, `RUNOUT` und Stopps **immer** sichtbar; ist zusätzlich `DEBUG_EVENTS=1` aktiv, landen auch normale Sensorwechsel als `buffer_event[sensor]` im `klippy.log`.

### `HALL3`-Diagnose und Nachförder-Semantik

Ein häufiges Missverständnis bei Tests im Stillstand: **Wenn `HALL3` (`hall_empty`) aktiv ist, fördert der Buffer im Standard-`AUTO`-Pfad nicht automatisch los.** Das ist Absicht:

- Der Buffer-Arm kann auch im Leerlauf oder vor Druckbeginn auf `HALL3` ruhen.
- `FeedSpeedController.compute_target_speed()` liefert bei aktivem `HALL3` bewusst `0.0 mm/s`, solange `velocity_tracker` noch nicht bereit ist oder die gemessene Extrudergeschwindigkeit `<= 0` ist.
- Zusätzlich prüft der Flush-Callback die Druckphase (`print_phase` muss `active` oder `manual` sein; `starting`, `guarded`, `paused` und `inactive` unterdrücken den Submit).
- Erst wenn der Extruder tatsächlich fördert, berechnet `hall3_refill_speed()` die Zielgeschwindigkeit: unterhalb `min_feed_floor` wird mit `min(min_feed_floor, feed_speed)` nachgefördert, darüber mit `min(max(velocity * hall3_demand_gain, min_feed_floor), feed_speed)`.
- Direkt nach einem `HALL2`-Voll-Stopp greift ein **Post-Full-Bias-Clamp**: In der Zwischenzone wird kein Überschuss addiert, und kurzes `HALL3`-Flackern (< `0.50 s`) begrenzt den Boost; nach echtem `HALL3`-Bedarf nutzt die Erholungsphase (`1.00 s`) kleinere 3-mm-Teilstücke.

Zum Prüfen in der Praxis:

1. `BUFFER_STATE_DUMP BUFFER=mellow` ausführen und `state`, `hall_empty`, `print_phase`, `seen_extrusion` und `guard_left` prüfen.
2. `BUFFER_SET BUFFER=mellow DEBUG_EVENTS=1 DEBUG_METRICS=1` aktivieren und kurz extrudieren (z. B. bei warmem Hotend manuell extrudieren — `feed_on_manual_extrusion: True` erlaubt dann `print_phase=manual`).
3. Im `klippy.log` prüfen, ob `buffer_metrics:` `ready=True`, `tracker_vel > 0` und `target_speed > 0` meldet, oder ob ein `buffer_event[flush_skip_*]` den Grund für das Auslassen nennt.

### Status-Felder für Makros

Zugriff in Jinja-Templates über `printer["buffer_feeder mellow"].<feld>`:

| Feld | Bedeutung |
|---|---|
| `state` | Hauptzustand (`INIT`, `IDLE`, `INITIAL_GRIP`, `AUTO`, `MANUAL_FEED`, `MANUAL_RETRACT`, `LOAD_PHASE_1`, `LOAD_PHASE_3`, `UNLOAD_PHASE_3`, `OVERFLOW`, `RUNOUT`, `JAM`) |
| `hall_empty` / `hall_full` / `hall_overflow` | Entprellter Zustand von `HALL3` / `HALL2` / `HALL1` |
| `entrance_detected` | Filament am Eingang erkannt |
| `feed_button_pressed` / `retract_button_pressed` | Aktueller Tasterzustand |
| `continuous_feed` / `feed_direction` | Läuft Dauer-/Stream-Förderung (`True`/`False`) und Richtung (`+1`/`-1`/`0`) |
| `jam_active` / `fault_overflow` / `halt_requested` | Aktive Sicherheits- oder Abbruch-Flags |
| `bang_bang_suspended` | `AUTO` während Druckpause unterdrückt |
| `print_phase` | `inactive`, `starting`, `guarded`, `active`, `paused` oder `manual` |
| `print_extrusion_seen` | Wurde im aktuellen Druck bereits echte Extrusion gesehen |
| `critical_action_guard_remaining_s` / `critical_action_guard_reason` | Restzeit und Grund eines aktiven Schutzfensters |
| `extruder` / `synced_to_extruder` | Zugeordneter Extruder / aktuell gekoppelter Extruder (`None`, falls nicht gesynct) |
| `benchmark_mode_active` / `benchmark_mode_left_s` | Benchmark-Modus aktiv und Restlaufzeit |
| `macro_state_saved` | Ob ein `buffer_feeder_op_<name>`-G-Code-State-Slot gesichert ist |
| `buffer_sensor_messages` / `buffer_debug_events` / `buffer_debug_metrics` | Aktuelle Konsolen- und Debug-Schalter (zusätzlich alle weiteren Status-Keys aus `TUNING_PARAMETERS`) |

### Debug-Logs und Baseline-Logdatei

- **`buffer_debug_events`** (`DEBUG_EVENTS=1`): Schreibt ratenbegrenzte Ereignisse (`buffer_event[...]`) ins `klippy.log` — ideal, um Entscheidungen (`flush_submit`, `flush_skip_*`, `print_phase`, `guard_arm`, `high_flow_*`, `sensor`) nachzuvollziehen.
- **`buffer_debug_metrics`** (`DEBUG_METRICS=1`): Schreibt im 1-Sekunden-Takt Sensorlage, `tracker_vel`, `flow`, `high_flow`, `target_speed`, `pending_remaining` und `hall1_persist` als `buffer_metrics:` ins `klippy.log`.
- **Dedicated Baseline-Log (`~/printer_data/logs/buffer_baseline.log`, konfigurierbar via `baseline_log_path`):** Während `BUFFER_BENCH_MODE ENABLE=1` (z. B. durch `BUFFER_BASELINE_RUN`) werden alle Buffer-Logzeilen zusätzlich in diese Datei gespiegelt.

Empfohlener Diagnose-Ablauf:

1. Fehler reproduzieren.
2. `BUFFER_SET BUFFER=mellow DEBUG_EVENTS=1` (und bei Bedarf `DEBUG_METRICS=1`) einschalten.
3. Test wiederholen und `klippy.log` sichern.
4. Debug-Flags danach wieder ausschalten (`DEBUG_EVENTS=0 DEBUG_METRICS=0`).

---

## Fehlerfälle und Troubleshooting

### Plugin startet nicht wegen `motion_queuing`

Damit der Buffer parallel zum Druckkopf fördern kann, ohne den Druckkopf auszubremsen, nutzt das Plugin Klippers interne Schnittstelle `motion_queuing`. Ist dein Klipper zu alt oder ein Fork ohne diese Schnittstelle, bricht Klipper beim Start ab. Je nach exakter Fehlermeldung greift einer dieser drei Fälle:

1. **`buffer_feeder requires Klipper's motion_queuing module` bzw. `Unable to load module 'motion_queuing'` (häufigster Fall)**
   - `klippy/extras/motion_queuing.py` fehlt in der verwendeten Klipper-Installation.
   - Prüfe den Klipper-Pfad und die Kompatibilität deiner Distribution, bevor du auf ein unterstütztes Mainline-Klipper wechselst.
2. **`buffer_feeder requires a newer motion_queuing API. Missing: ...`**
   - **Ursache:** `motion_queuing` existiert, es fehlen aber benötigte Methoden (`allocate_trapq`, `lookup_trapq_append`, `check_step_generation_scan_windows`, `note_mcu_movequeue_activity`).
   - **Lösung:** Mainline-Klipper weiter aktualisieren.
3. **`use_flush_callback_bang_bang requires Klipper's motion_queuing.register_flush_callback() API` (oder `can_add_trapq=True`)**
   - **Ursache:** `motion_queuing` existiert, ist aber zu alt für den modernen Flush-Callback-Pfad (`use_flush_callback_bang_bang: True` in `lll.cfg`).
   - **Lösung:** Mainline-Klipper aktualisieren. **Nur in diesem 3. Fall** kann zum vorübergehenden Test `use_flush_callback_bang_bang: False` in `lll.cfg` gesetzt werden (älterer Reactor-Timer-Pfad; hilft **nicht** bei Fall 1 oder 2).

**Sonderfall RatOS v2.1.x:**

- RatOS v2.1.x pinnt bewusst seinen Fork `Rat-OS/klipper` (`ratos/v2.1.x`, Basis Klipper `v0.12.0` + eigene Patches) ohne `motion_queuing.py`.
- `motion_queuing.py` lässt sich **nicht** einfach in Klipper v0.12 kopieren — es ist der ab v0.13 ausgegliederte Kern-Scheduler, eng verzahnt mit `toolhead.py`, `stepper.py`, `mcu.py` und C-`chelper`.
- Mainline-Klipper manuell über eine laufende RatOS-v2.1-Installation zu installieren, wird **nicht empfohlen**, da RatOS-Optionen und -Extensions darauf brechen können (zum Testen lieber ein separates SD-Image nutzen).
- Standard-Mainline-Drucker (z. B. Voron 2.4) benötigen keinerlei RatOS-Patches — einfach bei unverändertem Mainline-Klipper bleiben.

**Schnell-Check per SSH:**

```bash
ls ~/klipper/klippy/extras/motion_queuing.py
grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
git -C ~/klipper log -1 --oneline
```

Bei Hilfsanfragen bitte immer anhängen: exakte Fehlermeldung, `klippy.log` und die Ausgabe von `git -C ~/klipper log -1 --oneline` (bzw. Hinweis auf Hersteller-Firmware/Kalico).

### `JAM`-Fehlerfälle und Wiederherstellung

Das Plugin kennt sechs `JAM`-Auslöser (im normalen Druckbetrieb standardmäßig mit `jam_action: PAUSE`):

| JAM-Typ | Auslöser | Typische Ursache & Maßnahme |
|---|---|---|
| `CLOG` | `HALL2` aktiv (ohne `HALL3`) für `>= jam_clog_dwell_time` (`60 s`) bei `>= jam_clog_extrude_min` (`30 mm`) Extrusion | Düse verstopft, Extruder mahlt, oder zweiter geparkter Buffer hängt am selben Extruder. |
| `SUPPLY` | `HALL3` aktiv mit laufendem Feeder für `>= jam_supply_dwell_time` (`240 s` in `lll.cfg`), oder bei `auto_refill_mcu_stop` Überschuss `>= auto_refill_jam_surplus_mm` ohne `HALL2` | Spule blockiert/verheddert, zu hohe Reibung im PTFE, rutschendes Buffer-Zahnrad. |
| `SAFETY_TIMEOUT` | `max_feed_time` (`180 s` in `lll.cfg`) im Dauerlauf ohne `HALL2` erreicht | Motor-Stall, leere Spule oder zu kleines `max_feed_time` bei sehr langem Erstbefüllweg. |
| `SAFETY_DISTANCE` | `max_feed_distance` (`4000 mm` in `lll.cfg`) im Dauerlauf ohne `HALL2` erreicht | Rutschendes Zahnrad, abgeknicktes Filament oder zu kleines Limit. |
| `LOAD_TIMEOUT` | `BUFFER_LOAD_PHASE3` erreicht `MAX_DISTANCE` (`load_buffer_max`, Default `2000 mm`) ohne `HALL2` | Filament kommt nicht an oder `HALL2`-Sensor löst nicht aus. |
| `HALL2_STOP` | Nur bei `auto_refill_mcu_stop: True`: Fehler beim MCU-Endstop-Zyklus oder `HALL2` ohne MCU-Stopp-Bestätigung | Verkabelung/MCU-Timing prüfen, `klippy.log` sichern. |

**Wiederherstellung nach einem `JAM`:**

1. Mechanische Ursache beheben (Spule, PTFE, Düse).
2. `CLEAR_JAM` (bzw. `BUFFER_CLEAR_JAM BUFFER=mellow`) ausführen — oder direkt `UNLOAD_FILAMENT` starten (Entladen ist als Recovery-Pfad auch im `JAM`-Zustand erlaubt und setzt die Recovery-Flags bei Erfolg zurück).
3. Wurde der Druck durch `JAM` pausiert, hebt auch ein anschließendes `RESUME` den `JAM`-Lockout auf und wechselt bei erkanntem Filament wieder in `AUTO`.
4. Prüfe bei wiederholten Fehlalarmen die Messwerte und Schwellen für `CLOG` und `SUPPLY`. `BUFFER_SET BUFFER=mellow JAM_ACTION=NONE` unterdrückt nur den Folgebefehl (standardmäßig `PAUSE`). Erkennung und Feeder-Stopp bleiben aktiv. Mit `BUFFER_SET BUFFER=mellow JAM_ACTION=PAUSE` stellst du die Standardaktion wieder her.

### `HALL1`-Überfüllung und 30-Sekunden-Pause beim Laden

- **Im normalen Betrieb / `AUTO`:** Löst `HALL1` gleichzeitig mit `HALL2` aus, geht der Buffer sofort in `OVERFLOW` und deaktiviert den Motor. Alleiniges `HALL1` blockiert sofort neue Vorwärts-Submits und eskaliert nach `hall1_persist_timeout` (Default `2.0 s`) in `OVERFLOW`.
- **Freigabe:** Vorwärts-Befehle und der Feed-Taster sind gesperrt; **Retract-Taster** und **`UNLOAD_FILAMENT`** bleiben erlaubt. Sobald `HALL1` wieder frei wird, löst sich der `OVERFLOW`-Lockout automatisch.
- **Schnellladen mit `LOAD_FILAMENT`** pausiert bei `HALL1` und setzt nach Freigabe mit der Reststrecke fort. Bleibt `HALL1` rund 30 Sekunden aktiv, bricht der Ablauf ab. Prüfe dann den Filamentweg. Der direkte Aufruf von `BUFFER_LOAD_PHASE1` mit Druckkopfsensor hat diese Pause nicht.

### Filament-Runout am Buffer-Eingang

Sobald `entrance_pin` kein Filament mehr meldet (außerhalb von aktivem LOAD/UNLOAD/Manual):

- **Im Druck mit `runout_pause: False` (Standard — für Drucker mit zusätzlichem Toolhead-Filamentsensor):** Der Buffer startet einen Runout-Nachlauf über `runout_follow_mm` (Default `100 mm`) gemessener Extrusion und schaltet danach den Motor ab (`IDLE`).
- **Im Druck mit `runout_pause: True`:** Sofortiger Stopp, Motor aus, Zustand `RUNOUT` und automatisches `PAUSE`. Nach neuem Einführen geht der Buffer in `IDLE` mit vorgemerkter Wiederherstellung (`runout_recovery_pending`); beim `RESUME` laufen Initial-Grip und Fill automatisch.
- **Außerhalb eines Drucks:** Motor stoppt und Buffer geht in `IDLE`.

### Druckkopfsensor-Fehler und Distanzmodus

- **`Druckkopfsensor '...' konnte nicht geladen werden` beim Klipper-Start:** Prüfen, ob `[filament_switch_sensor <name>]` mit gültigem `switch_pin` existiert und exakt so in `load_endstop_sensor:` eingetragen ist (oder `load_endstop_sensor` entfernen, falls kein Sensor verbaut ist).
- **`LOAD: no load_endstop_sensor. Use LOAD_FILAMENT for distance mode.`:** Du hast `BUFFER_LOAD_FILAMENT` direkt ohne `load_endstop_sensor` aufgerufen. Nutze das Makro `LOAD_FILAMENT` (oder übergib explizit `ALLOW_DISTANCE=1`).
- **Sensor meldet bei `LOAD` nicht / bei `UNLOAD` nicht frei:** `switch_pin`-Polarität, Verkabelung, Filamentweg sowie `load_fast_distance` (110-%-Grenze) bzw. `unload_sync_distance` (`SYNC_DIST`) prüfen.

### Weitere typische Probleme

- **Druckkopf pausiert kurz während `LOAD_FILAMENT` / `UNLOAD_FILAMENT`:** Erwartbares Verhalten. Für die Trapq-Umschaltung (`BUFFER_SYNC_TO_EXTRUDER` / `BUFFER_UNSYNC`) muss Klipper intern flushen (`flush_step_generation`). Im normalen `AUTO`-Druckbetrieb passiert das nicht.
- **Buffer fördert beim Druckstart zu früh oder scheinbar nicht sofort:** `strict_print_start_guard: True` hält `AUTO`-Streaming in `print_phase=starting` zurück, bis echte Extrusion erkannt wird. Prüfe `print_phase` in `BUFFER_STATE_DUMP` und ggf. `DEBUG_EVENTS=1`.
- **Buffer fördert bei hohem Flow nicht schnell genug:** Prüfe `feed_speed`, `min_feed_floor`, `feed_speed_gain`, `hall3_demand_gain`, `flush_callback_chunk_mm`, `interrupt_chunk_mm`, `high_flow_mm3s_threshold` sowie Reibung/Kalibrierung. Für systematische Tests eignet sich `tools/buffer_baseline_suite.py`.
- **Sensoren wirken invertiert:** Pinbelegung prüfen, die `^!`-Konvention in `lll.cfg` nicht blind ändern, und mit `BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1` sowie `BUFFER_STATE_DUMP BUFFER=mellow` den Arm händisch durch alle Zonen bewegen.
- **`Exception in flush_handler`, `stepcompress ... Invalid sequence` oder `Timer too close`:** Vor dem Neustart zwingend `klippy.log` sichern! Relevante Stellen sind der Python-Traceback direkt vor der Shutdown-Meldung sowie die Marker `Exception in flush_handler`, `Invalid sequence` und `Timer too close`.
- **Nach einem abgebrochenen LOAD/UNLOAD bleibt SYNC oder der E-Mode hängen:** `BUFFER_UNSYNC BUFFER=mellow`, `BUFFER_RESTORE_STATE BUFFER=mellow` und bei Bedarf `STOP_BUFFER_FILL BUFFER=mellow` ausführen.

---

## 6-Module-Architektur in `klipper_extras`

Die Extension ist in sechs fokussierte Dateien unter `klipper_extras/` aufgeteilt. Die vier Hilfsmodule beginnen bewusst mit einem Unterstrich (`_`), damit Klippers `load_config_prefix`-Suche sie überspringt und ausschließlich `buffer_feeder.py` als Config-Einstiegspunkt (`[buffer_feeder <name>]`) lädt:

| Modul | Verantwortlichkeit |
|---|---|
| `klipper_extras/buffer_feeder.py` | Klipper-Einstiegspunkt (`load_config_prefix`, `BufferFeeder`): Lifecycle (`klippy:connect`/`ready`/`shutdown`), Mux-Command-Registrierung (`register_mux_command`), 50-Hz-`_main_tick` & 1-Hz-`_jam_tick`, Status-Export (`get_status`), Symlink-Paketauflösung für Moonraker. |
| `klipper_extras/_buffer_config.py` | Zustands- und Timing-Konstanten (`STATE_*`, `Hall1Context`, `SubmitResult`), Config-Parsing (`BufferConfigValues`), Laufzeit-Defaults (`BufferRuntimeState`), alle 18 `BUFFER_SET`-Parameter (`TUNING_PARAMETERS`, `apply_runtime_tuning`) und C-API-Helfer (`cartesian_stepper_args`). |
| `klipper_extras/_buffer_motion.py` | Bewegungs- und Regelungsschicht: `ExtruderVelocityTracker`, `FeedSpeedController` (HALL3/Zwischenzone, High-Flow-Carry, Post-Full-Bias-Clamp), `AutoRefill` (optionaler MCU-`HALL2`-Stopp), `PendingStreamLifecycle`, `DisableCoordinator` (Stepgen-Schutz bei Motor-Disable / `M18`/`M84`), `SyncCoordinator` (eigene Trapq vs. Extruder-Sync), Anchor-Planung und `MotionMixin` (`_on_mcu_flush`, `_submit_move`, `_halt_motion`). |
| `klipper_extras/_buffer_sensors.py` | Sensorik, Sicherheit und Session-Überwachung: `HallSensorMonitor` (Entprellen für Hall/Entrance/Buttons + Gesten), `LoadEndstopMonitor` (Distanztracking & 30-s-HALL1-Pause), `FaultManager` (`HALL1`-Policy, `OVERFLOW`, Auto-Ready) und `SessionWatchdogMixin` (`idle_timeout`, `print_phase`, `critical_action_guard`, Park-Full, Idle-Watchdog). |
| `klipper_extras/_buffer_workflows.py` | Bedienabläufe und Diagnose: `CleanupCoordinator` (`gcode_state_scope`, `sync_scope`, `full_reset_to_idle`, `clear_jam`), `ToolheadSensorWorkflow` (sensorgeführtes LOAD/UNLOAD), `BaselineLogfile` (`buffer_baseline.log`) und `WorkflowsMixin` (`BUFFER_STATE_DUMP`, `LOAD`/`UNLOAD`, `BENCH_MODE`, `BASELINE_RUN`). |
| `klipper_extras/__init__.py` | Lokaler Python-Paketmarker für Tests und Host-Werkzeuge (wird von `install.sh` und `update.sh` bewusst **nicht** nach `klippy/extras/` verlinkt). |

Kurzfassung des Datenflusses:

- **Normaler Druckpfad (`AUTO`):** Eigene `trapq` -> `ExtruderVelocityTracker` + `FeedSpeedController` -> `_on_mcu_flush` -> `_submit_move` ohne `flush_step_generation()`.
- **Sonderpfad (`LOAD`/`UNLOAD`):** `CleanupCoordinator` sichert G-Code-State und `SyncCoordinator` schaltet temporär per `BUFFER_SYNC_TO_EXTRUDER` auf die Extruder-Trapq um (inkl. garantiertem `BUFFER_UNSYNC` und State-Restore im Fehlerfall).

---

## Tests, Werkzeuge und bekannte Grenzen

### Unit- und Integrationstests mit `pytest`

Für die Entwicklung einen separaten vollständigen Klon mit `git clone https://github.com/Avatarsia/BufferPLUS-klipper.git` verwenden.

Die Testsuite liegt in `tests/` (konfiguriert über `pytest.ini`) und läuft ohne Druckerhardware mithilfe von Klipper-Fakes (`tests/fakes_klipper.py`):

```bash
pytest
# oder kompakt:
python3 -m pytest tests/ -q
```

Abgedeckt werden u. a. Zustandsmaschine, HALL1/2/3- und Entrance-Logik, Taster-Gesten, `BUFFER_SET`-Laufzeit-Tuning, Flush-Callback-Streaming, High-Flow-Regelung, `AutoRefill`, Toolhead-Sensor-Workflows, Multi-Buffer/Extruder-Zuordnung, `LOAD`/`UNLOAD`/`BASELINE`-Workflows, Cleanup-Garantien sowie (auf Linux/POSIX) die komplette `update.sh`-Migration (`tests/test_update_migration.py`, wird unter Windows automatisch übersprungen).

### Werkzeuge und Verifikations-Skripte in `tools`

| Werkzeug | Umgebung | Zweck |
|---|---|---|
| `tools/buffer_baseline_suite.py` | Host (Python-Stdlib) | Erzeugt Multi-Case-Baseline-G-Code-Suites (`generate`) und wertet `klippy.log` in CSV/JSON aus (`analyze`). |
| `tools/migrate_update_config.py` | Drucker-Host (Python 3) | Verlinkt `lll_macros.cfg` bei Installation und Update. Migriert beim Update bekannte Vorlagen, Standardmakros und `moonraker.conf` mit Backups. |
| `tools/run_timing_regressions.py` | Linux + GCC + `cffi`/`pytest` + sauberer Klipper-Checkout | Führt `pytest` sowie `verify_disable_stepgen.py` und `verify_global_disable_stepgen.py` gegen Klippers echte C-Bibliotheken (`trapq`/`itersolve`/`steppersync`) aus (`--klipper-path`, gepinntes Baseline-Commit; optional `--check-unguarded`). |
| `tools/verify_disable_stepgen.py` / `tools/verify_global_disable_stepgen.py` | Linux + Klipper-C | Komponententests gegen verzögerte Step-Generierung und globales Motor-Disable (`M18`/`M84`). |
| `tools/verify_headless_workflows.py` | Linux + gebauter Klipper-Linux-Process-Checkout | Headless-Klippy-Regression mit zwei File-Output-MCUs, echten Makros, Reactor, Motion-Queues und C-`stepcompress`. |
| `tools/verify_hall2_host_reanchor.py` | Linux + Klipper-C | Prüft Host-seitiges Re-Anchoring nach Stopp/Neustart mit Klippers C-Code. |
| `tools/verify_hall2_mcu_stop.sh` / `tools/verify_hall2_mcu_stop.c` | Linux + GCC + Klipper-Firmware-Quellen | Prüft den MCU-seitigen `HALL2`-Endstop-Stopp-Pfad gegen den Klipper-Firmware-C-Code. |

### Serientests mit `buffer_baseline_suite.py`

**Vor dem Ausführen der erzeugten Datei** Verfahrwege, Temperatur und Durchsatz am eigenen Drucker prüfen. Die Serie führt bei Bedarf Homing aus, heizt und extrudiert. Sie schaltet `AUTO` am Ende aus. Tuning-Werte wie `SPEED` und `FEED_SPEED_GAIN` können aktiv bleiben. Prüfe sie danach mit `BUFFER_SET BUFFER=mellow`. Bei `Restore unvollstaendig` zuerst `klippy.log` prüfen.

Generator-Beispiel für 24 Fälle

```bash
python3 tools/buffer_baseline_suite.py generate \
  --flows 24 30 40 \
  --feed-speed-gains 1.10 1.20 \
  --min-feed-floors 10 12 \
  --high-flow-thresholds 20 24 \
  --speeds 100 \
  --durations 60
```

Standard-Ausgaben beim Generieren:

- G-Code: `~/printer_data/gcodes/buffer_baseline_suite.gcode`
- Manifest: `~/printer_data/config/buffer_baseline_suite_manifest.csv`

Die erzeugte Datei ruft pro Fall `BUFFER_BASELINE_RUN` auf (inkl. Vorbereitung in die neutrale Sensorzone) und schreibt stabile Marker (`BFX_SUITE_START/END`, `BFX_CASE_START/END`, `BFX_MEASURE_START/END`) ins Log.

Auswertung des resultierenden Logs:

```bash
python3 tools/buffer_baseline_suite.py analyze \
  --log ~/printer_data/logs/klippy.log
```

Standard-Ausgaben der Auswertung:

- Summary: `~/printer_data/config/buffer_baseline_summary.csv`
- Samples: `~/printer_data/config/buffer_baseline_samples.csv`
- JSON: `~/printer_data/config/buffer_baseline_summary.json`

Die Summary weist u. a. `min_feed_floor`-Anteile, `target_speed`-Verlauf, `HALL3`/`HALL2`/`HALL1`-Häufigkeiten, High-Flow-Anteile sowie Log-Fehler (`Invalid sequence`, `Exception in flush_handler`, `Timer too close`, Shutdowns, verlorene MCU-Verbindung) aus. Sind `BFX_MEASURE_START`/`BFX_MEASURE_END`-Marker vorhanden, wertet das Tool gezielt nur das Messfenster aus.

### Bekannte Grenzen

- **Kein MMU / automatischer Farbwechsler für 1 Druckkopf:** Multi-Buffer ist für 1 Buffer pro eigenem Extruder ausgelegt (z. B. IDEX/Toolchanger), nicht für automatische Farbwechsel auf demselben Extruder.
- **Mainline-Klipper-Abhängigkeit:** Erfordert ein aktuelles Mainline-Klipper mit `motion_queuing` (`register_flush_callback(..., can_add_trapq=True)`). Ältere Versionen (v0.12), Hersteller-Forks, RatOS v2.1.x und Kalico werden nicht offiziell unterstützt.
- **Kein Schlupf-Encoder / keine Hardware-Stall-Detection:** Alle Förder- und Distanzberechnungen beruhen auf Soll-Steps. Im Druckkopfsensor-Pfad entsteht durch Sensorlatenz, 10-ms-Polling und bereits geplante Steps ein geringer Nachlauf — der Schalter ersetzt keinen sofort stoppenden Hardware-Homing-Endstop.
- **Keine persistente Auto-Kalibrierung:** `BUFFER_SET`-Werte sind flüchtig (nicht über Neustarts hinweg gespeichert); `rotation_distance`, `load_fast_distance`, `load_slow_distance` und `unload_sync_distance` müssen dauerhaft in `lll.cfg` gepflegt werden.
- **Grenzen der automatisierten Tests:** `pytest` nutzt Python-Fakes ohne reale MCU; die Linux-Verifikationstools in `tools/` prüfen zwar echten Klipper-C-Code und Headless-Klippy, simulieren aber keinen seriellen USB-/UART-Transport, kein TMC-Treiberverhalten, kein echtes Heiz-/Abkühlverhalten und keinen mechanischen Filamentschlupf.

---

## Firmware flashen

> **Nur zur Board-Inbetriebnahme.** Plugin-Updates laufen über Moonraker oder `./update.sh`. Der DFU-Befehl enthält `mass-erase` und löscht den Flash des ausgewählten Controllers. Prüfe vorab Board, Zielgerät und Bootloader-Offset.

Kurzfassung für das Mellow LLL Plus Board (STM32F072):

1. Katapult-Bootloader per DFU flashen.
2. Klipper-Firmware mit passendem Bootloader-Offset bauen und über Katapult flashen.
3. `serial:` in `[mcu LLL_PLUS]` in `~/printer_data/config/lll.cfg` auf das eigene USB-Device setzen.

Beispiel:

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

Danach in `lll.cfg`:

```ini
[mcu LLL_PLUS]
serial: /dev/serial/by-id/...
```

---

## Danksagungen

- Originale Konfigurationsidee: [@ss1gohan13](https://github.com/ss1gohan13)
- Hardware und Ausgangsprojekt: [Mellow 3D](https://github.com/mellow-3d) und [Fly3DTeam](https://github.com/Fly3DTeam/Buffer)
- Referenz für Klipper-Patterns: [Happy Hare](https://github.com/moggieuk/Happy-Hare)
- Katapult: [Arksine](https://github.com/Arksine)
- Klipper-Team

---

## Lizenz

Dieses Repository steht unter der GNU GPL v3. Siehe [LICENSE](LICENSE).
