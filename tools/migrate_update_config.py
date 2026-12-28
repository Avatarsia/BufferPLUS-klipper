"""Migrate only known BufferPLUS defaults. Never reserialize user INI files."""

import configparser
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


# A pull can already have replaced the template, even in a shallow clone.
OLD_TEMPLATES = {
    "49b6e35f383aa8db4fafa51346b3c9f2fdaac16b",  # cleanup, main, pr60-watchdog
    "56bd6f124bae9711f98608a8b2564a78160546a5",  # reduce-codebase-50pct
    "8d8f4aba507c1dd662615837e5531dd88fc2f75b",  # auto-chunk-throughput
    "68467cee8f20e97d4d3ac578bab5f5c648906779",  # main before the split
}

# The complete suffix starting at _SAVE_E_MODE (LF), including variables,
# comments and any delayed_gcode. Never discard unknown trailing content.
STOCK_MACROS = {
    "abc4bd79067a233a7e80449220d499b75155ba61db292f66a988bcca86ecad12",  # long
    "40f59db2a0bce357610a57b2d8f8831dba87310b5310ae80b3fbc0f202b62dd8",  # long, patched
    "72df8d14b88eb1c4d8b7e7d5804e0b01c210ec6433ff22918093858725597979",  # reduced
    "f800ab6c67c2eab1e1d01ba814235de85bb3ffc05ee000cba5a2b5ab34105162",  # main
}
MACRO_INCLUDE = b"[include lll_macros.cfg]"
HAS_INCLUDE = re.compile(rb"^[ \t]*\[include[ \t]+lll_macros\.cfg\]", re.M)


def replace_config(path, original, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        staged.write_bytes(data)
        shutil.copymode(path, staged)
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=path.name + ".bak.", delete=False
        ) as backup:
            backup.write(original)
        print("[update] Backup:", backup.name)
        if path.is_symlink() or path.read_bytes() != original:
            raise RuntimeError(f"Config changed during update: {path}")
        os.replace(staged, path)
    finally:
        if staged.exists():
            staged.unlink()


# SHA-256 of only the indented gcode body (LF, no trailing whitespace)
# on the old cleanup and reduced branches. Never replace custom code.
OLD_BODIES = {
    b"LOAD_FILAMENT": {
        "bd362e571248990ac737c241ffdf24b9ce9fa5a884069cab23260c2f6ced9a58",
        "4b5b7410a56a73ce83d64af10982b8999b05969d3237155d544ed9277432b86c",
    },
    b"BUFFER_BASELINE_RUN": {
        "b9556ff747d07c5753bcf3d4387d555b331cbf166db5b0ab1b0649f7cbe69b11",
        "05092d9bb37d0042b5cbe179bf67c65c869fb8b793cd6c375e3c30bbc0440813",
    },
}


def migrate_wrappers(data, template):
    for name, known in OLD_BODIES.items():
        pattern = re.compile(
            rb"^\[gcode_macro " + name + rb"\]\r?\n((?:(?!\[).*\n)*?)"
            rb"^gcode:\r?\n((?:[ \t]+[^\n]*(?:\n|$)|\r?\n)+)", re.M)
        old, new = pattern.search(data), pattern.search(template)
        if not old or not new:
            continue
        body = old[2].rstrip()
        if hashlib.sha256(body.replace(b"\r\n", b"\n")).hexdigest() not in known:
            continue
        # Keep user variable values, and never install a wrapper with missing inputs.
        variables = rb"^variable_(\w+):"
        if not set(re.findall(variables, new[1], re.M)) <= set(re.findall(variables, old[1], re.M)):
            continue
        newline = b"\r\n" if b"\r\n" in old[0] else b"\n"
        wrapper = newline.join(new[2].rstrip().splitlines())
        data = data[:old.start(2)] + wrapper + data[old.start(2) + len(body):]
    return data


def link_macros(source, target):
    macros = source.with_name("lll_macros.cfg").resolve()
    if not macros.is_file():
        raise SystemExit(f"Makrovorlage nicht gefunden: {macros}")
    link = target.with_name("lll_macros.cfg")
    if link.is_symlink() and link.exists() and link.samefile(macros):
        return
    if link.exists() or link.is_symlink():
        raise SystemExit(f"Fremde Datei oder Verknuepfung: {link}")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(macros)
    print("[config] Makros:", link, "->", macros)


