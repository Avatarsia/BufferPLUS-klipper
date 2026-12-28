"""Real Git and Bash, isolated printer directories and stub services."""

import configparser
import os
from pathlib import Path
import shutil
import subprocess

import pytest


pytestmark = pytest.mark.skipif(os.name != "posix", reason="Linux printer script")
ROOT = Path(__file__).resolve().parents[1]
LEGACY = (
    "refactor/cleanup-all-phases",
    "refactor/reduce-codebase-50pct",
    "fix/auto-chunk-throughput",
    "fix/pr60-watchdog",
)


class Printer:
    def __init__(self, base):
        self.remote = base / "origin"
        self.repo = base / "local clone"
        self.extras = base / "klipper/klippy/extras"
        self.cfg = base / "printer_data/config/lll.cfg"
        self.macros = self.cfg.with_name("lll_macros.cfg")
        self.moon = self.cfg.with_name("moonraker.conf")
        self.calls = base / "calls"
        commands = base / "bin"
        commands.mkdir()
        for cmd, body in {
            "sudo": 'exec "$@"',
            "curl": 'echo rollover >> "$HOME/calls"',
            "systemctl": 'echo "$@" >> "$HOME/calls"',
        }.items():
            path = commands / cmd
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        self.env = {
            "HOME": str(base),
            "PATH": f"{commands}:/usr/bin:/bin",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "Printer",
            "GIT_CONFIG_KEY_1": "user.email", "GIT_CONFIG_VALUE_1": "test@example.org",
        }
        self.extras.mkdir(parents=True)
        self.cfg.parent.mkdir(parents=True)
        self.remote.mkdir()
        self.git(self.remote, "init", "-b", "main")
        self.git(self.remote, "config", "uploadpack.allowFilter", "true")
        for name in ("update.sh", "install.sh", "tools/migrate_update_config.py",
                     "tools/printer.sparse", "tools/printer_checkout.sh",
                     "lll.cfg", "lll_macros.cfg"):
            (self.remote / name).parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / name, self.remote / name)
        (self.remote / "update.sh").chmod(0o755)
        (self.remote / "klipper_extras").mkdir()
        (self.remote / "klipper_extras/buffer_feeder.py").touch()
        self.publish()
        for branch in LEGACY:
            self.git(self.remote, "branch", branch)

    def git(self, cwd, *args):
        return subprocess.check_output(
            ["git", *args], cwd=cwd, env=self.env, text=True, timeout=15
        ).strip()

    def publish(self):
        self.git(self.remote, "add", ".")
        self.git(self.remote, "commit", "-m", "release")

    def clone(self, branch="main", *options):
        self.git(self.remote, "clone", "-b", branch, *options,
                 self.remote.as_uri(), str(self.repo))

    def update(self, success=True):
        result = subprocess.run(
            ["./update.sh"], cwd=self.repo, env=self.env, text=True,
            capture_output=True, timeout=20,
        )
        assert (result.returncode == 0) == success, result.stdout + result.stderr
        return result

    def install(self, success=True):
        (self.extras / "motion_queuing.py").write_text(
            "def allocate_trapq(): pass\ndef lookup_trapq_append(): pass\n"
            "def check_step_generation_scan_windows(): pass\n"
            "def note_mcu_movequeue_activity(): pass\n"
            "def register_flush_callback(can_add_trapq=True): pass\n")
        result = subprocess.run(
            ["bash", "./install.sh"], input="y\n", cwd=self.repo, env=self.env,
            text=True, capture_output=True, timeout=20)
        assert (result.returncode == 0) == success, result.stdout + result.stderr
        return result


@pytest.fixture
def printer(tmp_path):
    return Printer(tmp_path)


