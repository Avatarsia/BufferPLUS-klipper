"""Klipper-Aufrufvertrag fuer cartesian_stepper_alloc.

Wurzel
------
Klipper-Commit `f7e0207c` (Kevin O'Connor, 25.11.2026, erstmals nach v0.14.0)
— „kin_cartesian: Use cartesian_stepper_alloc() for all cartesian like axes" —
hat die Signatur umgestellt:

    -cartesian_stepper_alloc(char axis)                 // 'x' / 'y' / 'z'
    -    if (axis == 'x') { ... } else if (axis == 'y') { ... }
    +cartesian_stepper_alloc(double a_x, double a_y, double a_z)
    +    cartesian_stepper_set_coeffs(&cs->sk, a_x, a_y, a_z);

Die Extension rief weiterhin mit `b'x'`. Auf Klipper `v0.14.0-17-g9ef7a5b0`
(Zeilennummern der Installation, auf der das Log entstand):

    File ".../klippy/extras/buffer_feeder.py", line 163, in __init__
      self.stepper.setup_itersolve('cartesian_stepper_alloc', b'x')
    File ".../klippy/stepper.py", line 76, in setup_itersolve
      sk = ffi_main.gc(getattr(ffi_lib, alloc_func)(*params), ffi_lib.free)
    TypeError: 'struct stepper_kinematics *(*)(double, double, double)'
               expects 3 arguments, got 1

Die Ausnahme fliegt in `load_config_prefix`, also beim Laden der Konfiguration.
Klippy bricht beim Connect ab — der Drucker startet nicht, noch bevor irgendeine
Bewegung stattfindet. Hardware-Beleg: klippy.log 2026-12-16 07:18:19.

Warum die Suite das nicht sah
-----------------------------
`FakePrinterStepper.setup_itersolve` nahm genau ein Achsen-Argument entgegen
(`alloc_name, axis`) und war damit grosszuegiger als Klipper. Der Fake konnte
den Vertragsbruch gar nicht sehen. Dieselbe Klasse wie der frueher gefundene
`getfloat`-Fidelity-Fehler: ein Fake, der mehr erlaubt als das Original,
verbirgt echte Fehler statt sie zu melden.

Der Fake bildet jetzt die cffi-Pruefung nach. Damit schlaegt eine Rueckkehr zur
alten Form sofort fehl — und zwar in jedem Test, der einen BufferFeeder baut,
nicht nur hier.

Vorlage fuer die neue Form steht in Klipper selbst — unser Fall ist ein
einzelner Stepper auf einer eigenen Achse, exakt wie `manual_stepper`:

    manual_stepper.py:33  self.rail.setup_itersolve(
                              'cartesian_stepper_alloc', 1., 0., 0.)
    force_move.py:40      ffi_lib.cartesian_stepper_alloc(1., 0., 0.)

`b'x'` entspricht damit `1., 0., 0.`: der alte `axis == 'x'`-Zweig hat genau
diesen Koeffizientenvektor gesetzt, die Umstellung ist semantisch neutral.

NOT-TO-DO
---------
Nicht den Fake wieder aufweichen, um "aeltere Klipper-Versionen zu
unterstuetzen". Die Extension laeuft gegen genau eine installierte
Klipper-Version; ein Fake, der beide Formen akzeptiert, haette diesen Ausfall
erneut durchgelassen.
"""

import pytest

from fakes_klipper import FakeConfig, FakePrinter, FakePrinterStepper
from klipper_extras import buffer_feeder


def make_feeder():
    printer = FakePrinter()
    printer.fire_event('klippy:connect')
    return buffer_feeder.BufferFeeder(FakeConfig(printer=printer))


# ---------------------------------------------------------------------------
# 1 — Kern: der Feeder benutzt die Achsvektor-Form
# ---------------------------------------------------------------------------

def test_feeder_benutzt_die_achsvektor_form():
    feeder = make_feeder()

    assert feeder.stepper.itersolve == (
        'cartesian_stepper_alloc', 1.0, 0.0, 0.0), (
        "Aufruf entspricht nicht Klippers Signatur seit f7e0207c: %r"
        % (feeder.stepper.itersolve,))


# ---------------------------------------------------------------------------
# 2 — Der Fake deckt die alte Zeichen-Form auf, statt sie zu schlucken
# ---------------------------------------------------------------------------

def test_fake_lehnt_die_alte_zeichen_form_ab():
    """Regressionswaechter gegen die Fidelity-Luecke: haette der Fake das
    frueher geprueft, waere der Ausfall vom 16.12.2026 in der Suite
    aufgeschlagen statt erst auf dem Drucker."""
    stepper = FakePrinterStepper(FakeConfig())

    with pytest.raises(TypeError, match="expects 3 arguments"):
        stepper.setup_itersolve('cartesian_stepper_alloc', b'x')


# ---------------------------------------------------------------------------
# 3 — Auch eine falsche Anzahl Koeffizienten faellt auf
# ---------------------------------------------------------------------------

def test_fake_lehnt_falsche_argumentzahl_ab():
    stepper = FakePrinterStepper(FakeConfig())

    with pytest.raises(TypeError, match="expects 3 arguments"):
        stepper.setup_itersolve('cartesian_stepper_alloc', 1.0, 0.0)


# ---------------------------------------------------------------------------
# 4 — Andere Allokatoren bleiben unberuehrt (enger Scope)
# ---------------------------------------------------------------------------

def test_fremde_allokatoren_werden_nicht_geprueft():
    """Die Pruefung gilt nur cartesian_stepper_alloc. Andere Allokatoren
    haben andere Signaturen; der Fake soll sie nicht erfinden."""
    stepper = FakePrinterStepper(FakeConfig())

    stepper.setup_itersolve('extruder_stepper_alloc')

    assert stepper.itersolve == ('extruder_stepper_alloc',)
