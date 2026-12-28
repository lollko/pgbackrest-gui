#!/usr/bin/env bash
# =============================================================================
# Jednorazovo (idempotentne) ako root: logy služieb do /var/log/pgbrdashboard
# s rotáciou.
#
#   sudo bash deploy/install-logging.sh      (z root-owned kópie, nie z /opt/pgbrdashboard)
#
# Spúšťa ho root, preto skript aj logrotate súbor musia patriť rootovi a nesmú
# byť zapisovateľné skupinou/ostatnými (rovnako ako install-scheduler.sh).
# Postup: README, Service logs.
#
#   0. najprv všetko overí (logrotate súbor, živý unit webu, drop-iny s
#      ExecStart=) — pri chybe skončí bez jedinej zmeny
#   1. /var/log/pgbrdashboard (pgbackrest, 0750) + drop-iny logs.conf
#      (LogsDirectory=) pre web a plánovač (ak je nainštalovaný)
#   2. v živom unite webu prepíše len cesty --access-logfile/--error-logfile
#      z /opt/pgbrdashboard/logs na /var/log/pgbrdashboard (záloha + diff)
#   3. /etc/logrotate.d/pgbrdashboard (overený logrotate -d)
#   4. daemon-reload; web reštartuje len keď treba (zmena, alebo bežiaci
#      gunicorn ešte nepíše do /var/log/pgbrdashboard) a ak práve nespúšťa
#      zálohu/verify (inak to urobí najbližší deploy); plánovač nereštartuje —
#      zmenu prevezme pri svojom reštarte po najbližšom deployi
# Staré logy v /opt/pgbrdashboard/logs nemaže. Rollback vypíše na konci.
# =============================================================================
set -euo pipefail

WEB=pgbrdashboard.service
SCHED=pgbrdashboard-scheduler.service
UNIT_DIR=/etc/systemd/system
UNIT="$UNIT_DIR/$WEB"
LOG_DIR=/var/log/pgbrdashboard
OLD_DIR=/opt/pgbrdashboard/logs
SVC_USER=pgbackrest
ROTATE_SRC=pgbrdashboard.logrotate
ROTATE_DST=/etc/logrotate.d/pgbrdashboard
HERE="$(cd "$(dirname "$0")" && pwd)"
DROPIN_TEXT='# Logy služby v /var/log/pgbrdashboard (deploy/install-logging.sh)
[Service]
LogsDirectory=
LogsDirectory=pgbrdashboard
LogsDirectoryMode=0750'

die() { echo "CHYBA: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "spusti ako root (sudo)"
[ -f "$HERE/$ROTATE_SRC" ] || die "chýba $HERE/$ROTATE_SRC"
[ -f "$UNIT" ] || die "chýba $UNIT"
command -v logrotate >/dev/null || die "logrotate nie je nainštalovaný"
# skript, logrotate súbor aj ich adresár: vlastník root, bez zápisu pre skupinu/ostatných
for p in "$HERE" "$HERE/$ROTATE_SRC" "$(readlink -f "$0")"; do
    [ "$(stat -c %u "$p")" = 0 ] || die "$p nepatrí rootovi — spusti z root-owned kópie (README: Service logs)"
    [ $(( 0$(stat -c %a "$p") & 022 )) -eq 0 ] || die "$p je zapisovateľný skupinou/ostatnými — spusti z root-owned kópie"
done

# dočasné súbory: súkromný adresár + temp unitu (musí byť v $UNIT_DIR kvôli mv)
TMPD=$(mktemp -d)
UNIT_TMP=""
cleanup() {
    rm -rf "$TMPD"
    if [ -n "$UNIT_TMP" ]; then rm -f "$UNIT_TMP"; fi
}
trap cleanup EXIT

# logrotate súbor raz skopírovať do súkromného adresára — overenie aj inštalácia
# idú z tej istej kópie (žiadna výmena medzi kontrolou a inštaláciou)
ROTATE_COPY="$TMPD/pgbrdashboard"
install -m 600 -o root -g root "$HERE/$ROTATE_SRC" "$ROTATE_COPY"

# --- 0. overenie, kým sa nič nezmenilo ---------------------------------------
out=$(logrotate -d "$ROTATE_COPY" 2>&1) || { echo "$out" >&2; die "logrotate -d $HERE/$ROTATE_SRC zlyhal"; }

frag=$(systemctl show -p FragmentPath --value "$WEB")
[ "$frag" = "$UNIT" ] || die "$WEB sa načítava z '$frag', nie z $UNIT — uprav ručne"
# ExecStart v drop-ine by prebil úpravu hlavného súboru
for d in $(systemctl show -p DropInPaths --value "$WEB"); do
    if grep -Eq '^[[:space:]]*ExecStart[[:space:]]*=' "$d"; then
        die "drop-in $d mení ExecStart= — cesty logov uprav ručne tam (skript mení len $UNIT)"
    fi
done
exec_now=$(systemctl show -p ExecStart --value "$WEB")
case "$exec_now" in
    *"$OLD_DIR/access.log"*|*"$LOG_DIR/access.log"*) ;;
    *) die "efektívny ExecStart $WEB nemá --access-logfile v $OLD_DIR ani v $LOG_DIR — uprav ručne" ;;
