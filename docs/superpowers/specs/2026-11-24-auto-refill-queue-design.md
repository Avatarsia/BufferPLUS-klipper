# AUTO-Nachfuellung mit lokalem HALL2-Stopp

HALL3 startet einen Nachfuellzyklus. Der Buffer foerdert bis HALL2, auch wenn HALL3 zwischendurch freigegeben wird. Ab der physischen HALL2-Flanke darf der Buffer-Stepper in Summe hoechstens 3 mm weiterfoerdern. HALL1 bleibt die Ueberfuellsicherung. Die Freigabe fuer hoehere Durchsaetze erfolgt anhand gemessener Foerderung und Stoppstrecke.

## Queue und Sensorpfad

- Der bisherige Ein-Chunk-Vorschlag bindet die naechste Einplanung an das physische Ende des letzten Chunks. Bei 3 mm, 32 mm/s Spitze, 1.000 mm/s² und 120 ms neuem Vorlauf ergibt sich selbst ohne weitere Wartezeit nur 12,21 mm/s mittlere Foerderung. Bei 12,7 mm/s Druckverbrauch kann der Buffer so keinen Fuellstand aufbauen.
- Klippers Button-Pfad meldet dem Host die Empfangszeit des Berichts. Sampling, Uebertragung und Reactor-Dispatch liegen vor dem Host-Stopp. Eine verbleibende Queue-Distanz am Host reicht daher als Beleg fuer die 3-mm-Grenze ab der physischen Flanke nicht aus.
- Erster Umsetzungsschritt ist ein isolierter Versuch mit Klippers MCU-Endstop und `stepper_stop_on_trigger`. HALL2 und Buffer-Stepper liegen in `lll.cfg` auf `LLL_PLUS`. Der Trigger muss ausschliesslich den Buffer-Stepper stoppen. HALL2 muss vor jedem Start geprueft und auf der MCU scharf sein. Pin-Eigentuemerschaft, laufende Sensormeldungen und Unterstuetzung auf der installierten Klipper-Version im Versuch pruefen.
- Klippers Firmware verwirft beim Trigger die Stepper-Queue und setzt eine Reset-Sperre. Vor dem erneuten Scharfschalten muss die Host-Seite alle alten Submits sperren, den tatsaechlichen Schrittstand uebernehmen und Trapq, itersolve und stepcompress sauber neu verankern. Wartende Klipper-Aufrufe gehoeren in den Reactor. Der Flush-Callback bleibt frei von blockierenden Aufrufen. Falls dieser Ablauf die separate Buffer-Queue oder den Druck-Takt verletzt, bleibt der bestehende Pfad aktiv, bis ein eigener lokaler Stopp-Pfad nachgewiesen ist.
- Mit nachgewiesenem lokalem Stopp darf die Buffer-Queue genug Vorlauf fuer lueckenarme Foerderung halten. Die Segmente bleiben bei hoechstens 3 mm. Fuer 70 mm³/s bei 1,75 mm Filament sind 29,10 mm/s mittlere Foerderung erforderlich. Dafuer muss der Feeder ueber Segmentgrenzen hinweg Geschwindigkeit halten koennen.

## Nachfuellzyklus und JAM

- `buffer_modulator.py` speichert den Nachfuellbedarf ab gueltigem HALL3 bei aktivem Verbrauch. HALL3-Fall und -Wiederanstieg starten keinen neuen Zyklus. HALL2 beendet ihn. PAUSE, HALT, RUNOUT, OVERFLOW und Verlassen von AUTO loeschen den aktiven Zyklus.
- `buffer_streaming.py` und der Anbindungscode in `buffer_feeder.py` trennen Nachfuellbedarf, geplante Bewegungen und den tatsaechlich auf der MCU ausgefuehrten Foerderweg. Waehrend einer Extrusionspause werden keine neuen Bewegungen allein aus einem gespeicherten Nachfuellbedarf eingeplant.
- `JAM SUPPLY` bewertet einen laufenden Nachfuellversuch. `buffer_feeder.py` bzw. der Fault-Pfad zaehlt die auf der MCU ausgefuehrte Soll-Foerderung ab Zyklusstart und zieht den Extruderverbrauch im selben Fenster ab. Erreicht der Buffer trotz ausreichend geplantem und ausgefuehrtem Foerderueberschuss HALL2 nicht, meldet er `JAM SUPPLY`. Reicht die Foerderleistung bereits rechnerisch nicht fuer den Verbrauch, meldet er fehlende Foerderreserve als eigenen Zustand. Der Schrittdatenvergleich belegt keine reale Filamentbewegung bei Schlupf. HALL1/OVERFLOW und der vorhandene HALL2-CLOG-Guard bleiben aktiv.

