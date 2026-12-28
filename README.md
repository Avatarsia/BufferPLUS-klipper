# Mellow LLL Plus Filament Buffer for Klipper

> **Sprache / Language:** Deutsch | [English (README.en.md)](README.en.md)

Diese Erweiterung bindet den Mellow LLL Plus Buffer als Klipper-Plugin ein.

**Kurz fuer Einsteiger -- was ist das, und was ist es NICHT?**

- **Was das Plugin ist:** Ein **aktiver Filament-Nachfoerderer** (Buffer-Feeder). Er erkennt beim Drucken, wie viel Filament der Druckkopf verbraucht, und schiebt es motorisiert aus dem Buffer nach -- damit der Extruder nicht schwer an der Rolle oder durch lange Bowden-Schlaeuche ziehen muss. Weil der Buffer auf einer eigenen Bewegungsspur (eigene Queue / Trapq) laeuft, muss der Druckkopf dafuer **nicht** kurz anhalten.
- **Was das Plugin NICHT ist:** Es ist **kein automatischer Farbwechsler / MMU-System** wie **Happy Hare** oder **BoxTurtle (AFC)**.

Wichtig in einem Satz:

- Im normalen Druckbetrieb fuettert der Buffer selbststaendig nach,
  ohne dass der Druckkopf dafuer angehalten werden soll.
- Beim expliziten Laden und Entladen (`LOAD_FILAMENT` / `UNLOAD_FILAMENT`) wird der Buffer bewusst an den
  Extruder gekoppelt. In diesen Sonderfaellen kann der Druckkopf
  sichtbar warten. Das ist Absicht und kein Fehler.

Die Datei `lll.cfg` ist die mitgelieferte Beispiel- und Testkonfiguration.
Der Python-Code hat zusaetzlich interne Fallback-Defaults, aber fuer den
Alltag ist `lll.cfg` die relevante Benutzerkonfiguration.

---

## Inhalt

