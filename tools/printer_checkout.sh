#!/bin/bash
# Called from the project root after installation was selected or main updated.
set -eu

[ "${ENABLE_SPARSE_CHECKOUT:-1}" = 1 ] || exit 0
# Leave exports, linked worktrees and local development branches alone.
[ -d .git ] && command -v git >/dev/null || exit 0
[ "$(git symbolic-ref --quiet --short HEAD)" = main ] || exit 0
git remote get-url origin >/dev/null 2>&1 || exit 0
changes="$(git status --porcelain --untracked-files=normal)"
if [ -n "$changes" ]; then
    echo "[git] Lokale Aenderungen, Drucker-Dateiauswahl bleibt unveraendert." >&2
    exit 0
fi

# 'set' enables sparse checkout in one step starting with Git 2.35.
read -r _ _ version _ < <(git version)
IFS=. read -r major minor _ <<<"$version"
if (( major < 2 || (major == 2 && minor < 35) )); then
    echo "[git] Fuer die Drucker-Dateiauswahl bitte Git auf 2.35 oder neuer aktualisieren." >&2
    exit 0
fi

git sparse-checkout set --no-cone --stdin < tools/printer.sparse
# Moonraker uses ordinary Git pulls. Avoid fetching excluded blobs for diffstat.
git config --local remote.origin.promisor true
git config --local remote.origin.partialclonefilter blob:none
git config --local merge.stat false
echo "[git] Drucker-Dateiauswahl aktiv (ohne Tests und Dokumentation)."