def split_profile(original, source):
    blob = subprocess.check_output(
        ["git", "hash-object", "--stdin"], input=original
    ).decode().strip()
    if blob in OLD_TEMPLATES:
        return source.read_bytes()
    start = re.search(rb"^\[gcode_macro _SAVE_E_MODE\]\r?$", original, re.M)
    if start:
        suffix = original[start.start():].replace(b"\r\n", b"\n")
        if hashlib.sha256(suffix).hexdigest() in STOCK_MACROS:
            newline = b"\r\n" if start[0].endswith(b"\r") else b"\n"
            return original[:start.start()] + MACRO_INCLUDE + newline
    print("[update] Eigene lll.cfg beibehalten. Individuelle Macro-Config "
          "mit lll_macros.cfg abgleichen, eigene Pins beibehalten.", file=sys.stderr)
    return migrate_wrappers(original, source.with_name("lll_macros.cfg").read_bytes())


def migrate_lll(source, target):
    original = target.read_bytes() if target.exists() or target.is_symlink() else None
    if original is None:
        updated = source.read_bytes()
    elif HAS_INCLUDE.search(original):
        updated = original
    elif target.is_symlink():
        print("[update] Externe Macro-Config unveraendert:", target, file=sys.stderr)
        return
    else:
        updated = split_profile(original, source)

    # Never publish an include before its target exists, even after a retry.
    if HAS_INCLUDE.search(updated):
        link_macros(source, target)
    if updated == original:
        return
    if original is None:
        with target.open("xb") as new:
            new.write(updated)
    else:
        replace_config(target, original, updated)
    print("[update] lll.cfg aktualisiert:", target)


MOONRAKER_SECTION = "update_manager buffer_feeder"
ORIGIN = "https://github.com/Avatarsia/BufferPLUS-klipper.git"


def parse_moonraker(data):
    config = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#", ";"))
    config.read_string(data.decode("utf-8-sig"))
    return config


def manager_sections(path, data, seen):
    """Inspect includes for conflicts. Only the selected config may be written."""
    real = path.resolve()
    if real in seen:
        raise ValueError(f"Wiederholtes Include: {path}")
    seen.add(real)
    config = parse_moonraker(data)
    for name in config.sections():
        if name.startswith("include "):
            pattern = name[8:].strip()
            directory = Path("/") if pattern.startswith("/") else path.parent
            matches = sorted(directory.glob(pattern.lstrip("/")))
            if not matches:
                raise ValueError(f"Include fehlt: {pattern}")
            for child in matches:
                if not child.is_file():
                    raise ValueError(f"Ungueltiges Include: {child}")
                yield from manager_sections(child, child.read_bytes(), seen)
        elif name == "update_manager" or name.startswith("update_manager "):
            yield path, name, config[name]


def complete_manager(data, current, options, newline):
    """Edit only recognized single-line settings, preserving comments and CRLF."""
    lines = data.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines)
               if re.match(rb"\s*\[update_manager buffer_feeder\]", line)]
    if len(headers) != 1:
        raise ValueError("Abschnitt buffer_feeder nicht eindeutig")
    start = headers[0]
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].lstrip().startswith(b"[")), len(lines))
    if end < len(lines) and not lines[end].startswith(b"["):
        raise ValueError("Eingerueckter Abschnitt oder mehrzeiliger Wert")
    for i in range(start + 1, end):
        match = re.match(rb"(\s*(primary_branch|managed_services)[ \t]*[:=][ \t]*)"
                         rb"([^ \t\r\n#;]+)", lines[i], re.I)
        if not match:
            continue
        key = match[2].decode().lower()
        if match[3].decode() != current.get(key):
            continue
        if key == "managed_services" and not re.fullmatch(r"klipper[-_@]\S+", current[key]):
            continue
        lines[i] = match[1] + options[key].encode() + lines[i][match.end():]
    missing = [f"{k}: {v}".encode() + newline for k, v in options.items() if k not in current]
    if missing and not lines[end - 1].endswith(b"\n"):
        lines[end - 1] += newline
    lines[end:end] = missing
    return b"".join(lines)