## Abnahme

1. Sensorfolge HALL3 an/aus/an, HALL2 an: Nachfuellen bleibt bis HALL2 aktiv. Nach dem Stopp braucht es frischen HALL3-Demand. Pause und Wiederanlauf ohne alte Chunks testen.
2. HALL2 kurz vor, auf und kurz nach Segmentgrenzen bei gefuellter Queue ausloesen. Vor und nach der Flanke ausgefuehrte Schritte messen. Der Nachlauf muss je Fall hoechstens 3 mm betragen. HALL1, COMMS-Timeout und verlorenen Triggerbericht separat pruefen.
3. Mehrere Stopps und Neustarts mit echtem Klipper-C-Step-Generator pruefen. Keine alten Steps nach Reset, kein Ruecksprung der Step-Clock, kein zusaetzlicher Flush der Druckkopf-Queue. Der Python-Twin allein ersetzt diesen Test nicht.
4. Niedrigen Durchsatz von rund 7 mm³/s aus dem Log und 30,55 mm³/s (12,7 mm/s Filament) absichern. Danach 40, 50, 60 und 70 mm³/s testen. Je Stufe HALL2-Erreichen, Nachlauf und reale Foerderrate am Drucker bestaetigen.

## Komponentenversuche

```sh
bash tools/verify_hall2_mcu_stop.sh /path/to/klipper
python tools/verify_hall2_host_reanchor.py --klipper-path /path/to/klipper
```

- MCU-C mit simulierten Pins, Timern und ohne seriellen Transport. Vier Stopps mit alter Queue pruefen, dass nur der Buffer-Stepper stoppt, spaete Steps bis zum Reset verworfen werden und neue Steps nach dem Reset wieder laufen.
- Host-C mit vorgegebener Haltposition. Vier Triggerzeitpunkte pruefen das Verwerfen alter Trapq-Moves und exakt 1.500 neue Steps fuer den folgenden 3-mm-Chunk.
- Der Host-C-Test prueft auch das implementierte 18-mm-Profil aus sechs 3-mm-Segmenten. Bei 32 mm/s Spitze und 1.000 mm/s² sind 18 mm in 0,5945 s eingeplant. Das entspricht lueckenlos rund 72,8 mm³/s bei 1,75 mm Filament. Reale Flush-Abstaende sind darin nicht enthalten.
- Die beiden Versuche laufen getrennt. Die Abnahme erfordert noch den gekoppelten Host/MCU-Transport, die tatsaechliche Pin-Konfiguration und eine Nachlaufmessung am Buffer. Der vorhandene Python-Twin implementiert `stepper_stop_on_trigger` und `trsync` derzeit nicht.

## Konfiguration des implementierten Pfads

- `auto_refill_mcu_stop` bleibt standardmaessig deaktiviert. Es setzt `use_flush_callback_bang_bang` voraus und verlangt HALL2 und Buffer-Stepper auf derselben MCU.
- `auto_refill_jam_surplus_mm` ist bei Aktivierung erforderlich. Den Filamentweg von HALL3 bis HALL2 mit dem eigenen Aufbau bestimmen. Dieser Wert ist die geforderte rechnerische Foerderreserve vor einer `JAM SUPPLY`-Meldung.
- Vor der Aktivierung die oben beschriebene Hardware-Abnahme durchfuehren. `JAM HALL2_STOP` sperrt Buffer-Bewegungen bis zum Klipper-Neustart.