@pytest.mark.parametrize("branch", LEGACY)
def test_single_branch_switch_and_future_pull(printer, branch):
    p = printer
    p.clone(branch, "--single-branch", "--depth=1")
    old = p.git(p.repo, "rev-parse", "HEAD")
    p.update()
    assert p.git(p.repo, "branch", "--show-current") == "main"
    assert p.git(p.repo, "rev-parse", "--abbrev-ref", "@{u}") == "origin/main"
    assert p.git(p.repo, "rev-parse", branch) == old
    assert p.cfg.read_bytes() == (p.repo / "lll.cfg").read_bytes()
    assert p.macros.is_symlink() and p.macros.samefile(p.repo / "lll_macros.cfg")
    assert not p.moon.exists()
    # Simulate retirement of the bridge in the temporary upstream only.
    p.git(p.remote, "branch", "-d", branch)
    (p.remote / "klipper_extras/_new.py").touch()
    p.publish()
    p.git(p.repo, "pull", "--ff-only")
    assert p.git(p.repo, "rev-parse", "HEAD") == p.git(p.remote, "rev-parse", "HEAD")
    p.update()
    assert (p.extras / "_new.py").samefile(p.repo / "klipper_extras/_new.py")
    assert p.git(p.repo, "status", "--porcelain") == ""
    assert not list(p.cfg.parent.glob("*.bak.*"))
    assert p.calls.read_text() == "rollover\nrestart klipper\n" * 2


def test_bootstrap_old_script_after_legacy_branch_retirement(printer):
    p = printer
    script = p.remote / "update.sh"
    current = script.read_bytes()
    script.write_bytes(b"#!/bin/bash\nexit 99\n")
    p.publish()
    p.git(p.remote, "switch", LEGACY[0])
    p.git(p.remote, "merge", "--ff-only", "main")
    p.clone(LEGACY[0], "--single-branch", "--depth=1")
    p.git(p.remote, "switch", "main")
    p.git(p.remote, "branch", "-d", LEGACY[0])
    script.write_bytes(current)
    p.publish()

    p.git(p.repo, "fetch", "--no-tags", "--refmap=", "origin",
          "refs/heads/main:refs/remotes/origin/main")
    p.git(p.repo, "merge", "--ff-only", "--no-overwrite-ignore",
          "refs/remotes/origin/main")
    p.update()
    assert p.git(p.repo, "branch", "--show-current") == "main"
    assert p.git(p.repo, "rev-parse", "--abbrev-ref", "@{u}") == "origin/main"
    p.git(p.repo, "pull", "--ff-only")
    assert p.calls.read_text() == "rollover\nrestart klipper\n"


@pytest.mark.parametrize("edit", [b"", b" "])
def test_exact_old_blob_migrates_once_after_initial_pull(printer, edit):
    p = printer
    # Supply a tiny stand-in for the 39 KB legacy template in the test
    # upstream. No dependency on repository history or host Git paths.
    old = b"[buffer_feeder mellow]\nstep_pin: LLL_PLUS:PC13\n"
    p.cfg.write_bytes(old)
    blob = p.git(p.remote, "hash-object", str(p.cfg))
    p.cfg.write_bytes(old + edit)
    p.clone(LEGACY[0])
    migration = p.remote / "tools/migrate_update_config.py"
    migration.write_text(migration.read_text().replace(
        "49b6e35f383aa8db4fafa51346b3c9f2fdaac16b", blob
    ))
    p.publish()
    p.git(p.remote, "checkout", LEGACY[0])
    p.git(p.remote, "merge", "--ff-only", "main")
    p.git(p.repo, "pull", "--ff-only")
    p.update()
    p.update()
    if edit:
        assert p.cfg.read_bytes() == old + edit
        assert not list(p.cfg.parent.glob("lll.cfg.bak.*"))
    else:
        assert p.cfg.read_bytes() == (p.repo / "lll.cfg").read_bytes() != old
        backup, = p.cfg.parent.glob("lll.cfg.bak.*")
        assert backup.read_bytes() == old


