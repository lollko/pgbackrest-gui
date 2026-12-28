#!/usr/bin/env bash
# =============================================================================
# Jednorazovo (idempotentne) ako root: plánovač záloh ako samostatná služba
# pgbrdashboard-scheduler.
#
#   sudo bash deploy/install-scheduler.sh      (z root-owned kópie, nie z /opt/pgbrdashboard)
#
# Spúšťa ho root, preto skript aj unit musia patriť rootovi a nesmú byť
# zapisovateľné skupinou/ostatnými (inak by ich vedel podvrhnúť ktokoľvek
# s právom zápisu do adresára). Postup: README, Scheduler service.
#
# Predpoklad: nasadená appka (obsahuje scheduler_service.py).
# Bezpečné kedykoľvek: plánuje vždy len jeden proces (zámok data/scheduler.lock)
#   1. nainštaluje a spustí službu — tá čaká, kým plánovanie drží web
#   2. ak práve nebeží žiadna záloha/verify spustená webom, reštartuje web —
#      plánovanie prevezme služba; inak to urobí najbližší deploy
# Rollback: systemctl disable --now pgbrdashboard-scheduler — plánovanie
# prevezme web pri svojom najbližšom reštarte.
# =============================================================================
set -euo pipefail

BASE="${PBR_DASH_DIR:-/opt/pgbrdashboard}"
WEB=pgbrdashboard.service
SCHED=pgbrdashboard-scheduler.service
HERE="$(cd "$(dirname "$0")" && pwd)"

die() { echo "CHYBA: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "spusti ako root (sudo)"
[ -f "$BASE/app/scheduler_service.py" ] || die "$BASE/app/scheduler_service.py chýba — najprv nasaď appku"
[ -f "$HERE/$SCHED" ] || die "chýba $HERE/$SCHED"
# skript, unit aj ich adresár: vlastník root, bez zápisu pre skupinu/ostatných
for p in "$HERE" "$HERE/$SCHED" "$(readlink -f "$0")"; do
    [ "$(stat -c %u "$p")" = 0 ] || die "$p nepatrí rootovi — spusti z root-owned kópie (README: Scheduler service)"
    [ $(( 0$(stat -c %a "$p") & 022 )) -eq 0 ] || die "$p je zapisovateľný skupinou/ostatnými — spusti z root-owned kópie"
done

install -m 644 "$HERE/$SCHED" "/etc/systemd/system/$SCHED"
# rovnaký hardening ako web, ak ho web má
if [ -f "/etc/systemd/system/$WEB.d/hardening.conf" ]; then
    install -D -m 644 "/etc/systemd/system/$WEB.d/hardening.conf" "/etc/systemd/system/$SCHED.d/hardening.conf"
    echo "hardening drop-in skopírovaný z $WEB"
fi
systemctl daemon-reload
systemctl enable --now "$SCHED"
echo "služba $SCHED spustená"

# pgbackrest úlohy v cgroup webu (reštart webu by ich ukončil)
web_busy() {
    local cg procs pid
    cg=$(systemctl show -p ControlGroup --value "$WEB")
    procs="/sys/fs/cgroup${cg}/cgroup.procs"
    [ -n "$cg" ] && [ -r "$procs" ] || return 1
    # grep bez -q (>/dev/null): -q skončí pri prvej zhode a tr pri pipefail
    # môže dostať SIGPIPE -> rúra zlyhá -> „nebeží“ (ShellCheck SC2337)
    while read -r pid; do
        tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null \
            | grep -E '^([^ ]*/)?pgbackrest .*(backup|verify|restore|expire)( |$)' >/dev/null && return 0
    done < "$procs"
    return 1
}

if web_busy; then
    echo "web práve spúšťa zálohu/verify — nereštartujem ho; plánovanie prevezme služba pri najbližšom deployi"
else
    systemctl restart "$WEB"
    echo "web reštartovaný — plánovanie preberá $SCHED"
fi
sleep 5
journalctl -u "$SCHED" -n 15 --no-pager | grep -E 'SCHEDULER|čakám|beží' || true
echo
echo "Kontrola: journalctl -u $SCHED -f   (má byť: [SCHEDULER] plánovač beží (service, …))"