def check_manager_options(section, owner):
    if "klipper" not in section.get("managed_services", "").split():
        raise ValueError(f"managed_services in {owner} muss klipper enthalten")
    if (section.get("primary_branch") != "main" or not section.get("path")
            or not section.get("origin") or section.get("type") != "git_repo"):
        raise ValueError(f"[{MOONRAKER_SECTION}] in {owner} separat pruefen")


def moonraker_config(path, original, repo):
    options = {
        "type": "git_repo", "path": str(repo), "origin": ORIGIN,
        "primary_branch": "main", "managed_services": "klipper",
    }
    base = False
    current = None
    local = False
    for owner, name, section in manager_sections(path, original, set()):
        if name == "update_manager":
            base = True
            continue
        location = section.get("path")
        same_path = location and Path(location).expanduser().resolve() == repo
        if name != MOONRAKER_SECTION:
            if same_path:
                raise ValueError(f"{repo} bereits unter [{name}] in {owner}")
            continue
        origin = section.get("origin", ORIGIN).lower().rstrip("/")
        if (current is not None or section.get("type", "git_repo") != "git_repo"
                or origin not in (ORIGIN.lower(), ORIGIN.lower()[:-4])
                or (location is not None and not same_path)):
            raise ValueError(f"Abweichender Eintrag [{name}] in {owner}")
        current = section
        local = owner == path
        if not local:
            check_manager_options(current, owner)

    newline = b"\r\n" if b"\r\n" in original else b"\n"
    data = original
    if local:
        data = complete_manager(data, current, options, newline)
    additions = []
    if not base:
        additions.append("[update_manager]")
    if current is None:
        additions.append(f"[{MOONRAKER_SECTION}]")
        additions.extend(f"{k}: {v}" for k, v in options.items())
    if additions:
        data += newline + newline.join(line.encode() for line in additions) + newline
    if local or current is None:
        # Validate the resulting section before writing even a partial change.
        check_manager_options(parse_moonraker(data)[MOONRAKER_SECTION], path)
    return data


def migrate_moonraker(path, repo, check=False):
    if not path.exists() and not path.is_symlink():
        return "no_moonraker"
    if path.is_dir():
        raise SystemExit(f"MOONRAKER_CONF muss eine Datei sein: {path}")
    try:
        original = path.read_bytes()
        updated = moonraker_config(path, original, repo.resolve())
    except configparser.Error:
        print(f"[Moonraker] Konfiguration in {path} oder Includes pruefen.", file=sys.stderr)
        return "manual"
    except (ValueError, OSError, RuntimeError) as error:
        print(f"[Moonraker] Keine Aenderung. Bitte pruefen: {error}", file=sys.stderr)
        return "manual"
    if updated == original:
        return "present"
    if not check:
        replace_config(path.resolve(strict=True), original, updated)
        print("[Moonraker] buffer_feeder eingerichtet. Moonraker neu starten, "
              "danach Updates in Mainsail oder Fluidd ausfuehren.")
    return "missing"


if __name__ == "__main__":
    if sys.argv[1:2] == ["--link-macros"]:
        link_macros(*map(Path, sys.argv[2:]))
    elif sys.argv[1] in ("--moonraker-status", "--moonraker"):
        check = sys.argv[1] == "--moonraker-status"
        status = migrate_moonraker(Path(sys.argv[2]), Path(__file__).resolve().parents[1], check)
        if check:
            print(status)
    else:
        source, target = map(Path, sys.argv[1:3])
        migrate_lll(source, target)
        if len(sys.argv) == 4:
            status = migrate_moonraker(Path(sys.argv[3]), source.parent)
            if status == "present":
                print("[Moonraker] buffer_feeder bereits eingerichtet (Mainsail/Fluidd).")
            elif status == "no_moonraker":
                print("[Moonraker] Keine Konfiguration gefunden:", sys.argv[3])