@pytest.mark.parametrize("symlink", [False, True])
def test_custom_pins_and_other_moonraker_sections_unchanged(printer, symlink):
    p = printer
    p.clone(LEGACY[1])
    if symlink:
        p.cfg.symlink_to("custom.cfg")
    custom = b"[buffer_feeder mine]\nstep_pin: PA99\n[gcode_macro LOAD_FILAMENT]\n"
    p.cfg.write_bytes(custom)
    moon = (b"[update_manager other]\r\nprimary_branch: other\r\n"
            b"[update_manager buffer_feeder] # keep\r\n# primary_branch: dev\r\n"
            b"  primary_branch = old-branch  ; keep\r\n"
            b"[update_manager buffer_feeder2]\r\nprimary_branch: elsewhere")
    p.moon.write_bytes(moon)
    assert "Macro-Config" in p.update().stderr
    p.update()
    assert p.cfg.is_symlink() == symlink
    assert p.cfg.read_bytes() == custom
    updated = p.moon.read_bytes()
    check_manager(p, p.moon)
    assert b"  primary_branch = main  ; keep\r\n" in updated
    assert updated.startswith(moon.split(b"  primary_branch")[0])
    assert b"[update_manager buffer_feeder2]\r\nprimary_branch: elsewhere" in updated
    assert b"\n" not in updated.replace(b"\r\n", b"")
    backup, = p.cfg.parent.glob("*.bak.*")
    assert backup.read_bytes() == moon


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_upgrade_only_known_macro_bodies(printer, newline):
    p = printer
    p.clone(LEGACY[1])
    profile = legacy_profile(p)
    profile = profile.replace(b"LLL_PLUS:PC13", b"mine:PD1").replace(
        b"variable_default_temp: 250", b"variable_default_temp: 226")
    profile = profile.replace(b"\n", newline)
    old = profile.replace(b" ALLOW_DISTANCE=1", b"").replace(
        b" DEFAULT_FILAMENT_DIAMETER=", b" FILAMENT_DIAMETER=")
    assert old != profile
    p.cfg.write_bytes(old)
    p.update()
    p.update()
    assert p.cfg.read_bytes() == profile
    backup, = p.cfg.parent.glob("lll.cfg.bak.*")
    assert backup.read_bytes() == old
    custom = old.replace(b"BUFFER_LOAD_FILAMENT ", b"BUFFER_LOAD_FILAMENT SPEED=55 ")
    p.cfg.write_bytes(custom)
    p.update()
    assert p.cfg.read_bytes() == custom.replace(b" FILAMENT_DIAMETER=", b" DEFAULT_FILAMENT_DIAMETER=")
    assert not p.macros.exists()


def legacy_profile(p):
    profile = (p.repo / "lll.cfg").read_bytes().replace(b"\r\n", b"\n")
    macros = (p.repo / "lll_macros.cfg").read_bytes().replace(b"\r\n", b"\n")
    return profile.replace(b"[include lll_macros.cfg]\n", macros)


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_split_preserves_hardware_and_tracks_new_macros(printer, newline):
    p = printer
    p.clone()
    original = legacy_profile(p).replace(b"LLL_PLUS:PC13", b"mine:PD1").replace(
        b"feed_speed: 32", b"load_fast_distance: 723\nfeed_speed: 26").replace(b"\n", newline)
    p.cfg.write_bytes(original)
    p.update()
    expected = original.split(b"[gcode_macro ")[0] + b"[include lll_macros.cfg]" + newline
    assert p.cfg.read_bytes() == expected
    new = (p.remote / "lll_macros.cfg").read_bytes() + b"# next release\n"
    (p.remote / "lll_macros.cfg").write_bytes(new)
    p.publish()
    p.update()
    assert p.macros.read_bytes() == new
    assert p.cfg.read_bytes() == expected
    backup, = p.cfg.parent.glob("*.bak.*")
    assert backup.read_bytes() == original


@pytest.mark.parametrize("action", ["update", "install"])
@pytest.mark.parametrize("kind", ["file", "link", "broken"])
def test_macro_conflict_preserves_local_files_and_services(printer, action, kind):
    p = printer
    p.clone()
    if kind != "file":
        p.macros.symlink_to("user.cfg")
    if kind != "broken":
        p.macros.write_text("custom")
    getattr(p, action)(success=False)
    assert not p.cfg.exists() and not p.calls.exists()
    assert p.macros.is_symlink() == (kind != "file")
    if kind != "broken":
        assert p.macros.read_text() == "custom"


def test_macro_conflict_aborts_before_modifying_existing_profile(printer):
    p = printer
    p.clone()
    original = legacy_profile(p).replace(b"LLL_PLUS:PC13", b"mine:PD1")
    p.cfg.write_bytes(original)
    p.macros.write_text("custom")
    p.update(success=False)
    assert p.cfg.read_bytes() == original and p.macros.read_text() == "custom"
    assert not list(p.cfg.parent.glob("*.bak.*")) and not p.calls.exists()


