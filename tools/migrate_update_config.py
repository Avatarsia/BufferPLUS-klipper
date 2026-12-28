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
}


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


def migrate_lll(source, target):
    template = source.read_bytes()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() and not target.is_symlink():
        with target.open("xb") as new:
            new.write(template)
    else:
        original = target.read_bytes()
        if original == template:
            return
        blob = subprocess.check_output(
            ["git", "hash-object", "--stdin"], input=original
        ).decode().strip()
        if target.is_symlink() or blob not in OLD_TEMPLATES:
            updated = original if target.is_symlink() else migrate_wrappers(original, template)
            if updated != original:
                replace_config(target, original, updated)
                print("[update] Unveraenderte Standard-Makros aktualisiert.")
            print("[update] Eigene lll.cfg beibehalten. "
                  "Individuelle Macro-Config mit der neuen Vorlage abgleichen, "
                  "eigene Pins beibehalten:", source, file=sys.stderr)
            return
        replace_config(target, original, template)
    print("[update] Neue lll.cfg installiert:", target)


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
    source, target, moonraker = map(Path, sys.argv[1:])
    migrate_lll(source, target)
    migrate_moonraker(moonraker)
