"""Only the entry point is guaranteed to have a link after a Moonraker pull."""
import importlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
import stepper

from helpers import build_feeder


@pytest.mark.parametrize('arity,expected', [(1, (b'x',)), (3, (1., 0., 0.))])
def test_klipper_cartesian_axis(arity, expected, monkeypatch):
    lib = SimpleNamespace(cartesian_stepper_alloc=object())

    def typeof(fn):
        assert fn is lib.cartesian_stepper_alloc
        return SimpleNamespace(args=('double',) * arity)

    monkeypatch.setattr(stepper.chelper, 'get_ffi', lambda: (SimpleNamespace(typeof=typeof), lib))
    _, feeder = build_feeder()
    assert feeder.stepper.itersolve == ('cartesian_stepper_alloc', *expected)


def test_unknown_cartesian_signature_fails_before_motion(monkeypatch):
    ffi = SimpleNamespace(typeof=lambda fn: SimpleNamespace(args=('unknown',) * 2))
    lib = SimpleNamespace(cartesian_stepper_alloc=object())
    monkeypatch.setattr(stepper.chelper, 'get_ffi', lambda: (ffi, lib))
    with pytest.raises(ValueError, match='cartesian_stepper_alloc'):
        build_feeder()


@pytest.mark.skipif(os.name == 'nt', reason='Klipper uses Linux symlinks')
def test_moonraker_update_requires_only_original_entry_link(tmp_path, monkeypatch):
    extras = tmp_path / 'upgrade_extras'
    extras.mkdir()
    (extras / '__init__.py').touch()
    source = Path(__file__).resolve().parents[1] / 'klipper_extras'
    (extras / 'buffer_feeder.py').symlink_to(source / 'buffer_feeder.py')
    (extras / '_buffer_config.py').write_text('raise RuntimeError("stale sidecar")')
    monkeypatch.syspath_prepend(str(tmp_path))
    plugin = importlib.import_module('upgrade_extras.buffer_feeder')
    assert callable(plugin.load_config_prefix)
    for name in ('config', 'motion', 'sensors', 'workflows'):
        module = sys.modules[plugin.__name__ + '._buffer_' + name]
        assert Path(module.__file__).resolve().parent == source