def test_custom_section_after_macros_stays_inline(printer):
    p = printer
    p.clone()
    original = legacy_profile(p) + b"\n[include local.cfg]\n"
    p.cfg.write_bytes(original)
    p.update()
    assert p.cfg.read_bytes() == original
    assert not p.macros.exists()


def test_legacy_config_symlink_keeps_working(printer):
    p = printer
    p.clone()
    p.cfg.symlink_to(p.repo / "lll.cfg")
    p.update()
    assert p.cfg.is_symlink() and p.cfg.samefile(p.repo / "lll.cfg")
    assert p.macros.samefile(p.repo / "lll_macros.cfg")


def test_legacy_symlink_survives_upgrade_even_when_extension_conflicts(printer):
    p = printer
    new_script = (p.remote / "update.sh").read_bytes()
    new_cfg = (p.remote / "lll.cfg").read_bytes()
    new_macros = (p.remote / "lll_macros.cfg").read_bytes()
    # Model the previous updater's fast-forward and re-exec into the new one.
    (p.remote / "update.sh").write_text(
        "#!/bin/bash\nset -eu\ngit pull --ff-only\nexec bash ./update.sh\n")
    (p.remote / "lll.cfg").write_bytes(new_cfg.split(b"[include lll_macros.cfg]")[0] + new_macros)
    (p.remote / "lll_macros.cfg").unlink()
    p.publish()
    p.clone()
    p.cfg.symlink_to(p.repo / "lll.cfg")
    assert b"[gcode_macro " in p.cfg.read_bytes()
    (p.remote / "update.sh").write_bytes(new_script)
    (p.remote / "lll.cfg").write_bytes(new_cfg)
    (p.remote / "lll_macros.cfg").write_bytes(new_macros)
    p.publish()
    (p.extras / "buffer_feeder.py").write_text("foreign")
    result = p.update(success=False)
    assert "Fremde Datei" in result.stderr
    assert p.cfg.is_symlink() and p.cfg.read_bytes() == new_cfg
    assert p.macros.samefile(p.repo / "lll_macros.cfg")
    assert not p.calls.exists()


def test_install_and_repair_macro_include(printer):
    p = printer
    p.clone()
    config = p.cfg.with_name("printer.cfg")
    config.write_text("[pause_resume]\n[respond]\n")
    p.install()
    assert p.macros.samefile(p.repo / "lll_macros.cfg")
    p.macros.unlink()
    custom = p.cfg.read_bytes().replace(b"feed_speed: 32", b"feed_speed: 26")
    p.cfg.write_bytes(custom)
    p.install()
    assert p.macros.samefile(p.repo / "lll_macros.cfg")
    p.macros.unlink()
    p.update()
    assert p.macros.samefile(p.repo / "lll_macros.cfg")
    assert p.cfg.read_bytes() == custom
    assert config.read_text().count("[include lll.cfg]") == 1
    assert "lll_macros.cfg" not in config.read_text()


def check_manager(p, config):
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#", ";"))
    parser.read(config)
    assert parser.has_section("update_manager")
    manager = parser["update_manager buffer_feeder"]
    assert manager["type"] == "git_repo"
    assert manager["origin"] == "https://github.com/Avatarsia/BufferPLUS-klipper.git"
    assert manager["primary_branch"] == "main"
    assert manager["path"] == str(p.repo)
    assert manager["managed_services"] == "klipper"
    assert "install_script" not in manager


@pytest.mark.parametrize("action", ["install", "update"])
def test_moonraker_setup_then_git_only_update(printer, action):
    p = printer
    p.clone()
    p.env["KLIPPER_SERVICE"] = "klipper-2"
    original = b"[server]\n[update_manager other]\nprimary_branch: dev"
    p.moon.write_bytes(original)
    result = getattr(p, action)()
    assert "Moonraker neu starten" in result.stdout
    check_manager(p, p.moon)
    assert p.moon.read_bytes().startswith(original + b"\n")
    getattr(p, action)()
    backup, = p.moon.parent.glob("moonraker.conf.bak.*")
    assert backup.read_bytes() == original
    hardware = p.cfg.read_bytes().replace(b"LLL_PLUS:PC13", b"mine:PD1")
    p.cfg.write_bytes(hardware)
    macros = p.macros.read_bytes() + b"# next release\n"
    (p.remote / "lll_macros.cfg").write_bytes(macros)
    (p.remote / "klipper_extras/buffer_feeder.py").write_text("# new plugin\n")
    p.publish()
    p.git(p.repo, "pull", "--ff-only")
    assert p.macros.read_bytes() == macros
    assert (p.extras / "buffer_feeder.py").read_text() == "# new plugin\n"
    assert p.cfg.read_bytes() == hardware