- [Was das Plugin macht](#was-das-plugin-macht)
- [Was sich gegenueber frueher geaendert hat](#was-sich-gegenueber-frueher-geaendert-hat)
- [Voraussetzungen](#voraussetzungen)
- [Installation](#installation)
  - [Mehrere Buffer (Multi-Buffer): Welches Setup geht wie?](#mehrere-buffer-multi-buffer-welches-setup-geht-wie)
- [Wichtige Konfiguration](#wichtige-konfiguration)
- [Normale Bedienung](#normale-bedienung)
- [Wichtige GCode-Commands](#wichtige-gcode-commands)
- [Status und Logs](#status-und-logs)
- [Typische Probleme](#typische-probleme)
  - [Plugin startet nicht wegen `motion_queuing`](#plugin-startet-nicht-wegen-motion_queuing)
- [Technischer Anhang](#technischer-anhang)
- [Firmware flashen](#firmware-flashen)
- [Danksagungen](#danksagungen)
- [Lizenz](#lizenz)

---

## Was das Plugin macht

Der Buffer kennt vier wesentliche Zustaende:

| Signal | Einfache Bedeutung | Reaktion |
|---|---|---|
| `HALL3` | Buffer ist leer / weit unten | Buffer darf nachfoerdern |
| Zwischenzone | Buffer steht im Arbeitsbereich | Buffer haelt oder foerdert passend zum Verbrauch |
| `HALL2` | Buffer ist voll | Buffer stoppt |
| `HALL1` | Buffer ist ueberfuellt / kritisch | Sofortiger Sicherheits-Stopp |

Im aktuellen Standardbetrieb arbeitet das Plugin nicht mehr nur als
einfaches "an/aus". Stattdessen beobachtet es den realen Filamentverbrauch
des Extruders und passt die Buffer-Geschwindigkeit daran an.

Einfach gesagt:

1. Der Druckkopf zieht Filament.
2. Der Buffer erkennt, wie viel gerade verbraucht wird.
3. Der Buffer schiebt passend nach.
4. Die Sensoren begrenzen und sichern das Ganze mechanisch ab.

Das ist der Grund, warum dieses Projekt fuer den Druckbetrieb eine eigene
Queue benutzt und gerade nicht auf `SYNC_EXTRUDER_MOTION` oder
`MANUAL_STEPPER MOVE` im normalen AUTO-Pfad setzt.

### Was das Plugin nicht machen soll

- Es soll den Druckkopf waehrend des normalen Drucks nicht absichtlich
  anhalten.
- Es soll keine zweite Kinematik fuer XYZ sein.
- Es soll keine Wunder aus einer unkalibrierten Mechanik machen.
- Es ersetzt keinen echten Encoder oder Stall-Detection.

---

## Was sich gegenueber frueher geaendert hat

Falls du aeltere Branches oder alte Doku kennst, sind diese Punkte
wichtig:

- Der aktuelle Druckpfad ist auf die Python-Extension mit eigener Queue
  ausgelegt.
- Die mitgelieferte `lll.cfg` ist auf den heutigen Refactor-Stand
  abgestimmt.
- Der Standardbetrieb nutzt die moderne
  `motion_queuing`-Anbindung ueber `use_flush_callback_bang_bang: True`.
- Der Druckstart ist jetzt bewusst abgesichert: AUTO-Streaming bleibt
  gesperrt, bis echte Extruderbewegung erkannt wurde.
- Fuer hohe Durchsaetze gibt es eine High-Flow-Korrektur, damit der
  Buffer in der Zwischenzone nicht zu frueh "aufhoert".

---

## Voraussetzungen

Du brauchst:

- **aktuelles offizielles Mainline-Klipper** (`Klipper3d/klipper`) mit dem internen Modul `motion_queuing` (`klippy/extras/motion_queuing.py` inkl. `register_flush_callback(..., can_add_trapq=True)`)
  - **Wichtig:** Offiziell unterstuetzt und getestet ist ausschliesslich **Mainline-Klipper**. Aeltere Klipper-Versionen (z. B. v0.12), **Hersteller-Forks** (z. B. vorinstalliertes Klipper auf Creality, Qidi, Sovol, Elegoo oder aeltere BTT-/Fly-Images) und **RatOS v2.1.x** (gepinntes Klipper `v0.12.0` ohne `motion_queuing`) brechen beim Klipper-Start ab. **Kalico** ist aktuell nicht offiziell unterstuetzt/getestet (Staende bis `v2026.09.00` haben kein `motion_queuing`; neuere Staende ab `v2026.10.00` weichen u. a. bei Modul-/Import-Interna ab — siehe [Plugin startet nicht wegen `motion_queuing`](#plugin-startet-nicht-wegen-motion_queuing)).
  - `./install.sh` prueft `motion_queuing.py` automatisch vor der Installation und warnt bei inkompatiblen Klipper-Staenden.
  - Schneller Check per SSH auf dem Drucker-Host:
    ```bash
    ls ~/klipper/klippy/extras/motion_queuing.py
    grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
    git -C ~/klipper log -1 --oneline
    ```
- einen funktionierenden `LLL_PLUS`-MCU-Eintrag (Board-Verbindung in Klipper)
- den Mellow LLL Plus Buffer mit angeschlossenem Stepper und Sensoren
- in `printer.cfg` mindestens:
  - `[pause_resume]` (damit Klipper bei Fehlern/Runout pausieren kann)
  - `[respond]` fuer die `M118`-Meldungen der Lade- und Entladeablaeufe
  - `[extruder]`
  - `max_extrude_only_distance` gross genug fuer deine Buffer-Makros

Mit der mitgelieferten `lll.cfg` solltest du fuer den Extruder
mindestens diesen Wert einplanen:

```ini
[extruder]
max_extrude_only_distance: 400
```

Warum 400?

- `load_slow_distance` in der mitgelieferten Config ist 100 mm
- `unload_sync_distance` in der mitgelieferten Config ist 400 mm

Klipper erlaubt aus Sicherheitsgruenden standardmaessig nur kurze
Einzelbewegungen nur mit dem Extruder (ohne X/Y-Bewegung). Beim Entladen
zieht der Extruder das Filament aber am Stueck um `unload_sync_distance`
zurueck -- der Wert muss daher mindestens so gross sein wie der laengste
dieser Wege.

---

## Installation

### 1. Repo holen

```bash
cd ~
git clone https://github.com/Avatarsia/BufferPLUS-klipper.git
cd BufferPLUS-klipper
```

Neue Installationen und Updates verwenden `main`.

### 2. Installer ausfuehren

```bash
./install.sh
```

Der Installer kann:

- die Python-Dateien nach `klippy/extras/` verlinken
- `lll.cfg` nach `printer_data/config/` kopieren
- `[include lll.cfg]` in `printer.cfg` ergaenzen
- optional den Moonraker `update_manager` eintragen

### 3. Klipper neu starten

```bash
sudo systemctl restart klipper
```

### 4. Pruefen

In der Klipper-Konsole:

```gcode
BUFFER_STATE_DUMP BUFFER=mellow
```

Wenn du nur eine einzige Buffer-Instanz hast, funktionieren viele
Commands oft auch ohne `BUFFER=mellow`. In dieser README nutze ich den
Parameter trotzdem immer explizit, damit die Beispiele eindeutig bleiben.

### Mehrere Buffer (Multi-Buffer): Welches Setup geht wie?

Kurzuebersicht fuer verschiedene Drucker-Setups:

| Dein Setup | Funktioniert das? | Wie? |
|---|---|---|
| **1 Druckkopf + 1 Buffer** | **Ja (Standard)** | Einfach `lll.cfg` nutzen. |
| **Mehrere Druckkoepfe / Extruder + je 1 Buffer** (z. B. IDEX oder Toolchanger mit `extruder` und `extruder1`) | **Ja, direkt eingebaut** | Jeder `[buffer_feeder NAME]` bekommt sein eigenes `extruder:`. **Kein Happy Hare noetig.** |
| **1 Druckkopf (1 Extruder) + mehrere Buffer** (z. B. ueber Y-Splitter / 4-in-1-Hub in *einen* Druckkopf) | **Kein automatischer Farbwechsel** | Das Plugin ist kein MMU-Controller wie Happy Hare und **nicht** passiv. Siehe naechsten Abschnitt. |

#### Haeufige Frage: 1 Druckkopf mit mehreren Buffern (Happy Hare oder passiv?)

Viele vermuten, dass ein Buffer im Hintergrund "einfach passiv" nur dann schiebt, wenn an ihm gezogen wird. **Mit diesem Klipper-Plugin ist das NICHT so:**

- Jeder konfigurierte `[buffer_feeder]` ueberwacht aktiv seinen zugewiesenen Extruder.
- Standardmaessig geht jeder Buffer beim Klipper-Start (`auto_engage_on_boot: True`) und bei Druckstart (`auto_engage_on_print_start: True`) automatisch in den `AUTO`-Modus und prueft auf Verstopfung (`CLOG`/`JAM`).
- Haengen **mehrere Buffer gleichzeitig im `AUTO`-Modus an demselben `extruder`**, sieht auch ein unbenutzter, geparkter Buffer jede Extrusion mit. Er wuerde entweder unnoetig foerdern oder -- wenn er voll auf `HALL2` steht -- nach 60 s und 30 mm Extrusion faelschlich einen **CLOG/JAM** melden und den Druck pausieren.

Je nachdem, was du mit "1 Druckkopf + mehrere Buffer" erreichen willst, hast du drei saubere Wege:

1. **Automatische Farb-/Materialwechsel im Druck (`T0`, `T1`, ...):**
   Dafuer brauchst du ein MMU-System wie **Happy Hare** (oder AFC / eigene Toolchange-Makros). *Wichtig:* Happy Hare und `[buffer_feeder]` duerfen nicht gleichzeitig dieselben Buffer-Stepper-Pins steuern.
2. **Manueller Spulenwechsel zwischen Drucken mit diesem Plugin (z. B. ueber einen Splitter):**
   Das geht mit mehreren `[buffer_feeder]`-Sections auf demselben `extruder`, wenn du in `lll.cfg` fuer diese Buffer `auto_engage_on_boot: False` und `auto_engage_on_print_start: False` setzt. Vor dem Druck schaltest du immer **nur den geladenen Buffer** ein (`BUFFER_AUTO_ON BUFFER=<aktiv>`) und alle unbenutzten aus (`BUFFER_AUTO_OFF BUFFER=<inaktiv>`).
3. **Rein passive / autonome Spulen-Buffer** (z. B. mehrere lokale Buffer vor einer MMU, bei denen jeder Buffer nur auf seinen eigenen Sensorhebel reagiert, ohne dass Klipper ihn steuert):
   Dafuer ist die **originale Mellow-Stock-Firmware** auf dem Buffer-Board gedacht, nicht diese Klipper-Extension.

#### Konfiguration fuer mehrere Extruder (1 Buffer pro Extruder)

Jede `[buffer_feeder NAME]`-Instanz kann mit `extruder:` einem eigenen
Klipper-Extruder zugeordnet werden. Ohne diese Option bleibt der Default
`extruder` erhalten. Die folgenden Ausschnitte ergaenzen die jeweiligen
vollstaendigen Hardware-Sections:

```ini
[buffer_feeder mellow]
extruder: extruder
# Stepper-, Sensor-Pins und weitere Optionen fuer den ersten Buffer

[buffer_feeder mellow2]
extruder: extruder1
# Eigene Stepper-, Sensor-Pins und weitere Optionen fuer den zweiten Buffer
```

- Beide Extruder muessen in Klipper konfiguriert sein. Unbekannte oder
  ungeeignete Extruder-Objekte werden beim Connect abgelehnt.
- Jeder Buffer braucht eigene Pins und eine passende Treiber-Section,
  z. B. `[tmc2208 buffer_feeder mellow2]`. Separate Boards erhalten eigene
  MCU-Namen und Serial-Adressen; die Pin-Praefixe entsprechend anpassen.
- Nur die Hardware-Sections vervielfachen, nicht die komplette `lll.cfg`:
  die gemeinsamen Macros werden einmal definiert.
- AUTO-Demand, Temperaturpruefung, CLOG-Erkennung und Runout-Nachlauf
  verwenden den jeweils zugeordneten Extruder. Druckstatus, Print-Ende
  und `PAUSE` gelten weiterhin fuer den gesamten Drucker.

```gcode
BUFFER_AUTO_ON BUFFER=mellow
BUFFER_AUTO_ON BUFFER=mellow2
BUFFER_STATE_DUMP BUFFER=mellow2

# Vor LOAD/UNLOAD den passenden Extruder aktivieren:
ACTIVATE_EXTRUDER EXTRUDER=extruder1
LOAD_FILAMENT BUFFER=mellow2
UNLOAD_FILAMENT BUFFER=mellow2
```

Die mitgelieferten LOAD-/UNLOAD-/CLEAR_JAM-Macros akzeptieren `BUFFER=`;
ohne Auswahl bleibt `mellow` der Macro-Default. Bei mehreren Instanzen
brauchen direkte Plugin-Commands immer `BUFFER=NAME`.
`BUFFER_SYNC_TO_EXTRUDER`, `BUFFER_LOAD_SYNCED` und LOAD-/UNLOAD-Workflows
verwenden standardmaessig den konfigurierten Extruder. Ein explizites
`EXTRUDER=` gilt nur fuer diesen Befehl und aendert die AUTO-Zuordnung
nicht. Workflows mit `G1 E` lehnen einen abweichenden aktiven Extruder
vor dem Heizen und Foerdern ab. Es erfolgt keine automatische Tool-Auswahl.

`BUFFER_BASELINE_RUN` akzeptiert ebenfalls `BUFFER=` und verwendet standardmaessig `mellow`.

Migrationshinweis fuer eigene Macros: Der interne GCode-State-Slot heisst
jetzt `buffer_feeder_op_<Buffername>` statt `buffer_feeder_op`, z. B.
`buffer_feeder_op_mellow2`. Eigene direkte `SAVE_GCODE_STATE`-/
`RESTORE_GCODE_STATE`-Aufrufe entsprechend anpassen. Bevorzugt die
Plugin-Commands `BUFFER_SAVE_MACRO_STATE`, `BUFFER_RESTORE_MACRO_STATE`
und `BUFFER_RESTORE_STATE` mit `BUFFER=NAME` verwenden; diese verwalten
auch den zugehoerigen Recovery-Status.

### Update-Hinweis

**Einmaliger Wechsel auf `main`** nach Druckende bei stillstehendem Drucker.
Das alte Skript kopiert die Beispielkonfiguration auch nach einem Pull.
Lade deshalb zuerst das neue Skript und starte es dann im Installationsordner.

```bash
cd ~/BufferPLUS-klipper && git pull --ff-only && ./update.sh
```

Der Updater wechselt von den frueheren Projektbranches auf `main`, richtet
`origin/main` ein und startet Klipper neu. Bei lokalen Git-Aenderungen oder
abweichender Historie bricht er ab. Eigene Pins und Kalibrierwerte in der
Druckerkonfiguration bleiben erhalten. Vor dem Austausch bekannter alter
Vorlagen wird eine Sicherung angelegt. Auch bei geaenderten Pins werden
unveraenderte Standardmakros fuer LOAD und BASELINE aktualisiert.
Bei selbst geaenderten Makros die Warnung
beachten und insbesondere `LOAD_FILAMENT` und `BUFFER_BASELINE_RUN` mit der
Vorlage abgleichen. Der interaktive Installer `./install.sh` zeigt Unterschiede.

Danach reicht `./update.sh`. Das Skript rotiert vor dem Neustart standardmaessig
`klippy.log` ueber Moonraker. `git branch --show-current` muss `main` ergeben.

Falls du das Log-Rollover fuer einen Lauf nicht willst, kannst du es
abschalten:

```bash
ROLLOVER_KLIPPY_LOG=0 ./update.sh
```

Falls Moonraker nicht auf dem lokalen Default-Port laeuft:

```bash
MOONRAKER_URL=http://127.0.0.1:7125 ./update.sh
```

### Moonraker Auto-Update

Das Skript aktualisiert den Eintrag in `moonraker.conf` und legt vorher ein
Backup an. Bei separater Datei den Pfad mit `MOONRAKER_CONF` angeben.
Nach einer Aenderung Moonraker neu starten. Klipper laedt die privaten Module
direkt neben dem Ziel des `buffer_feeder.py`-Symlinks. Ein reines Git-Update
braucht dafuer keine neuen Links und kein `install_script`.

Beispiel:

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

## Wichtige Konfiguration

Nicht jede Option ist fuer jeden Anwender gleich wichtig. Fuer die
meisten Setups gibt es zwei Gruppen:

### Diese Werte musst du praktisch immer anfassen

| Parameter | Wo | Wofuer |
|---|---|---|
| `rotation_distance` | `[buffer_feeder mellow]` | korrekte Foerdermenge des Buffer-Steppers |
| `load_fast_distance` | `[buffer_feeder mellow]` | Strecke bis kurz vor den Toolhead |
| `load_slow_distance` | `[buffer_feeder mellow]` | Strecke durch Heatbreak/Hotend beim Laden |
| `unload_sync_distance` | `[buffer_feeder mellow]` | synchroner Extruder-Rueckzug beim Entladen |

### Optional: Druckkopfsensor fuer Laden und Entladen

Ein Klipper-Schaltsensor vor dem Extruder kann die Umschaltung beim Laden
und Entladen steuern. In `[buffer_feeder mellow]` aktivieren:

```ini
load_endstop_sensor: filament_switch_sensor toolhead
load_fast_distance: 1000
load_sensor_to_extruder: 10
```

`[filament_switch_sensor toolhead]` muss einmal in `printer.cfg` oder einer
eingebundenen Datei mit dem passenden `switch_pin` existieren. Kein
Motion-Sensor; der Pin wird nicht nochmals im Buffer definiert. Name und
Pin-Polaritaet muessen zur Hardware passen.

Ohne `load_endstop_sensor` bleiben die bisherigen Lade- und Entlademakros
aktiv; das ist kein Fehler. Ist ein Sensor konfiguriert, kann aber nicht
geladen werden, nennt der Fehler die gesuchte Section und `switch_pin`.
Den Namen korrigieren/Section anlegen oder `load_endstop_sensor` entfernen,
wenn tatsaechlich ohne Sensor gearbeitet werden soll. Bei Sensorfehlern
gibt es keinen stillen Wechsel auf distanzbasiertes Laden.

`LOAD_FILAMENT` foerdert schnell bis zur Sensormeldung, danach langsam um
`load_sensor_to_extruder` (Default **10 mm**) bis zum Extruder. Bereits
abgefahrener nominaler Nachlauf nach Erkennung wird davon abgezogen.
Anschliessend laden Extruder und Buffer synchron um `load_slow_distance`
bei `load_slow_speed`. Die bisherige HALL2-Staging-Phase vor dem SYNC wird
in diesem Sensorpfad nicht ausgefuehrt. Ein anfangs bereits belegter Sensor
ueberspringt Schnellladen und Nachlauf; HALL-/JAM-Sicherheiten bleiben aktiv.

`UNLOAD_FILAMENT` prueft beim synchronen Rueckzug den Sensor zwischen
kurzen, abgeschlossenen Bewegungen. Sobald er frei meldet, endet SYNC;
der Buffer entlaedt danach allein bis zum freien Entrance-Sensor.
Ein bereits freier Druckkopfsensor ueberspringt den synchronen Teil.
`SYNC_DIST` bzw. `unload_sync_distance` begrenzt die Sensor-Suche; bei
fehlender Freimeldung wird abgebrochen. Auch Tip-Forming-Rueckzuege werden
ueberwacht. Fehler bereinigen SYNC und den gespeicherten GCode-Zustand.

Im Sensorworkflow bleibt die Sensorauswertung aktiv, automatische
Insert-/Runout-Aktionen werden voruebergehend unterdrueckt. Der vorherige
Aktivierungszustand wird nach Erfolg oder Fehler wiederhergestellt.

Bei `LOAD_FILAMENT` beendet auch eine fruehere Erkennung das Schnellladen
(bereits teilweise eingefuehrtes Filament). Ohne Trigger endet die Suche
spaetestens bei 110% von `load_fast_distance` mit Fehler.
Der direkte Low-Level-Befehl `BUFFER_LOAD_PHASE1` behaelt sein bisheriges
90..110%-Prueffenster; dessen `DISTANCE` ersetzt die Sollstrecke.
Beim Schnellladen bis zum Druckkopfsensor pausiert HALL1 die Foerderung.
Nach Freigabe wird die verbleibende Strecke automatisch weitergeladen.
Erst wenn HALL1 durchgehend laenger als **30 Sekunden** aktiv bleibt,
bricht der Ablauf ab. Jede Freigabe setzt diese Wartezeit zurueck.
`max_feed_time` begrenzt die Suchdauer ohne diese HALL1-Pausen; die
110%-Distanzgrenze bleibt ueber alle Fortsetzungen erhalten.
JAM, HALT und Sensorfehler brechen weiterhin sofort ab, ohne Wiederanfahren.
Nach Sensor-Ankunft (10-mm-Nachlauf und SYNC) sowie beim direkten
`BUFFER_LOAD_PHASE1` bleiben die bisherigen HALL1-Abbrueche unveraendert.

Die Strecke wird aus den zeitlich abgefahrenen Sollbewegungen berechnet
(keine Messung von Filamentschlupf), zum Zeitpunkt der Sensorerkennung.
Bewegungsabschnitte sind auf `min(3, interrupt_chunk_mm, max_move_chunk_mm)` mm
begrenzt. Sensorlatenz, 10-ms-Polling und bereits geplante Steps verursachen
Nachlauf; dies ist kein hardwareseitig sofort stoppender Homing-Endstop.
Der Endstop muss entsprechend vor dem mechanischen Anschlag sitzen.
Ein `insert_gcode` dieses Sensors darf keinen weiteren Ladeablauf starten.

### Diese Werte sind in der mitgelieferten Config bereits bewusst gesetzt

Die aktuelle `lll.cfg` ist kein generischer "Minimalwert", sondern ein
getunter Arbeitsstand. Wichtige Beispiele:

| Parameter | Wert in `lll.cfg` | Bedeutung |
|---|---:|---|
| `feed_speed` | `32` | obere Nachfoerdergeschwindigkeit im AUTO-Betrieb (mm/s; begrenzt Druckspitzen zum Toolhead) |
| `min_feed_floor` | `10.0` | niedriger H3-Mindestwert, damit mittlere bis hohe Flows frueher in die dynamische Regelung kommen |
| `lead_time` | `0.12` | zeitlicher Vorlauf fuer geplante Buffer-Bewegungen (Sekunden) |
| `use_flush_callback_bang_bang` | `True` | moderner Druckpfad ueber Klippers `motion_queuing` (parallel ohne Druckkopf-Pause) |
| `flush_callback_chunk_mm` | `45` | groessere Nachfoerder-Bloecke (Chunks) fuer hohen Durchsatz |
| `interrupt_chunk_mm` | `3` | kleine Sicherheits-Teilschritte, damit bei vollem Buffer (`HALL2`/`HALL1`) schnell gestoppt wird |
| `strict_print_start_guard` | `True` | kein AUTO-Feed vor echter Extrusion |
| `high_flow_mm3s_threshold` | `24.0` | High-Flow-Schutz gegen Unterfoerderung (mm^3/s) |
| `buffer_debug_metrics` | `True` | schreibt Diagnosedaten ins `klippy.log` (aktuell fuer Hardware-Tests aktiv) |

### Welche Debug-Schalter es gibt

| Parameter | Wirkung |
|---|---|
| `buffer_debug_events` | loggt Entscheidungen und Handler-Ereignisse ins `klippy.log` |
| `buffer_debug_metrics` | loggt laufende Messwerte, Sensorlage und Timing ins `klippy.log` |

Fuer normalen Dauerbetrieb solltest du `buffer_debug_metrics` nur dann
aktiv lassen, wenn du bewusst Hardwaretests faehrst.

### High-Flow-Hinweis

Die aktuelle Logik beruecksichtigt hohe volumetrische Stroeme. Oberhalb
von `high_flow_mm3s_threshold` darf die Zwischenzone weiter
proportional foerdern, auch wenn die lineare Extruder-Geschwindigkeit
unterhalb des klassischen `min_feed_floor` liegt.

Der praktische Grund:

- `24 mm^3/s` sind bei `1.75 mm` Filament nur rund `10 mm/s` linear.
- Auf diesem Referenzsystem ist `min_feed_floor` deshalb bewusst auf
  `10.0` gesetzt, damit der Buffer bei ca. `24-30 mm^3/s` frueher aus
  dem festen H3-Minimum in die dynamische Regelung kommt.
- Ohne diesen Sonderfall waere der Buffer bei hohem Flow oft zu
  burst-lastig und koennte unterfoerdern.

---

## Normale Bedienung

### Normaler Druck

Im Normalfall laeuft das so:

1. Filament steckt im Buffer.
2. Der Druck startet.
3. Das Plugin wartet kurz, bis echte Extruderbewegung sichtbar ist.
4. Erst dann beginnt die automatische Nachfoerderung.

Das ist Absicht. So wird verhindert, dass der Buffer schon in der
Startphase "auf Verdacht" foerdert.

### Filament laden

Das mitgelieferte Makro ist:

```gcode
LOAD_FILAMENT
```

Der Ablauf ist:

1. Buffer foerdert schnell bis kurz vor den Toolhead.
2. Buffer fuellt sich bis zum Sensorsignal.
3. Buffer und Extruder laufen kurz synchron, damit das Filament sauber
   ins Hotend kommt.

Wichtig:

- Diese letzte Synchronphase ist bewusst ein Sonderpfad.
- Dabei kann der Druckkopf bzw. der normale Planner sichtbar warten.
- Das ist fuer LOAD gewollt und kein Widerspruch zum normalen
  AUTO-Druckbetrieb.

### Filament entladen

```gcode
UNLOAD_FILAMENT
```

Das Makro kuemmert sich um:

- Tip-Forming
- optionales Abkuehlen der Spitze
- synchronen Rueckzug ueber den Extruder
- anschliessenden Rueckzug durch den Buffer

### Buffer manuell fuellen

Wenn Filament am Eingang anliegt und du den Buffer einmal aktiv
vorspannen willst:

```gcode
FORCE_BUFFER_FILL BUFFER=mellow
```

Abbrechen:

```gcode
STOP_BUFFER_FILL BUFFER=mellow
```

### Jam zuruecksetzen

Wenn der Buffer auf JAM steht:

```gcode
CLEAR_JAM
```

oder direkt:

```gcode
BUFFER_CLEAR_JAM BUFFER=mellow
```

---

## Wichtige GCode-Commands

### Alltagsbefehle

| Command | Zweck |
|---|---|
| `BUFFER_AUTO_ON BUFFER=mellow` | AUTO-Betrieb einschalten |
| `BUFFER_AUTO_OFF BUFFER=mellow` | AUTO-Betrieb ausschalten und Lockouts aufraeumen |
| `BUFFER_HALT BUFFER=mellow` | Feeder sofort stoppen |
| `BUFFER_STATE_DUMP BUFFER=mellow` | kompletten Zustand ausgeben |
| `BUFFER_WAIT_IDLE BUFFER=mellow` | warten, bis der Buffer wirklich fertig ist |
| `FORCE_BUFFER_FILL BUFFER=mellow` | Buffer manuell greifen und fuellen |
| `STOP_BUFFER_FILL BUFFER=mellow` | laufenden Fill-/Grip-Vorgang abbrechen |
| `CLEAR_JAM` | JAM-Lockout ueber Wrapper-Makro loesen |

### Direkte Bewegungen

| Command | Zweck |
|---|---|
| `BUFFER_FEED BUFFER=mellow DISTANCE=<mm> SPEED=<mm/s>` | Filament vorwaerts foerdern |
| `BUFFER_RETRACT BUFFER=mellow DISTANCE=<mm> SPEED=<mm/s>` | Filament rueckwaerts foerdern |

Ohne `DISTANCE` laeuft `BUFFER_FEED` als Dauerlauf, bis du ihn stoppst.

### Lade-/Entlade-Bausteine

Diese Befehle sind eher fuer Debug oder eigene Makros gedacht:

| Command | Zweck |
|---|---|
| `BUFFER_LOAD_PHASE1 BUFFER=mellow` | schneller Vorlauf bis kurz vor den Toolhead |
| `BUFFER_LOAD_PHASE3 BUFFER=mellow` | Buffer-Sensorphase beim Laden |
| `BUFFER_LOAD_SYNCED BUFFER=mellow EXTRUDER=extruder DISTANCE=<mm> SPEED=<mm/s>` | finaler synchroner Extruder-Push mit garantiertem UNSYNC/RESTORE |
| `BUFFER_UNLOAD_PHASE3 BUFFER=mellow` | rueckwaerts foerdern bis Eingang frei |
| `BUFFER_SYNC_TO_EXTRUDER BUFFER=mellow EXTRUDER=extruder` | Buffer an Extruder koppeln |
| `BUFFER_UNSYNC BUFFER=mellow` | Buffer wieder entkoppeln |

`BUFFER_LOAD_SYNCED` verwendet ohne DISTANCE/SPEED die konfigurierten
`load_slow_distance`/`load_slow_speed`. Er uebernimmt einen vorhandenen
Macro-Save-Slot und restauriert den urspruenglichen E-Mode auch bei Abbruch;
ohne Slot sichert er den Zustand selbst. EXTRUDER muss der aktive Extruder sein.
Ein fehlgeschlagenes SAVE bricht vor M83 ab; fehlgeschlagenes RESTORE behaelt
den Slot fuer `BUFFER_RESTORE_STATE`.

### Sensoren und Taster

`buffer_sensor_messages: False` in `[buffer_feeder mellow]` unterdrueckt die
normalen HALL1-, HALL2-, HALL3- und Entrance-Wechsel in der Konsole.
Warnungen, JAM, Runout und Stopps bleiben aktiv. Bei ausgeschalteter Ausgabe
schreibt `buffer_debug_events: True` die Wechsel ins Klipper-Log.

```gcode
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=1
BUFFER_SET BUFFER=mellow SENSOR_MESSAGES=0
```

Die Taster werden getrennt von den HALL-Sensoren mit 10 ms entprellt.
Ab 350 ms Halten laeuft der Motor bis zum Loslassen. Ein kurzer Klick bewegt
kein Filament, ausser beim Messen mit `MEASURE_LOAD_START`. Ein Doppelklick
loest nach `triple_click_window` (Standard 1,5 s) einen Puls aus. Der dritte
Klick loest beim Loslassen nur den Burst aus. Der Feed-Burst ist ab Werk aus.

Beim Schnellladen pausiert HALL1 den Vorschub. Bleibt HALL1 30 Sekunden
aktiv, bricht der Vorgang ab und der Restweg wird verworfen. Ohne
Druckkopfsensor das Makro `LOAD_FILAMENT` benutzen. Es gibt den Distanzmodus
explizit mit `ALLOW_DISTANCE=1` frei.

### Laufzeit-Tuning

Wichtiger Sammelbefehl:

```gcode
BUFFER_SET
```

Ohne Argumente zeigt er die aktuellen Laufzeitwerte.

Beispiele:

```gcode
BUFFER_SET DEBUG_EVENTS=1
BUFFER_SET DEBUG_METRICS=1
BUFFER_SET HIGH_FLOW_MM3S=30
BUFFER_SET LEAD_TIME=0.10
BUFFER_SET SPEED=75
```

Wichtige `BUFFER_SET`-Parameter:

| Parameter | Wirkung |
|---|---|
| `CHUNK_MM` | `flush_callback_chunk_mm` aendern |
| `INTERRUPT_CHUNK_MM` | Sicherheits-Sub-Chunk aendern |
| `SPEED` | `feed_speed` aendern |
| `LEAD_TIME` | `lead_time` aendern |
| `MAX_MOVE_CHUNK_MM` | maximale Move-Groesse aendern |
| `SENSOR_MESSAGES` | normale Sensorwechsel in der Konsole an/aus |
| `DEBUG_EVENTS` | Ereignis-Logs an/aus |
| `DEBUG_METRICS` | Metrik-Logs an/aus |
| `STRICT_START_GUARD` | Druckstart-Schutz an/aus |
| `CRITICAL_GUARD_S` | Schutzfenster nach kritischen Aktionen |
| `CONSERVATIVE_MODE` | defensiveren Testmodus aktivieren |
| `HIGH_FLOW_MM3S` | High-Flow-Schwelle aendern |

Wichtig: `BUFFER_SET` ist nicht persistent. Wenn ein Wert gut funktioniert,
musst du ihn anschliessend in `lll.cfg` uebernehmen.

---

## Status und Logs

### Schnellster Gesundheitscheck

```gcode
BUFFER_STATE_DUMP BUFFER=mellow
```

Das ist der beste erste Blick auf:

- aktuellem State
- Sensorlage
- aktiven Guards
- JAM-/RUNOUT-Status
- Debug-Flags

### Wichtige Status-Felder fuer Makros

Zugriff erfolgt ueber:

```jinja
printer["buffer_feeder mellow"].<feld>
```

Die wichtigsten Felder:

| Feld | Bedeutung |
|---|---|
| `state` | aktueller Hauptzustand des Buffers |
| `hall_empty` | HALL3 aktiv |
| `hall_full` | HALL2 aktiv |
| `hall_overflow` | HALL1 aktiv |
| `entrance_detected` | Filament am Eingang erkannt |
| `continuous_feed` | Buffer foerdert gerade aktiv |
| `jam_active` | JAM-Lockout ist aktiv |
| `bang_bang_suspended` | AUTO waehrend Pause unterdrueckt |
| `print_phase` | `inactive`, `guarded`, `active` oder `paused` |
| `critical_action_guard_remaining_s` | Restzeit eines Schutzfensters |
| `synced_to_extruder` | falls der Buffer gerade am Extruder haengt |

### Logs fuer Fehlersuche

Es gibt zwei Ebenen:

1. `buffer_debug_events`
   - fuer Entscheidungen
   - warum ein Submit gemacht oder ausgelassen wurde
2. `buffer_debug_metrics`
   - fuer Messwerte
   - Sensorzonen, Extruderverbrauch, Timing, High-Flow-Lage

Beides landet direkt im `klippy.log`.

Empfohlener Ablauf:

1. Fehler reproduzieren
2. `BUFFER_SET DEBUG_EVENTS=1`
3. falls noetig zusaetzlich `BUFFER_SET DEBUG_METRICS=1`
4. Test wiederholen
5. danach wieder abschalten

---

## Typische Probleme

### Der Druckkopf pausiert waehrend `LOAD_FILAMENT`

Das ist bei diesem Workflow erwartbar.

Grund:

- `LOAD_FILAMENT` benutzt in Phase 3 bewusst
  `BUFFER_SYNC_TO_EXTRUDER` und danach `BUFFER_UNSYNC`
- fuer diese Trapq-Umschaltung muss Klipper intern flushen
- das kann sichtbar wie eine kurze Pause wirken

Wichtig ist die Unterscheidung:

- im normalen AUTO-Druckbetrieb unerwuenscht
- bei explizitem LOAD/UNLOAD bewusst akzeptiert

### Der Buffer foerdert beim Druckstart zu frueh

Dafuer gibt es heute den `strict_print_start_guard`.

Pruefen:

- `strict_print_start_guard: True`
- `print_phase` in `BUFFER_STATE_DUMP`
- `buffer_debug_events`

### Der Buffer foerdert bei hohem Flow nicht schnell genug

Dann sind vor allem diese Punkte relevant:

- `feed_speed`
- `min_feed_floor`
- `feed_speed_gain`
- `flush_callback_chunk_mm`
- `interrupt_chunk_mm`
- `high_flow_mm3s_threshold`
- reale Mechanik und Kalibrierung

Fuer die aktuelle Logik ist der kritische Bereich besonders um
`24 mm^3/s` und darueber relevant.

### Serientests fuer Baselines

Fuer systematische Versuche liegt im Repo ein Host-Tool:

`tools/buffer_baseline_suite.py`

Damit kannst du:

- eine komplette Multi-Case-Testdatei erzeugen
- mehrere Flow-Stufen und mehrere Tuning-Werte automatisch durchfahren
- das resultierende `klippy.log` spaeter in CSV/JSON auswerten

Beispiel Generator:

```bash
python3 tools/buffer_baseline_suite.py generate \
  --flows 24 30 40 \
  --feed-speed-gains 1.10 1.20 \
  --min-feed-floors 10 12 \
  --high-flow-thresholds 20 24 \
  --speeds 100 \
  --durations 60
```

Default-Ausgabe:

- G-Code: `~/printer_data/gcodes/buffer_baseline_suite.gcode`
- Manifest: `~/printer_data/config/buffer_baseline_suite_manifest.csv`

Die erzeugte G-Code-Datei ruft pro Fall `BUFFER_BASELINE_RUN` auf und
schreibt pro Fall stabile Benchmark-Marker ins `klippy.log`:

- `BFX_SUITE_START` / `BFX_SUITE_END`
- `BFX_CASE_START` / `BFX_CASE_END`
- `BFX_MEASURE_START` / `BFX_MEASURE_END`

`BUFFER_BASELINE_RUN` bringt den Buffer vor dem eigentlichen Messlauf
zuerst automatisch in eine neutrale Sensorzone (nicht H3, nicht H2,
nicht H1) und startet erst danach die timed Extrusion.

Beispiel Auswertung:

```bash
python3 tools/buffer_baseline_suite.py analyze \
  --log ~/printer_data/logs/klippy_real.log
```

Default-Ausgabe der Auswertung:

- Summary: `~/printer_data/config/buffer_baseline_summary.csv`
- Samples: `~/printer_data/config/buffer_baseline_samples.csv`
- JSON: `~/printer_data/config/buffer_baseline_summary.json`

Die Summary zeigt unter anderem:

- wie oft der Buffer am `min_feed_floor` hing
- ob `target_speed` sichtbar ueber den Floor kam
- H3/H2/H1-Haeufigkeiten
- High-Flow-Anteile
- Log-Fehler wie `Invalid sequence`, `Exception in flush_handler`,
  `Timer too close`

Falls die Makro-Version Messmarker `BFX_MEASURE_START` /
`BFX_MEASURE_END` schreibt, wertet das Tool nur noch die eigentliche
Messphase aus und ignoriert die Vorbereitungsbewegung.

### "Exception in flush_handler" oder "Invalid sequence"

Dann zuerst das `klippy.log` sichern, bevor du neu startest.

Wichtige Marker:

- `Exception in flush_handler`
- `stepcompress ... Invalid sequence`
- `Timer too close`
- der Python-Traceback direkt davor

Die Shutdown-Meldung in Mainsail ist meistens nur das Ende der Kette,
nicht die eigentliche Ursache.

### Plugin startet nicht wegen `motion_queuing`

**Was bedeutet dieser Fehler einfach gesagt?**
Damit der Buffer parallel zum Druckkopf foerdern kann, ohne den Druckkopf
auszubremsen, nutzt das Plugin die interne Klipper-Schnittstelle
`motion_queuing`. Ist dein Klipper zu alt oder stammt es von einem
Hersteller-Fork ohne diese Schnittstelle, bricht Klipper beim Start ab.

Je nach exakter Fehlermeldung greift einer dieser drei Faelle:

1. **`buffer_feeder requires Klipper's motion_queuing module` bzw. `Unable to load module 'motion_queuing'` (haeufigster Fall)**
   - **Ursache:** In deiner Klipper-Installation fehlt die Datei `klippy/extras/motion_queuing.py` komplett. Das passiert fast immer bei **veraltetem Mainline-Klipper** (z. B. v0.12), **RatOS v2.1.x** (`Rat-OS/klipper`), einem **Hersteller-Fork** (z. B. vorinstalliertes Klipper auf Creality, Qidi, Sovol, Elegoo oder aelteren BTT-/Fly-Images) oder aelterem **Kalico** (bis `v2026.09.00`).
   - **Loesung:** Auf **aktuelles offizielles Mainline-Klipper** aktualisieren. Auf geschlossenen Hersteller-Forks ohne `motion_queuing` startet dieses Plugin nicht; **Kalico** ist derzeit ebenfalls nicht offiziell unterstuetzt/getestet (auch neuere Staende ab `v2026.10.00` weichen u. a. bei Modul-/Import-Interna von Mainline-Klipper ab).

2. **`buffer_feeder requires a newer motion_queuing API. Missing: ...`**
   - **Ursache:** `motion_queuing` ist zwar vorhanden, aber ein aelterer Zwischenstand ohne alle benoetigten Funktionen (`allocate_trapq`, `lookup_trapq_append`, `check_step_generation_scan_windows`, `note_mcu_movequeue_activity`).
   - **Loesung:** Mainline-Klipper weiter aktualisieren.

3. **`use_flush_callback_bang_bang requires Klipper's motion_queuing.register_flush_callback() API` (oder `can_add_trapq=True`)**
   - **Ursache:** `motion_queuing` existiert, ist aber zu alt fuer den modernen Druckpfad, den `lll.cfg` mit `use_flush_callback_bang_bang: True` aktiviert.
   - **Loesung:** Am besten Mainline-Klipper aktualisieren. **Nur in diesem 3. Fall** kannst du als voruebergehenden Test in `lll.cfg` auf `use_flush_callback_bang_bang: False` umstellen (aelterer Timer-Pfad; hilft **nicht** bei Fall 1 oder 2).

**Sonderfall RatOS v2.1.x & haeufige Fragen dazu:**

- **Warum hilft ein RatOS-Update aktuell nicht?** Auch aktuelles **RatOS v2.1.x** pinnt bewusst den eigenen Fork `Rat-OS/klipper` (`ratos/v2.1.x`, Klipper `v0.12.0-402` + eigene `bed_mesh`/`gcode_macro`-Patches) ohne `motion_queuing.py`.
- **Kann man `motion_queuing.py` einfach in Klipper v0.12 kopieren?** **Nein.** `motion_queuing.py` ist kein eigenstaendiges Plugin, sondern der in Klipper v0.13 ausgegliederte Kern-Scheduler (eng verzahnt mit `toolhead.py`, `stepper.py`, `mcu.py` und dem C-Code in `chelper`). Ein einfaches Mitliefern oder Kopieren funktioniert technisch nicht.
- **Kann man in RatOS v2.1 einfach Mainline-Klipper drueberinstallieren?** **Nicht empfohlen.** RatOS-Konfigurationen (z. B. `split_delta_z = 0.001` und `log_points = False` in `[bed_mesh]`) sowie RatOS-Extensions (`ratos_hybrid_corexy`, `ratos_dual_carriage_extras`, `ratos_homing`, `beacon_*`) sind gegen den RatOS-v0.12-Fork gebaut und koennen auf Mainline-Klipper v0.13 brechen. Wenn du es testen willst, nutze dafuer besser ein separates SD-Image statt der laufenden RatOS-Installation.
- **Standard-Mainline-Drucker (z. B. Voron 2.4):** Du brauchst **keine** RatOS-Patches in deinem Mainline-Klipper — bleibe einfach bei unveraendertem Mainline-Klipper, damit Moonraker-Updates sauber bleiben.

**Schnell-Check auf deinem Drucker-Host (per SSH):**

```bash
ls ~/klipper/klippy/extras/motion_queuing.py
grep -n "can_add_trapq" ~/klipper/klippy/extras/motion_queuing.py
git -C ~/klipper log -1 --oneline
```

Wenn du Hilfe im Issue/Chat suchst, haenge bitte immer diese drei Dinge an:
- die **exakte Fehlermeldung** aus Mainsail/Fluidd
- deine `klippy.log`
- die Ausgabe von `git -C ~/klipper log -1 --oneline` (bzw. Info, ob Hersteller-Firmware/Kalico laeuft)

### Sensoren wirken invertiert

Dann zuerst:

- Pinbelegung pruefen
- `^!`-Konvention in `lll.cfg` nicht blind aendern
- `BUFFER_STATE_DUMP BUFFER=mellow` waehrend du den Arm haendisch bewegst

### Jam-Detection ist zu empfindlich

Anpassen:

- `jam_clog_dwell_time`
- `jam_clog_extrude_min`
- `jam_supply_dwell_time`

Oder komplett deaktivieren:

```ini
jam_detection_enabled: 0
```

---

## Technischer Anhang

Dieser Abschnitt ist bewusst kurz und soll die Architektur nur so weit
erklaeren, dass man ihr Verhalten versteht.

### 1. Normaler Druckpfad

Im normalen Druckbetrieb:

- hat der Buffer seine eigene Trapq
- darf der Buffer parallel zum Druckkopf arbeiten
- wird `SYNC_TO_EXTRUDER` nicht benutzt
- soll `flush_step_generation()` den Druckkopf nicht ausbremsen

Mit der mitgelieferten Config ist das der Standardpfad.

### 2. LOAD/UNLOAD-Sonderpfad

Beim Laden und Entladen ist das anders:

- Buffer und Extruder werden bewusst gekoppelt
- das ist mechanisch sauberer fuer Hotend-Einzug und Tip-Forming
- dafuer ist eine sichtbare Pause des normalen Druckpfads akzeptiert

### 3. Druckstart-Schutz

Das Plugin unterscheidet heute zwischen:

- Druck laeuft formal
- echte Extrusion hat wirklich begonnen
- Buffer darf wirklich nachfoerdern

Darum existiert `print_phase` und der Start-Guard.

### 4. High-Flow-Korrektur

Der Buffer arbeitet nicht nur mit den Sensoren, sondern auch mit dem
gemessenen Extruderverbrauch. Das ist besonders wichtig bei hoeheren
Durchsaetzen, weil dort ein reines HALL3-"an/aus" zu spaet oder zu
aggressiv reagieren kann.

### 5. Harte Grenzen

Das Projekt kann viel, aber nicht alles:

- kein automatischer Farbwechsler / MMU fuer 1 Druckkopf (Multi-Buffer ist fuer 1 Buffer pro eigenem Extruder gedacht, z. B. IDEX oder Toolchanger -- nicht fuer automatische Farbwechsel am selben Extruder)
- keine persistente automatische Kalibrierung
- keine Encoder-basierte Schlupferkennung
- Abhaengigkeit von aktueller Mainline-Klipper-API (`motion_queuing`)

---

## Firmware flashen

Kurzfassung:

1. Katapult-Bootloader flashen
2. Klipper-Firmware mit passendem Offset bauen
3. `serial:` in `[mcu LLL_PLUS]` auf dein Device setzen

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

- Originale Konfigurationsidee von
  [@ss1gohan13](https://github.com/ss1gohan13)
- Hardware und Ausgangsfirma:
  [Mellow 3D](https://github.com/mellow-3d) und
  [Fly3DTeam](https://github.com/Fly3DTeam/Buffer)
- Referenz fuer Klipper-Patterns:
  [Happy Hare](https://github.com/moggieuk/Happy-Hare)
- Katapult:
  [Arksine](https://github.com/Arksine)
- Klipper-Team

---

## Lizenz

Dieses Repo liegt unter der GNU GPL v3. Siehe [LICENSE](LICENSE).
