#!/usr/bin/env bash
# =============================================================================
# pgBackRest Dashboard — deploy / upgrade (systemd + venv)
#
#   deploy.sh --update <pgbrdashboard-*.tar.gz> [--force]
#
# CI ho spúšťa z balíčka (deploy/deploy.sh z toho istého commitu) a po
# úspechu ho uloží do /opt/pgbrdashboard/deploy/deploy.sh na ručné použitie.
#
# Beží ako neprivilegovaný účet pbr-deploy (CI/CD cez SSH) alebo ako
# admin ručne. Potrebné práva nastaví raz deploy/setup-server.sh:
#   - pbr-deploy je v skupine pbrdash-deploy, ktorá vlastní app/ venv/
#     backups/ deploy/ (group-writable, setgid). NIE je v pgbackrest, takže
#     nevidí data/ (hash hesla) ani pgBackRest repozitár.
#   - sudo LEN na `systemctl restart pgbrdashboard.service`
#
# Kroky (s automatickým rollbackom):
#   1. kontrola balíčka + ochrana proti downgrade; rovnaký kód = nič; beží
#      pgbackrest backup/verify v cgroup webu = odmietne (reštart by ho zabil);
#      --force obíde. S plánovačom v samostatnej službe (pgbrdashboard-scheduler,
#     ) bežia zálohy v nej a deploy webu na ne nečaká — služba sa
#      reštartuje sama, keď nebude bežať jej záloha
#   2. záloha app/ do backups/, rotácia (ponechá 5)
#   3. rsync app/ (bez __pycache__, bez owner/group z balíčka)
#   4. pip install len ak sa zmenil requirements.txt (SHA-256)
#   5. systemctl restart + health check
#   6. pri zlyhaní kroku 3–5 obnoví predošlú verziu a skončí s chybou
#
# schedules.json, verify_history.json a dashboard_pass.hash sú v data/ —
# deploy ich nečíta ani neprepisuje (a preto ich ani nezálohuje).
# =============================================================================
set -euo pipefail
umask 0002

BASE="${PBR_DASH_DIR:-/opt/pgbrdashboard}"
SERVICE="${PBR_DASH_SERVICE:-pgbrdashboard.service}"
HEALTH_URL="${PBR_DASH_HEALTH_URL:-http://127.0.0.1:8080/healthz}"
HEALTH_TIMEOUT="${PBR_DASH_HEALTH_TIMEOUT:-30}"
KEEP_BACKUPS=5
SYSTEMCTL="${PBR_DASH_SYSTEMCTL:-/usr/bin/systemctl}"   # sudoers povoľuje len /usr/bin/systemctl

STATE="$BASE/deploy"          # VERSION, requirements.txt nasadenej verzie, lock
BK="$BASE/backups"

log() { echo "[deploy $(date '+%F %T')] $*"; }
# CI spúšťa deploy.sh priamo z balíčka; po úspechu si ho odloží aj sem —
# na ručné spustenie (a `--force` redeploy) vždy aktuálna verzia.
save_self() {
    # install-scheduler.sh, install-logging.sh a ich súbory sa sem neukladajú: deploy/ je
    # zapisovateľný skupinou pbrdash-deploy (pbr-deploy, pgbackrest) a skript
    # spúšťa root — kto by ho upravil, dostal by root. Staré kópie preč.
    local f
    for f in install-scheduler.sh pgbrdashboard-scheduler.service install-logging.sh pgbrdashboard.logrotate; do
        { [ -e "$STATE/$f" ] || [ -L "$STATE/$f" ]; } && { rm -f "$STATE/$f" 2>/dev/null || log "VAROVANIE: nepodarilo sa zmazať $STATE/$f"; }
    done
    [ "$(readlink -f "$0")" = "$(readlink -f "$STATE/deploy.sh")" ] && return 0
    install -m 0775 "$0" "$STATE/deploy.sh" 2>/dev/null         || log "VAROVANIE: nepodarilo sa uložiť $STATE/deploy.sh"
}
die() { log "CHYBA: $*"; exit 1; }
usage() { echo "Použitie: $0 --update <pgbrdashboard-*.tar.gz> [--force]" >&2; exit 2; }

PKG="" FORCE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --update) [ $# -ge 2 ] || usage; PKG="$2"; shift 2 ;;
        --force)  FORCE=1; shift ;;
        *)        usage ;;
    esac
done
[ -n "$PKG" ] || usage
[ -f "$PKG" ] || die "balíček '$PKG' neexistuje"
for d in app venv data "$(basename "$BK")" "$(basename "$STATE")"; do
    [ -d "$BASE/$d" ] || die "chýba $BASE/$d — spusti najprv deploy/setup-server.sh (ako root)"
done