@pytest.mark.parametrize("action", ["install", "update"])
def test_moonraker_nested_includes_do_not_duplicate_manager(printer, action):
    p = printer
    p.clone()
    p.moon.write_text("[server]\n[include extras/*.conf] # managed\n")
    extra = p.moon.parent / "extras"
    extra.mkdir()
    (extra / "ui.conf").write_text("[update_manager]\n[include ../buffer.conf]\n")
    section = p.moon.parent / "buffer.conf"
    section.write_text("[update_manager buffer_feeder]\ntype: git_repo\n"
                       f"path: {p.repo}\nprimary_branch: main\nmanaged_services: klipper\n"
                       "origin: https://github.com/Avatarsia/BufferPLUS-klipper.git\n")
    getattr(p, action)()
    assert b"update_manager" not in p.moon.read_bytes()
    assert not list(p.moon.parent.rglob("*.bak.*"))


def test_moonraker_base_in_include_and_existing_config_symlink(printer):
    p = printer
    p.clone()
    p.moon.symlink_to("custom.conf")
    p.moon.write_text("[server]\n[include ui.conf]\n")
    ui = p.moon.parent / "ui.conf"
    ui.write_text("[update_manager]\nrefresh_interval: 48\n")
    p.update()
    assert p.moon.is_symlink()
    assert "[update_manager]" not in p.moon.read_text()
    assert "[update_manager buffer_feeder]" in p.moon.read_text()
    assert ui.read_text() == "[update_manager]\nrefresh_interval: 48\n"
    assert "bereits eingerichtet" in p.update().stdout


@pytest.mark.parametrize("include", ["missing.conf", "moonraker.conf"])
def test_moonraker_unresolved_includes_leave_config_untouched(printer, include):
    p = printer
    p.clone()
    original = f"[server]\n[include {include}]\n"
    p.moon.write_text(original)
    assert "Bitte pruefen" in p.update().stderr
    assert p.moon.read_text() == original
    assert not list(p.moon.parent.glob("*.bak.*"))


def test_moonraker_existing_multi_instance_and_custom_options(printer):
    p = printer
    p.clone()
    p.moon.write_text("[server]\n[update_manager]\nrefresh_interval: 48\n"
                      "[update_manager buffer_feeder]\nmanaged_services: klipper-2 # test\n"
                      "primary_branch: old\npinned_commit: 12345678\n")
    p.install()
    check_manager(p, p.moon)
    assert "managed_services: klipper # test" in p.moon.read_text()
    assert "pinned_commit: 12345678" in p.moon.read_text()
    assert "refresh_interval: 48" in p.moon.read_text()


@pytest.mark.parametrize("section", [
    "[update_manager buffer_feeder]\norigin: https://example.org/other.git",
    "[update_manager buffer_feeder]\ntype: zip",
    "[update_manager buffer_feeder]\npath: ~/another-clone",
    "[update_manager custom_name]\npath: {repo}",
])
def test_preserve_other_moonraker_installations(printer, section):
    p = printer
    p.clone()
    original = "[server]\n[update_manager]\n" + section.format(repo=p.repo)
    p.moon.write_text(original)
    p.update()
    assert p.moon.read_text() == original


@pytest.mark.parametrize("service", ["moonraker", "", "custom"])
def test_moonraker_custom_service_needs_manual_setup(printer, service):
    p = printer
    p.clone()
    original = ("[server]\n[update_manager]\n[update_manager buffer_feeder]\n"
                f"managed_services: {service}\nprimary_branch: old\n")
    p.moon.write_text(original)
    result = p.update()
    assert "managed_services" in result.stderr
    assert "eingerichtet" not in result.stdout
    assert p.moon.read_text() == original


def test_moonraker_ambiguous_multiline_section_remains_untouched(printer):
    p = printer
    p.clone()
    original = ("[server]\nnotes:\n  [update_manager buffer_feeder]\n  example\n"
                "[update_manager buffer_feeder]\nprimary_branch: old\n")
    p.moon.write_text(original)
    assert "Bitte pruefen" in p.update().stderr
    assert p.moon.read_text() == original


