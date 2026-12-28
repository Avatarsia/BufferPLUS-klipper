#!/bin/bash
# Nicht-interaktives Update auf origin/main. Fuer alte Skriptversionen
# auf geloeschten Branches zuerst die Migrationsanleitung in README.md lesen.
# Eigene Hardwarewerte behalten, bekannte Standard-Makros per Include verlinken.
#
# Pfade per Umgebungsvariable ueberschreibbar (Defaults wie install.sh):
#   KLIPPER_DIR       (default: ~/klipper)
#   PRINTER_CFG_DIR   (default: ~/printer_data/config)
#   MOONRAKER_CONF    (default: ${PRINTER_CFG_DIR}/moonraker.conf)
#   KLIPPER_SERVICE   (default: klipper)
#   ENABLE_MOONRAKER_UPDATER (default: 1, 0 laesst moonraker.conf unveraendert)
#   MOONRAKER_URL     (default: http://127.0.0.1:7125)
#   ROLLOVER_KLIPPY_LOG (default: 1)

set -eu

KLIPPER_DIR="${KLIPPER_DIR:-${HOME}/klipper}"
PRINTER_CFG_DIR="${PRINTER_CFG_DIR:-${HOME}/printer_data/config}"
MOONRAKER_CONF="${MOONRAKER_CONF:-${PRINTER_CFG_DIR}/moonraker.conf}"
KLIPPER_SERVICE="${KLIPPER_SERVICE:-klipper}"
MOONRAKER_URL="${MOONRAKER_URL:-http://127.0.0.1:7125}"
ROLLOVER_KLIPPY_LOG="${ROLLOVER_KLIPPY_LOG:-1}"
REPO_DIR="$(cd "$(dirname "$0")" && pwd)"

EXT_SOURCE="${REPO_DIR}/klipper_extras/buffer_feeder.py"
EXT_TARGET="${KLIPPER_DIR}/klippy/extras/buffer_feeder.py"
EXT_DIR="${REPO_DIR}/klipper_extras"
EXT_TARGET_DIR="${KLIPPER_DIR}/klippy/extras"
ENABLE_SPARSE_CHECKOUT="${ENABLE_SPARSE_CHECKOUT:-0}"
CFG_SOURCE="${REPO_DIR}/lll.cfg"
CFG_TARGET="${PRINTER_CFG_DIR}/lll.cfg"

fail() {
    echo "[update] FEHLER: $*" >&2
    exit 1
}

require_clean_checkout() {
    local changes
    changes="$(git status --porcelain --untracked-files=normal)"
    [ -z "${changes}" ] || fail "Lokale Aenderungen im Repo, Update abgebrochen."
}