esac

# pripravený nový unit: obe cesty presne v $LOG_DIR, nič iné
UNIT_TMP=$(mktemp "$UNIT_DIR/.$WEB.XXXXXX")
sed -e "s#$OLD_DIR/access\.log#$LOG_DIR/access.log#g" \
    -e "s#$OLD_DIR/error\.log#$LOG_DIR/error.log#g" "$UNIT" > "$UNIT_TMP"
got=$(grep -oE -- '--(access|error)-logfile[ =][^ ]+' "$UNIT_TMP" | tr '=' ' ' | LC_ALL=C sort -u || true)
want=$(printf '%s\n' "--access-logfile $LOG_DIR/access.log" "--error-logfile $LOG_DIR/error.log")
[ "$got" = "$want" ] || die "$UNIT: neočakávané cesty logov po úprave:
$got
(očakávané: $OLD_DIR/… alebo $LOG_DIR/… pre access.log aj error.log) — uprav ručne"
UNIT_CHANGED=0
cmp -s "$UNIT" "$UNIT_TMP" || UNIT_CHANGED=1

# --- 1. adresár + drop-iny ---------------------------------------------------
install -d -o "$SVC_USER" -g "$SVC_USER" -m 0750 "$LOG_DIR"
DROPINS=()
WEB_DROPIN_CHANGED=0
for svc in "$WEB" "$SCHED"; do
    if [ ! -f "$UNIT_DIR/$svc" ]; then
        echo "$svc nie je nainštalovaný — drop-in preskakujem"
        continue
    fi
    # prázdne LogsDirectory= najprv vynuluje zoznam (unit z repa ho už môže mať)
    f="$UNIT_DIR/$svc.d/logs.conf"
    DROPINS+=("$f")
    if [ -f "$f" ] && [ "$(cat "$f")" = "$DROPIN_TEXT" ]; then
        echo "drop-in $f — bez zmeny"
        continue
    fi
    install -d -m 755 "$UNIT_DIR/$svc.d"
    printf '%s\n' "$DROPIN_TEXT" > "$f"
    chmod 644 "$f"
    echo "drop-in $f"
    if [ "$svc" = "$WEB" ]; then WEB_DROPIN_CHANGED=1; fi
done

# --- 2. cesty gunicorn logov v živom unite webu -------------------------------
BACKUP=""
if [ "$UNIT_CHANGED" = 1 ]; then
    BACKUP="$UNIT.bak-$(date +%Y%m%d-%H%M%S)"
    cp -p "$UNIT" "$BACKUP"
    echo "záloha unitu: $BACKUP"
    diff -u "$BACKUP" "$UNIT_TMP" || true
    chmod --reference="$BACKUP" "$UNIT_TMP"
    mv "$UNIT_TMP" "$UNIT"
    UNIT_TMP=""
else
    echo "$UNIT už loguje do $LOG_DIR — bez zmeny"
fi