def test_moonraker_broken_link_warns_without_overwriting(printer):
    p = printer
    p.clone()
    p.moon.symlink_to("missing.conf")
    assert "Bitte pruefen" in p.update().stderr
    assert p.moon.is_symlink() and not p.moon.exists()


def test_moonraker_override_and_missing_option(printer):
    p = printer
    p.clone()
    p.moon.write_bytes(b"[update_manager other]\nprimary_branch: dev\n")
    p.env["ENABLE_MOONRAKER_UPDATER"] = "0"
    p.update()
    assert p.moon.read_bytes() == b"[update_manager other]\nprimary_branch: dev\n"
    assert not list(p.cfg.parent.glob("*.bak.*"))
    other = p.moon.with_name("custom.conf")
    del p.env["ENABLE_MOONRAKER_UPDATER"]
    p.env["MOONRAKER_CONF"] = str(other)
    other.write_bytes(b"[update_manager buffer_feeder]\n[other]\nprimary_branch: dev")
    p.update()
    check_manager(p, other)
    assert b"[other]\nprimary_branch: dev" in other.read_bytes()


def test_no_overwrite_of_unrelated_extension(printer):
    p = printer
    p.clone()
    existing = p.extras / "buffer_feeder.py"
    existing.write_text("custom")
    p.update(success=False)
    assert existing.read_text() == "custom"
    assert not p.cfg.exists()
    assert not p.calls.exists()


def test_fast_forward_reexecs_new_script_before_install(printer):
    p = printer
    p.clone()
    p.git(p.repo, "checkout", LEGACY[0])
    script = p.remote / "update.sh"
    script.write_text(script.read_text().replace(
        'KLIPPER_SERVICE="${KLIPPER_SERVICE:-klipper}"', "KLIPPER_SERVICE=new"
    ))
    (p.remote / "klipper_extras/_new.py").touch()
    p.publish()
    (p.extras / "_gone.py").symlink_to(p.repo / "klipper_extras/_gone.py")
    unrelated = p.extras / "other.py"
    unrelated.symlink_to("missing.py")
    p.update()
    assert p.calls.read_text() == "rollover\nrestart new\n"
    assert (p.extras / "_new.py").is_symlink()
    assert not (p.extras / "_gone.py").is_symlink()
    assert unrelated.is_symlink()


DEV_FILES = ("README.md", "README.en.md", "tests/test_dev.py", "docs/dev.md",
             "tools/dev.py", "printer_data/printer.cfg", ".understand-anything/meta.json")


def publish_development_files(p, version):
    for name in DEV_FILES:
        path = p.remote / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"{name} {version}")
    p.publish()


def assert_filtered(p):
    missing = p.git(p.repo, "rev-list", "--objects", "HEAD", "--missing=print").splitlines()
    for name in DEV_FILES:
        assert not (p.repo / name).exists()
        assert "?" + p.git(p.remote, "rev-parse", "HEAD:" + name) in missing
    assert p.git(p.repo, "status", "--porcelain") == ""


@pytest.fixture
def sparse_printer(printer):
    version = printer.git(printer.remote, "version").split()[2]
    if tuple(map(int, version.split(".")[:2])) < (2, 35):
        pytest.skip("Printer checkout requires Git 2.35 or later")
    return printer


@pytest.mark.parametrize("mode", ["install", "update", "legacy", "fresh"])
def test_printer_checkout_filters_future_transfers(sparse_printer, mode):
    p = sparse_printer
    publish_development_files(p, 1)
    if mode == "fresh":
        p.clone("main", "--single-branch", "--no-checkout", "--filter=blob:none")
        rules = p.git(p.repo, "show", "HEAD:tools/printer.sparse")
        p.git(p.repo, "sparse-checkout", "set", "--no-cone", *rules.splitlines())
        p.git(p.repo, "checkout", "main")
        assert_filtered(p)
    else:
        p.clone()
    if mode == "legacy":
        p.git(p.repo, "sparse-checkout", "set", "--no-cone", "/*", "!/tests/")
    if mode in ("install", "fresh"):
        p.install()
    else:
        p.update()
    assert all(not (p.repo / name).exists() for name in DEV_FILES)
    saved = p.cfg.read_bytes()
    (p.remote / "lll_macros.cfg").write_text("# new macros")
    publish_development_files(p, 2)
    p.git(p.repo, "pull", "--ff-only")
    assert_filtered(p)
    assert p.macros.read_text() == "# new macros"
    (p.remote / "klipper_extras/buffer_feeder.py").write_text("# new plugin")
    publish_development_files(p, 3)
    p.update()
    assert_filtered(p)
    assert (p.extras / "buffer_feeder.py").read_text() == "# new plugin"
    assert p.cfg.read_bytes() == saved