# Bash liest die ganze Funktion vor dem Checkout. Wenn Git update.sh
# ersetzt, darf kein Teil des alten Installationscodes mehr laufen.
update_checkout() {
    local branch target refspec script_before
    branch="$(git symbolic-ref --quiet --short HEAD)" || fail "Detached HEAD."
    case "${branch}" in
        main|refactor/cleanup-all-phases|refactor/reduce-codebase-50pct|fix/auto-chunk-throughput|fix/pr60-watchdog) ;;
        *) fail "Unbekannter Branch: ${branch}" ;;
    esac
    require_clean_checkout
    script_before="$(git rev-parse HEAD:update.sh)"
    target=refs/remotes/origin/main
    # Explizit auch bei --single-branch holen, ohne erzwungenes Update.
    git fetch --no-tags --refmap= origin "refs/heads/main:${target}"
    git merge-base --is-ancestor HEAD "${target}" ||
        fail "${branch} enthaelt Commits ausserhalb von origin/main."
    if git show-ref --verify --quiet refs/heads/main; then
        git merge-base --is-ancestor refs/heads/main "${target}" ||
            fail "Lokaler main enthaelt Commits ausserhalb von origin/main."
        if [ "${branch}" != main ]; then
            git checkout --no-overwrite-ignore main
        fi
        git merge --ff-only --no-overwrite-ignore "${target}"
    else
        git checkout --no-overwrite-ignore --no-track -b main "${target}"
    fi
    require_clean_checkout

    # Standard-Single-Branch-Clones sollen auch nach dem Ende der alten
    # Remote-Branches mit normalem git fetch/pull funktionieren.
    refspec="$(git config --get-all remote.origin.fetch || true)"
    if [ "${branch}" != main ] &&
       [ "${refspec#+}" = "refs/heads/${branch}:refs/remotes/origin/${branch}" ]; then
        git remote set-branches origin main
    elif ! grep -Fxq -e '+refs/heads/*:refs/remotes/origin/*' -e 'refs/heads/*:refs/remotes/origin/*' \
                    -e "+refs/heads/main:${target}" -e "refs/heads/main:${target}" <<<"${refspec}"; then
        git remote set-branches --add origin main
    fi
    if [ "$(git rev-parse --symbolic-full-name '@{upstream}' 2>/dev/null || true)" != "${target}" ]; then
        git branch --set-upstream-to=origin/main main
    fi
    if [ "${script_before}" != "$(git rev-parse HEAD:update.sh)" ]; then
        exec bash "${REPO_DIR}/update.sh" "$@"
    fi
}