# --- 3. logrotate (z overenej kópie) ------------------------------------------
if [ -f "$ROTATE_DST" ] && cmp -s "$ROTATE_COPY" "$ROTATE_DST"; then
    echo "logrotate: $ROTATE_DST — bez zmeny"
else
    install -m 644 -o root -g root "$ROTATE_COPY" "$ROTATE_DST"
    echo "logrotate: $ROTATE_DST nainštalovaný"
fi
out=$(logrotate -d "$ROTATE_DST" 2>&1) || { echo "$out" >&2; die "logrotate -d $ROTATE_DST zlyhal"; }

systemctl daemon-reload

# --- 4. reštart webu (len keď treba) ------------------------------------------
# pgbackrest úlohy v cgroup webu (reštart webu by ich ukončil) — ako v install-scheduler.sh
web_busy() {
    local cg procs pid
    cg=$(systemctl show -p ControlGroup --value "$WEB")
    procs="/sys/fs/cgroup${cg}/cgroup.procs"
    [ -n "$cg" ] && [ -r "$procs" ] || return 1
    # grep bez -q (>/dev/null): pri pipefail by -q mohlo cez SIGPIPE pre tr
    # vrátiť „nebeží“ (ShellCheck SC2337) — ako v install-scheduler.sh
    while read -r pid; do
        tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null \
            | grep -E '^([^ ]*/)?pgbackrest .*(backup|verify|restore|expire)( |$)' >/dev/null && return 0
    done < "$procs"
    return 1
}

pid=$(systemctl show -p MainPID --value "$WEB")
if [ "${pid:-0}" -le 0 ] 2>/dev/null; then
    echo "$WEB nebeží — nespúšťam ho; nové cesty použije pri najbližšom štarte"
elif [ "$UNIT_CHANGED" = 0 ] && [ "$WEB_DROPIN_CHANGED" = 0 ] \
        && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -F "$LOG_DIR/" >/dev/null; then
    echo "web už beží s logmi v $LOG_DIR — reštart netreba (bez zmeny)"
elif web_busy; then
    echo "web práve spúšťa zálohu/verify — nereštartujem ho; nové cesty logov prevezme pri najbližšom deployi"
else
    systemctl restart "$WEB"
    echo "web reštartovaný — loguje do $LOG_DIR"
fi
if [ -f "$UNIT_DIR/$SCHED" ]; then
    echo "$SCHED nereštartujem — scheduler.log začne písať po svojom reštarte po najbližšom deployi"
fi

newest_backup=$BACKUP
if [ -z "$newest_backup" ]; then
    # shellcheck disable=SC2012  # názvy .bak-ČAS sú bez medzier
    newest_backup=$(ls -1t "$UNIT".bak-* 2>/dev/null | head -1 || true)
fi

echo
echo "Kontrola (po reštarte webu):"
echo "  ls -l $LOG_DIR/"
echo "# čakaj access.log, error.log, app.log — vlastník $SVC_USER, práva 0640"
echo "  tail -n 5 $LOG_DIR/app.log"
echo "# čakaj riadok 'pgBackRest Dashboard v…'"
echo "  sudo logrotate -d $ROTATE_DST"
echo "Staré logy v $OLD_DIR ostávajú (verify/ sa nemení)."
echo
echo "Rollback — celý, v tomto poradí (najprv unit, potom drop-iny, potom daemon-reload a reštart):"
if [ -n "$newest_backup" ]; then
    echo "  sudo cp -p $newest_backup $UNIT"
else
    echo "# záloha $UNIT.bak-* sa nenašla — v $UNIT vráť ručne cesty --access-logfile/--error-logfile na $OLD_DIR"
fi
for f in "${DROPINS[@]}"; do echo "  sudo rm -f $f"; done
echo "  sudo rm -f $ROTATE_DST"
echo "  sudo systemctl daemon-reload"
echo "  sudo systemctl restart $WEB   # len keď web nespúšťa zálohu/verify (inak počkaj)"
echo "# Plánovač píše do $LOG_DIR/scheduler.log až do svojho reštartu (po najbližšom deployi) — neškodí."