exec 9>"$STATE/.lock"
flock -n 9 || die "iný deploy práve beží"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# ── 1. balíček ───────────────────────────────────────────────────────────────
tar xzf "$PKG" -C "$WORK" --no-same-owner --no-same-permissions
# dashboard/; docker/ je layout starších balíčkov (rollback na ne)
SRC=""
for d in dashboard docker; do
    [ -f "$WORK/$d/app/app.py" ] && { SRC="$WORK/$d"; break; }
done
[ -n "$SRC" ] || die "balíček nemá očakávaný layout (dashboard/app/app.py)"
for f in VERSION requirements.txt; do
    [ -f "$SRC/$f" ] || die "balíček nemá očakávaný layout (chýba $(basename "$SRC")/$f)"
done
NEW_VER=$(tr -d '[:space:]' < "$SRC/VERSION")
OLD_VER=$(tr -d '[:space:]' < "$STATE/VERSION" 2>/dev/null || echo 0)
log "nasadzujem v$NEW_VER (aktuálne v$OLD_VER) z $(basename "$PKG")"

if [ "$FORCE" -eq 0 ] && [ "$NEW_VER" != "$OLD_VER" ] \
   && [ "$(printf '%s\n%s\n' "$OLD_VER" "$NEW_VER" | sort -V | tail -n1)" = "$OLD_VER" ]; then
    die "downgrade v$OLD_VER → v$NEW_VER odmietnutý (vedome: --force)"
fi

