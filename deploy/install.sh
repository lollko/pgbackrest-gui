#!/usr/bin/env bash
# =============================================================================
# First installation of pgBackRest Dashboard on the backup (repository) host.
#
#   sudo bash deploy/install.sh                      # asks for the admin password
#   echo "$PW" | sudo bash deploy/install.sh         # non-interactive, first line of stdin
#
# Run it from an extracted release package or a repository checkout. It installs
# into /opt/pgbrdashboard and never overwrites an existing installation or
# /etc/pgbrdashboard/environment. Existing pgBackRest directories are not changed.
# Upgrades: deploy/setup-server.sh (once), then deploy.sh --update.
# =============================================================================
set -euo pipefail
umask 022

BASE=/opt/pgbrdashboard
SVC_USER=pgbackrest
ENV_FILE=/etc/pgbrdashboard/environment
UNIT=pgbrdashboard.service
HEALTH_URL=http://127.0.0.1:8080/healthz
SRC="$(cd "$(dirname "$0")/.." && pwd)"

die() { echo "ERROR: $*" >&2; exit 1; }
step() { echo "==> $*"; }

# ── checks (nothing is changed before they pass) ─────────────────────────────
[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
for f in dashboard/app/app.py dashboard/VERSION dashboard/requirements.txt \
         deploy/environment.example deploy/$UNIT deploy/pgbrdashboard-hardening.conf; do
    [ -f "$SRC/$f" ] || die "missing $SRC/$f"
done
[ ! -e "$BASE/app" ] || die "$BASE/app already exists — use deploy.sh --update to upgrade"
[ ! -e "/etc/systemd/system/$UNIT" ] || die "/etc/systemd/system/$UNIT already exists"
for c in python3 curl systemctl systemd-tmpfiles; do
    command -v "$c" >/dev/null || die "missing command: $c"
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "Python 3.11 or newer is required"
python3 -c 'import ensurepip' 2>/dev/null || die "missing the Python venv module (Debian/Ubuntu: apt install python3-venv)"
command -v pgbackrest >/dev/null || die "pgbackrest is not installed"
[ -f /etc/pgbackrest/pgbackrest.conf ] || [ -f /etc/pgbackrest.conf ] || die "no pgbackrest.conf found"
for d in /var/lib/pgbackrest /var/log/pgbackrest /tmp/pgbackrest; do
    if [ -d "$d" ] && [ "$(stat -c %U "$d")" != "$SVC_USER" ]; then
        die "$d belongs to $(stat -c %U "$d"), but the dashboard runs pgBackRest as $SVC_USER — see README, Requirements"
    fi
done

if [ -t 0 ]; then
    read -rsp "Password for the dashboard user 'admin': " PW; echo
    read -rsp "Repeat the password: " PW2; echo
    [ "$PW" = "$PW2" ] || die "the passwords do not match"
else
    IFS= read -r PW || true
fi
[ "${#PW}" -ge 8 ] || die "the password must have at least 8 characters"

# ── user and directories ─────────────────────────────────────────────────────
if ! id "$SVC_USER" >/dev/null 2>&1; then
    step "creating user $SVC_USER"
    useradd --create-home --shell /bin/bash "$SVC_USER"
fi
[ -d "/home/$SVC_USER" ] || die "/home/$SVC_USER does not exist (the systemd units need it)"
for d in /var/lib/pgbackrest /var/log/pgbackrest; do
    [ -d "$d" ] || install -d -o "$SVC_USER" -g "$SVC_USER" -m 750 "$d"
done
# the lock directory must exist after every reboot before the service starts
echo "d /tmp/pgbackrest 0770 $SVC_USER $SVC_USER -" > /etc/tmpfiles.d/pgbrdashboard.conf
systemd-tmpfiles --create /etc/tmpfiles.d/pgbrdashboard.conf

# ── virtualenv first: a failed download leaves no half-installed app ─────────
step "installing Python dependencies"
install -d "$BASE"
python3 -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install --disable-pip-version-check -q -r "$SRC/dashboard/requirements.txt"

step "installing the application"
install -d -o "$SVC_USER" -g "$SVC_USER" -m 750 "$BASE/data" "$BASE/logs" "$BASE/logs/verify"
install -d "$BASE/deploy" "$BASE/backups"
cp "$SRC/dashboard/VERSION" "$SRC/dashboard/requirements.txt" "$BASE/deploy/"
if [ -f "$SRC/CHANGELOG.md" ]; then cp "$SRC/CHANGELOG.md" "$BASE/deploy/"; fi
cp -r "$SRC/dashboard/app" "$BASE/app"

# ── configuration ────────────────────────────────────────────────────────────
install -d /etc/pgbrdashboard
if [ -f "$ENV_FILE" ]; then
    step "keeping the existing $ENV_FILE"
else
    step "creating $ENV_FILE with random secrets"
    install -m 640 -o root -g "$SVC_USER" /dev/null "$ENV_FILE"
    python3 - "$SRC/deploy/environment.example" > "$ENV_FILE" <<'PY'
import re
import secrets
import sys
text = open(sys.argv[1], encoding='utf-8').read()
sys.stdout.write(re.sub(r'(?m)^(SECRET_KEY|ZABBIX_API_TOKEN)=CHANGE_ME$',
                        lambda m: f'{m.group(1)}={secrets.token_hex(32)}', text))
PY
fi
HASH_FILE="$BASE/data/dashboard_pass.hash"
install -m 640 -o root -g "$SVC_USER" /dev/null "$HASH_FILE"
printf '%s' "$PW" | "$BASE/venv/bin/python" -c \
    'import sys; from werkzeug.security import generate_password_hash as g; print(g(sys.stdin.read()))' > "$HASH_FILE"

# ── service ──────────────────────────────────────────────────────────────────
step "starting $UNIT"
install -m 644 "$SRC/deploy/$UNIT" "/etc/systemd/system/$UNIT"
install -D -m 644 "$SRC/deploy/pgbrdashboard-hardening.conf" "/etc/systemd/system/$UNIT.d/hardening.conf"
systemctl daemon-reload
systemctl enable --now "$UNIT"
for _ in $(seq 1 30); do
    if curl -fs -o /dev/null --max-time 3 "$HEALTH_URL"; then
        echo
        echo "Done — v$(cat "$BASE/deploy/VERSION") is running at http://127.0.0.1:8080 (user: admin)"
        echo "Next: put an HTTPS reverse proxy in front of it. Settings: $ENV_FILE"
        exit 0
    fi
    sleep 1
done
systemctl status "$UNIT" --no-pager -n 30 || true
tail -n 40 /var/log/pgbrdashboard/error.log 2>/dev/null || true
die "the service did not answer at $HEALTH_URL"
