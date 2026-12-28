#!/usr/bin/env bash
# CI only: installs the package on a disposable machine, then upgrades it and
# checks that a broken version is rolled back. Changes the system — do not run it
# on a real server.
set -euo pipefail
[ "${CI:-}" = true ] || { echo "CI only"; exit 1; }
PKG=$(readlink -f "$1")
URL=http://127.0.0.1:8080
W=$(mktemp -d); chmod 755 "$W"
on_exit() {
    local rc=$?
    if [ "$rc" -ne 0 ]; then
        sudo journalctl -u pgbrdashboard -u pgbrdashboard-scheduler --no-pager -n 60
        # the annotation is visible without signing in to GitHub
        echo "::error title=Installation test::last OK: ${LAST:-none} | $(sudo tail -n 3 /var/log/pgbrdashboard/error.log 2>/dev/null | tr '\n' ' ')"
    fi
    exit "$rc"
}
trap on_exit EXIT
LAST=""
ok() { LAST="$*"; echo "OK: $*"; }
eq() { [ "$2" = "$3" ] || { echo "FAILED: $1 (got '$2', expected '$3')"; exit 1; }; ok "$1"; }

# pgBackRest repository host with user pgbackrest
sudo rm -rf /var/lib/pgbackrest /var/log/pgbackrest /tmp/pgbackrest
printf '[global]\nrepo1-path=/var/lib/pgbackrest\n\n[test-pg01]\npg1-host=192.0.2.10\npg1-path=/var/lib/postgresql/17/main\n' \
    | sudo tee /etc/pgbackrest.conf >/dev/null
sudo install -D -m 644 /etc/pgbackrest.conf /etc/pgbackrest/pgbackrest.conf

mkdir "$W/pkg" && tar xzf "$PKG" -C "$W/pkg"
PW=$(python3 -c 'import secrets; print(secrets.token_hex(12))')
echo "$PW" | sudo bash "$W/pkg/deploy/install.sh"
V=$(cat "$W/pkg/dashboard/VERSION")
eq "installed v$V" "$(curl -s $URL/healthz)" ok

login() { curl -s -o /dev/null -w '%{http_code}' --data-urlencode "username=admin" --data-urlencode "password=$1" $URL/login; }
eq "login works" "$(login "$PW")" 302
eq "wrong password is rejected" "$(login wrong-password)" 200
if sudo grep -q "^[A-Z_]*=CHANGE_ME" /etc/pgbrdashboard/environment; then echo "default secrets left"; exit 1; fi
if echo "$PW" | sudo bash "$W/pkg/deploy/install.sh" >/dev/null 2>&1; then echo "second install was not refused"; exit 1; fi
ok "existing installation is not overwritten"

eq "health without login shows only the status" "$(curl -s $URL/api/health | python3 -c 'import json,sys; print(*json.load(sys.stdin))')" status

sudo bash "$W/pkg/deploy/setup-server.sh" >/dev/null
# root must not follow symlinks planted by the deploy account or the service
sudo install -m 600 /dev/null /root/victim
ssh-keygen -q -t ed25519 -N "" -f "$W/key"
sudo -u pbr-deploy mkdir -m 700 /home/pbr-deploy/.ssh
for link in /opt/pgbrdashboard/deploy/.lock /home/pbr-deploy/.ssh/authorized_keys; do
    sudo -u pbr-deploy ln -sfn /root/victim "$link"
    if sudo bash "$W/pkg/deploy/setup-server.sh" "$W/key.pub" >/dev/null 2>&1; then echo "symlink $link was not refused"; exit 1; fi
    eq "symlink $link does not change a root file" "$(sudo stat -c '%U %a %s' /root/victim)" "root 600 0"
    sudo -u pbr-deploy rm -f "$link"
done
sudo bash "$W/pkg/deploy/setup-server.sh" "$W/key.pub" >/dev/null
sudo bash "$W/pkg/deploy/setup-server.sh" "$W/key.pub" >/dev/null
eq "deploy key is added once" "$(sudo -u pbr-deploy sh -c 'stat -c "%U %a" ~/.ssh/authorized_keys; wc -l < ~/.ssh/authorized_keys' | xargs)" "pbr-deploy 600 1"
sudo install -d -m 755 /root/pgbrd
sudo install -m 644 "$W"/pkg/deploy/* /root/pgbrd/
sudo bash /root/pgbrd/install-scheduler.sh
sudo bash /root/pgbrd/install-logging.sh
sleep 3
sudo systemctl is-active pgbrdashboard pgbrdashboard-scheduler
ok "scheduler service and logging"

pack() { echo "$1" > "$W/pkg/dashboard/VERSION"; tar czf "$W/pgbrdashboard-$1.tar.gz" -C "$W/pkg" .; }
update() { (cd / && sudo -u pbr-deploy env PBR_DASH_HEALTH_TIMEOUT=15 /opt/pgbrdashboard/deploy.sh --update "$W/pgbrdashboard-$1.tar.gz"); }
current() { cat /opt/pgbrdashboard/deploy/VERSION; }

pack "$V.1"; update "$V.1"
eq "upgraded version" "$(current)" "$V.1"
eq "healthy after upgrade" "$(curl -s $URL/healthz)" ok

echo 'raise RuntimeError("broken release")' >> "$W/pkg/dashboard/app/app.py"
pack "$V.2"
if update "$V.2"; then echo "broken version was accepted"; exit 1; fi
eq "broken $V.2 rolled back" "$(current)" "$V.1"
eq "healthy after rollback" "$(curl -s $URL/healthz)" ok
eq "login after rollback" "$(login "$PW")" 302