collect_ext_sub_modules() {
    local sub_path sub_name
    EXT_SUB_MODULES=()
    for sub_path in "${EXT_DIR}"/*.py; do
        [ -e "${sub_path}" ] || continue
        sub_name="$(basename "${sub_path}")"
        case "${sub_name}" in
            buffer_feeder.py|__init__.py)
                continue
                ;;
        esac
        EXT_SUB_MODULES+=("${sub_name}")
    done
}

moonraker_rollover_klippy_log() {
    local response
    if [ "${ROLLOVER_KLIPPY_LOG}" != "1" ]; then
        echo "[update] Klippy-Log-Rollover deaktiviert (ROLLOVER_KLIPPY_LOG=${ROLLOVER_KLIPPY_LOG})"
        return 0
    fi
    if ! command -v curl >/dev/null 2>&1; then
        echo "[update] curl nicht gefunden — ueberspringe Moonraker-Log-Rollover"
        return 0
    fi
    response="$(
        curl -fsS \
            -X POST \
            -H 'Content-Type: application/json' \
            --data '{"application":"klipper"}' \
            "${MOONRAKER_URL%/}/server/logs/rollover" \
            2>/dev/null || true
    )"
    case "${response}" in
        *'"rolled_over"'*'"klipper"'*)
            echo "[update] Klippy-Log via Moonraker gerollt"
            ;;
        "")
            echo "[update] Moonraker-Log-Rollover nicht verfuegbar oder nicht erreichbar — ueberspringe"
            ;;
        *)
            echo "[update] Moonraker-Log-Rollover lieferte keine Klipper-Bestaetigung — ueberspringe"
            echo "[update] Moonraker-Antwort: ${response}"
            ;;
    esac
}

# A legacy symlink follows the Git checkout immediately. On re-exec the
# include is already live, even if a later check or a second fetch fails.
if [ -L "${CFG_TARGET}" ] && [ "${CFG_TARGET}" -ef "${CFG_SOURCE}" ]; then
    python3 "${REPO_DIR}/tools/migrate_update_config.py" --link-macros "${CFG_SOURCE}" "${CFG_TARGET}"
fi

# ---------- Sanity ----------
[ -d "${KLIPPER_DIR}/klippy/extras" ] || {
    echo "[update] FEHLER: ${KLIPPER_DIR}/klippy/extras nicht gefunden — KLIPPER_DIR setzen" >&2
    exit 1
}
[ -f "${EXT_SOURCE}" ] || {
    echo "[update] FEHLER: ${EXT_SOURCE} nicht im Repo gefunden" >&2
    exit 1
}
[ -f "${CFG_SOURCE}" ] || {
    echo "[update] FEHLER: ${CFG_SOURCE} nicht im Repo gefunden" >&2
    exit 1
}

# sudo nur ausserhalb von root
SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

cd "${REPO_DIR}"
update_checkout "$@"

# ---------- 0) Optional: Drucker-Modus ohne tests/ ----------
# Sparse-Checkout ist opt-in. Aktivierung explizit via:
#   ENABLE_SPARSE_CHECKOUT=1 ./update.sh
if [ "${ENABLE_SPARSE_CHECKOUT}" = "1" ]; then
    SPARSE_FILE="$(git rev-parse --git-path info/sparse-checkout)"
    if [ "$(git config --get core.sparseCheckout 2>/dev/null || true)" != "true" ]; then
        echo "[update] Aktiviere sparse-checkout (opt-in, ohne tests/)"
        git config core.sparseCheckout true
        mkdir -p "$(dirname "${SPARSE_FILE}")"
        cat > "${SPARSE_FILE}" <<'EOF'
/*
!/tests/
EOF
        git read-tree -m -u HEAD
    fi
else
    echo "[update] Sparse-checkout bleibt unveraendert (opt-in via ENABLE_SPARSE_CHECKOUT=1)"
fi

# ---------- 1) Konfiguration nach erfolgreichem Git-Update ----------
[ -f "${EXT_SOURCE}" ] || fail "${EXT_SOURCE} nicht gefunden"
[ -f "${REPO_DIR}/lll_macros.cfg" ] || fail "lll_macros.cfg nicht gefunden"
collect_ext_sub_modules
for sub in buffer_feeder.py "${EXT_SUB_MODULES[@]}"; do
    dst="${EXT_TARGET_DIR}/${sub}"
    if [ -e "${dst}" ] || [ -L "${dst}" ]; then
        [ -L "${dst}" ] && [ "${dst}" -ef "${EXT_DIR}/${sub}" ] ||
            fail "Fremde Datei oder Verknuepfung: ${dst}"
    fi
done
config_args=("${CFG_SOURCE}" "${CFG_TARGET}")
if [ "${ENABLE_MOONRAKER_UPDATER:-1}" != 0 ]; then
    config_args+=("${MOONRAKER_CONF}")
fi
python3 tools/migrate_update_config.py "${config_args[@]}"

# ---------- 2) Extension-Symlinks ----------
echo "[update] Extension-Symlink: ${EXT_TARGET} -> ${EXT_SOURCE}"
ln -sfn "${EXT_SOURCE}" "${EXT_TARGET}"
for sub in "${EXT_SUB_MODULES[@]}"; do
    sub_src="${EXT_DIR}/${sub}"
    sub_dst="${EXT_TARGET_DIR}/${sub}"
    if [ -f "${sub_src}" ]; then
        ln -sfn "${sub_src}" "${sub_dst}"
        echo "[update] Sub-Modul-Symlink: ${sub_dst} -> ${sub_src}"
    fi
done
# Verwaiste Symlinks auf im Repo geloeschte Module entfernen.
for old_link in "${EXT_TARGET_DIR}"/*; do
    if [ -L "${old_link}" ] && [ ! -e "${old_link}" ]; then
        case "$(readlink "${old_link}")" in
            "${EXT_DIR}/"*)
                rm -f "${old_link}"
                echo "[update] Verwaisten Symlink entfernt: ${old_link}"
                ;;
        esac
    fi
done

# ---------- 3) Log-Rollover und Klipper-Restart ----------
moonraker_rollover_klippy_log

echo "[update] Klipper-Service neustarten (${KLIPPER_SERVICE})"
${SUDO} systemctl restart "${KLIPPER_SERVICE}"

LAST="$(git log -1 --oneline)"
echo "[update] fertig — HEAD: ${LAST}"
