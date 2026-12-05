#!/usr/bin/env bash
# Run on Linux with GCC and the same clean Klipper checkout as the timing suite.
set -euo pipefail

klipper=$(realpath "${1:?Usage: verify_hall2_mcu_stop.sh /path/to/klipper}")
repo_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
expected=ce7002bedf37e938bb483572949f3703ac6476cb
actual=$(git -C "$klipper" rev-parse HEAD)
if [[ "$actual" != "$expected" ]] || ! git -C "$klipper" diff --quiet HEAD -- src; then
    printf 'Expected clean Klipper firmware sources at %s, found %s\n' "$expected" "$actual" >&2
    exit 1
fi

probe=$(mktemp -d)
trap 'rm -f -- "$probe/board" "$probe/autoconf.h" "$probe/probe"; rmdir -- "$probe"' EXIT
ln -s "$klipper/src/generic" "$probe/board"
cat > "$probe/autoconf.h" <<'EOF'
#define CONFIG_INLINE_STEPPER_HACK 0
#define CONFIG_MACH_AVR 0
#define CONFIG_WANT_STEPPER_OPTIMIZED_BOTH_EDGE 0
#define CONFIG_CLOCK_FREQ 48000000
EOF

gcc -O2 -ffunction-sections -fdata-sections -Wl,--gc-sections \
    -I"$probe" -I"$klipper/src" "$repo_tools/verify_hall2_mcu_stop.c" -o "$probe/probe"
"$probe/probe"