@pytest.mark.parametrize("mode", ["install", "update", "dirty_install", "old_git"])
def test_keep_development_checkout(printer, mode):
    p = printer
    publish_development_files(p, 1)
    p.clone()
    if mode == "dirty_install":
        (p.repo / "README.md").write_text("local edits")
    elif mode == "old_git":
        git = p.repo.parent / "bin/git"
        git.write_text('#!/bin/sh\nif [ "$1" = version ]; then echo "git version 2.30.2"; '
                       'else exec /usr/bin/git "$@"; fi\n')
        git.chmod(0o755)
    else:
        p.env["ENABLE_SPARSE_CHECKOUT"] = "0"
    if mode in ("install", "dirty_install"):
        p.install()
    else:
        result = p.update()
        if mode == "old_git":
            assert "2.35" in result.stderr
    assert (p.repo / "README.md").read_text() == (
        "local edits" if mode == "dirty_install" else "README.md 1")
    assert (p.repo / "tests/test_dev.py").is_file()
    assert "partialclonefilter" not in p.git(p.repo, "config", "--local", "--list")


def test_main_update_after_sparse_checkout(sparse_printer):
    p = sparse_printer
    p.clone("main", "--single-branch")
    (p.remote / "tests").mkdir()
    (p.remote / "tests/test_file.py").touch()
    p.publish()
    p.env.update(ENABLE_SPARSE_CHECKOUT="1", ROLLOVER_KLIPPY_LOG="0")
    p.update()
    (p.remote / "klipper_extras/_new.py").touch()
    (p.remote / "tests/test_new.py").write_text("# new test")
    p.publish()
    p.update()
    assert not (p.repo / "tests").exists()
    blob = p.git(p.remote, "rev-parse", "HEAD:tests/test_new.py")
    assert "?" + blob in p.git(p.repo, "rev-list", "--objects", "HEAD", "--missing=print")
    assert (p.extras / "_new.py").samefile(p.repo / "klipper_extras/_new.py")
    assert p.calls.read_text() == "restart klipper\n" * 2


@pytest.mark.parametrize("reason", [
    "dirty", "untracked", "staged", "local_commit", "local_main", "unknown",
    "detached", "missing_remote", "config_failure",
])
def test_abort_before_relink_or_services(printer, reason):
    p = printer
    p.clone(LEGACY[0])
    if reason == "dirty":
        (p.repo / "lll.cfg").write_text("edited")
    elif reason in ("untracked", "staged"):
        (p.repo / "custom.cfg").touch()
        if reason == "staged":
            p.git(p.repo, "add", "custom.cfg")
    elif reason in ("local_commit", "local_main"):
        if reason == "local_main":
            p.git(p.repo, "checkout", "main")
        p.git(p.repo, "commit", "--allow-empty", "-m", "private work")
        p.git(p.repo, "checkout", LEGACY[0])
        (p.remote / "new").touch()
        p.publish()
    elif reason == "unknown":
        p.git(p.repo, "checkout", "-b", "my-fork")
    elif reason == "detached":
        p.git(p.repo, "checkout", "--detach")
    elif reason == "missing_remote":
        p.git(p.repo, "remote", "set-url", "origin", "../missing")
    elif reason == "config_failure":
        p.moon.mkdir()
    p.cfg.write_text("custom")
    before = p.git(p.repo, "status", "-sb")
    p.update(success=False)
    if reason != "config_failure":
        assert p.git(p.repo, "status", "-sb") == before
    assert p.cfg.read_text() == "custom"
    assert not list(p.extras.iterdir())
    assert not p.calls.exists()