"$BASE/venv/bin/python" -m py_compile "$SRC"/app/*.py \
    || die "nová verzia má syntaktickú chybu — nič som nezmenil"
find "$SRC" -name '__pycache__' -type d -prune -exec rm -rf {} +

# Redeploy tej istej verzie s tým istým kódom (napr. pipeline po commite, ktorý
# menil len docs/ alebo deploy/) — bez zálohy a reštartu služby.
if [ "$FORCE" -eq 0 ] && [ "$NEW_VER" = "$OLD_VER" ] \
   && cmp -s "$SRC/requirements.txt" "$STATE/requirements.txt" \
   && diff -rq --exclude='__pycache__' "$SRC/app" "$BASE/app" >/dev/null 2>&1; then
    log "v$NEW_VER už beží s rovnakým kódom — nič nemením (reštart vynúti --force)"
    save_self
    exit 0
fi

# Reštart služby ukončí všetko v jej cgroup — aj pgbackrest backup/verify, ktoré
# dashboard spustil (plánované aj z UI). Deploy o 02:05 by tak zabil nočnú
# full zálohu. archive-push/-get (…:remote z DB serverov) nevadia.
# Pozerajú sa len procesy v cgroup webu: zálohy samostatnej služby
# pgbrdashboard-scheduler reštart webu neukončí. Bez prístupu k cgroup
# (iný systém, test) všetky pgbackrest procesy ako predtým.
busy_filter() {
    awk '{ for (i = 3; i <= NF; i++)
             if ($i ~ /^(backup|verify|restore|expire|stanza-(create|upgrade|delete))$/) { print; next } }'
}
web_pgbackrest() {
    local cg procs pid
    cg=$("$SYSTEMCTL" show -p ControlGroup --value "$SERVICE" 2>/dev/null || true)
    procs="${PBR_DASH_CGROUP_ROOT:-/sys/fs/cgroup}${cg}/cgroup.procs"
    if [ -z "$cg" ] || [ ! -r "$procs" ]; then
        pgrep -a -x pgbackrest 2>/dev/null || true
        return
    fi
    while read -r pid; do
        [ -r "/proc/$pid/cmdline" ] || continue
        # pgrep -a formát: "PID príkaz argumenty"
        printf '%s %s\n' "$pid" "$(tr '\0' ' ' < "/proc/$pid/cmdline")"
    done < "$procs" | awk '$2 ~ /(^|\/)pgbackrest$/'
}
if [ "$FORCE" -eq 0 ]; then
    BUSY=$(web_pgbackrest | busy_filter || true)
    if [ -n "$BUSY" ]; then
        log "beží pgBackRest úloha, reštart služby by ju ukončil:"
        printf '%s\n' "$BUSY" | cut -c1-200
        die "deploy odložený — spusti ho po dobehnutí (vedome: --force)"
    fi
fi

# ── 2. záloha + rotácia ──────────────────────────────────────────────────────
TS=$(date +%Y%m%d-%H%M%S)
APP_BK="$BK/${TS}_app.tar.gz"
BK_FILES=(app)
for f in VERSION PACKAGE requirements.txt; do
    [ -f "$STATE/$f" ] && BK_FILES+=("deploy/$f")
done
tar czf "$APP_BK" --exclude='__pycache__' -C "$BASE" "${BK_FILES[@]}"
ls -1t "$BK"/*_app.tar.gz 2>/dev/null | tail -n +$((KEEP_BACKUPS + 1)) | xargs -r rm -f
log "záloha: $APP_BK"

OLD_REQ_HASH=$(sha256sum "$STATE/requirements.txt" 2>/dev/null | cut -d' ' -f1 || true)
NEW_REQ_HASH=$(sha256sum "$SRC/requirements.txt" | cut -d' ' -f1)

restart_and_check() {
    sudo -n "$SYSTEMCTL" restart "$SERVICE" || return 1
    local i
    for i in $(seq 1 "$HEALTH_TIMEOUT"); do
        if curl -fs -o /dev/null --max-time 3 "$HEALTH_URL"; then   # ticho: počas reštartu port chvíľu nepočúva
            log "health OK ($HEALTH_URL) po ${i}s"
            return 0
        fi
        sleep 1
    done
    log "health check zlyhal po ${HEALTH_TIMEOUT}s ($HEALTH_URL)"
    "$SYSTEMCTL" status "$SERVICE" --no-pager -n 20 || true
    return 1
}

# Kopírovanie app/. Nie `rsync -a`: adresáre app/ a app/templates/ vlastní
# pgbackrest a čas/práva adresára smie meniť len vlastník — pbr-deploy by
# dostal "failed to set times ... Operation not permitted" (rsync kód 23),
# hoci súbory sa skopírujú. Súbory rsync zapisuje ako nové (temp + rename),
# tie pbr-deploy vlastní, takže ich čas nastaviť môže; práva dá umask 0002.
# --no-owner/--no-group: balíček vzniká v CI ako root:root.
sync_app() {
    rsync -rlt --delete --omit-dir-times --no-perms --no-owner --no-group \
          --exclude '__pycache__/' "$1/" "$BASE/app/"
}

rollback() {
    log "ROLLBACK na v$OLD_VER z $APP_BK"
    local rb="$WORK/rollback"
    mkdir -p "$rb"
    tar xzf "$APP_BK" -C "$rb" --no-same-owner
    # Nezastaviť sa na prvej chybe — rollback musí dôjsť aspoň po reštart.
    sync_app "$rb/app" || log "VAROVANIE: rsync pri rollbacku skončil s kódom $? — pokračujem"
    if [ -f "$rb/deploy/requirements.txt" ]; then
        cp "$rb/deploy/requirements.txt" "$STATE/requirements.txt"
        [ "$OLD_REQ_HASH" = "$NEW_REQ_HASH" ] || \
            "$BASE/venv/bin/pip" install --disable-pip-version-check -q -r "$rb/deploy/requirements.txt" || true
    fi
    [ -f "$rb/deploy/VERSION" ] && cp "$rb/deploy/VERSION" "$STATE/VERSION"
    if [ -f "$rb/deploy/PACKAGE" ]; then cp "$rb/deploy/PACKAGE" "$STATE/PACKAGE"; else rm -f "$STATE/PACKAGE"; fi
    if restart_and_check; then
        die "deploy v$NEW_VER zlyhal, beží opäť v$OLD_VER"
    fi
    die "deploy aj rollback zlyhali — ručne: tar xzf $APP_BK -C $BASE && sudo systemctl restart $SERVICE"
}

# ── 3. kód ───────────────────────────────────────────────────────────────────
sync_app "$SRC/app" || rollback

# ── 4. závislosti ────────────────────────────────────────────────────────────
if [ "$OLD_REQ_HASH" != "$NEW_REQ_HASH" ]; then
    log "requirements.txt sa zmenil — pip install"
    "$BASE/venv/bin/pip" install --disable-pip-version-check -q -r "$SRC/requirements.txt" || rollback
else
    log "requirements.txt bez zmeny — pip preskočený"
fi
cp "$SRC/requirements.txt" "$STATE/requirements.txt"
echo "$NEW_VER" > "$STATE/VERSION"
basename "$PKG" > "$STATE/PACKAGE"      # pgbrdashboard-VERZIA-SHA.tar.gz — zobrazuje UI
# banner „Čo je nové“ v UI (nepovinný)
if [ -f "$WORK/CHANGELOG.md" ]; then
    cp "$WORK/CHANGELOG.md" "$STATE/CHANGELOG.md" || log "VAROVANIE: nepodarilo sa uložiť $STATE/CHANGELOG.md"
fi

# ── 5. reštart + health ──────────────────────────────────────────────────────
restart_and_check || rollback

if "$SYSTEMCTL" is-active --quiet pgbrdashboard-scheduler.service 2>/dev/null; then
    log "plánovač (pgbrdashboard-scheduler) prejde na v$NEW_VER sám, keď nebude bežať jeho záloha/verify"
fi

# Celkový stav len informatívne (podrobnosti sú po prihlásení v UI) — 503 (napr. pgbackrest info dočasne
# nedostupný) nie je dôvod na rollback novej verzie.
API_HEALTH="${HEALTH_URL%/healthz}/api/health"
log "api/health: $(curl -s --max-time 30 "$API_HEALTH" || echo 'nedostupné')"
save_self
log "hotovo — beží v$NEW_VER"
