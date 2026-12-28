"""Migrate only known BufferPLUS defaults. Never reserialize user INI files."""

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


def migrate_moonraker(path):
    if not path.exists() and not path.is_symlink():
        return
    path = path.resolve(strict=True)
    original = path.read_bytes()
    lines = original.splitlines(keepends=True)
    start = None
    key = None
    for index, line in enumerate(lines):
        if line.lstrip().startswith(b"["):
            if start is not None:
                break
            if re.match(rb"\s*\[update_manager buffer_feeder\]\s*(?:[#;]|$)", line):
                start = index
        elif start is not None:
            key = re.match(rb"(\s*primary_branch[ \t]*[:=][ \t]*)[^\s#;]*", line, re.I)
            if key:
                lines[index] = key.group(1) + b"main" + line[key.end():]
                break
    if start is None:
        return
    if key is None:
        newline = b"\r\n" if lines[start].endswith(b"\r\n") else b"\n"
        if not lines[start].endswith(b"\n"):
            lines[start] += newline
        lines.insert(start + 1, b"primary_branch: main" + newline)
    updated = b"".join(lines)
    if updated != original:
        replace_config(path, original, updated)
        print("[update] primary_branch auf main gesetzt. "
              "Moonraker neu starten, um die Aenderung zu laden.")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--link-macros"]:
        link_macros(*map(Path, sys.argv[2:]))
    else:
        source, target, moonraker = map(Path, sys.argv[1:])
        migrate_lll(source, target)
        migrate_moonraker(moonraker)
