#!/usr/bin/env bash
# =============================================================================
# Jednorazové (idempotentné) nastavenie backup servera pre CI/CD deploy
# pgBackRest Dashboardu cez účet pbr-deploy.
#
#   sudo bash deploy/setup-server.sh [cesta/k/pbr_deploy.pub]
#
# Predpoklad: dashboard už beží podľa README (systemd pgbrdashboard.service,
# /opt/pgbrdashboard/{app,venv,data,logs}, služba ako pgbackrest).
#
# Model práv (least privilege):
#   - skupina pbrdash-deploy vlastní app/ venv/ backups/ deploy/ (setgid,
#     group-writable); členmi sú pbr-deploy a pgbackrest (služba potrebuje
#     čítať kód a zapisovať __pycache__)
#   - pbr-deploy NIE je v pgbackrest — nečíta data/ (hash hesla, plány)
#     ani pgBackRest repozitár / SSH kľúč pgbackrest
#   - sudoers: pbr-deploy smie LEN `systemctl restart pgbrdashboard.service`
#   - deploy.sh prichádza v balíčku z CI a beží ako pbr-deploy;
#     jeho posledná verzia je v deploy/deploy.sh, /opt/pgbrdashboard/deploy.sh
#     je na ňu symlink (ručné spúšťanie po starom)
# =============================================================================
set -euo pipefail

BASE="${PBR_DASH_DIR:-/opt/pgbrdashboard}"
SVC_USER="pgbackrest"
DEPLOY_USER="pbr-deploy"
DEPLOY_GROUP="pbrdash-deploy"
SERVICE="pgbrdashboard.service"
PUBKEY_FILE="${1:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"

die() { echo "CHYBA: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "spusti ako root (sudo)"
id "$SVC_USER" >/dev/null 2>&1 || die "účet $SVC_USER neexistuje — je dashboard nasadený podľa README?"
for d in app venv data; do [ -d "$BASE/$d" ] || die "chýba $BASE/$d"; done
command -v rsync >/dev/null || die "chýba rsync (apt install rsync)"
command -v flock >/dev/null || die "chýba flock (util-linux)"

# ── účet a skupiny ───────────────────────────────────────────────────────────
if ! id "$DEPLOY_USER" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash "$DEPLOY_USER"
    passwd --lock "$DEPLOY_USER" >/dev/null      # len SSH kľúč, žiadne heslo
    echo "vytvorený účet $DEPLOY_USER"
fi
getent group "$DEPLOY_GROUP" >/dev/null || { groupadd --system "$DEPLOY_GROUP"; echo "vytvorená skupina $DEPLOY_GROUP"; }
usermod -aG "$DEPLOY_GROUP" "$DEPLOY_USER"
usermod -aG "$DEPLOY_GROUP" "$SVC_USER"
# pbr-deploy nesmie byť v skupine služby
if id -nG "$DEPLOY_USER" | tr ' ' '\n' | grep -x "$SVC_USER" >/dev/null; then
    gpasswd -d "$DEPLOY_USER" "$SVC_USER" >/dev/null
    echo "$DEPLOY_USER odobratý zo skupiny $SVC_USER"
fi

HOME_DIR=$(getent passwd "$DEPLOY_USER" | cut -d: -f6)
chmod 700 "$HOME_DIR"      # CI sem nahráva balíček — vidí ho len pbr-deploy
if [ -n "$PUBKEY_FILE" ]; then
    [ -f "$PUBKEY_FILE" ] || die "súbor $PUBKEY_FILE neexistuje"
    install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$HOME_DIR/.ssh"
    AK="$HOME_DIR/.ssh/authorized_keys"
    touch "$AK"
    grep -qxF "$(cat "$PUBKEY_FILE")" "$AK" || cat "$PUBKEY_FILE" >> "$AK"
    chown "$DEPLOY_USER:$DEPLOY_USER" "$AK"
    chmod 600 "$AK"
    echo "public kľúč pridaný do $AK"
fi

# ── práva na adresáre ────────────────────────────────────────────────────────
install -d -o "$SVC_USER" -g "$DEPLOY_GROUP" -m 2775 "$BASE/backups" "$BASE/deploy"
for d in app venv backups deploy; do
    chgrp -R "$DEPLOY_GROUP" "$BASE/$d"
    chmod -R g+rwX "$BASE/$d"
    find "$BASE/$d" -type d -exec chmod g+s {} +
done
touch "$BASE/deploy/.lock"
chmod 664 "$BASE/deploy/.lock"

# Zálohy data/ z prvej verzie deploy.sh obsahujú dashboard_pass.hash a boli
# čitateľné pre deploy účet — patria len rootovi (deploy ich už nerobí).
shopt -s nullglob
for f in "$BASE"/backups/*_data.tar.gz; do
    chown root:root "$f"; chmod 600 "$f"
done
shopt -u nullglob

# Súčasná verzia na serveri — bez nej by prvý deploy nevedel posúdiť downgrade
if [ ! -f "$BASE/deploy/VERSION" ]; then
    echo "0" > "$BASE/deploy/VERSION"
    chgrp "$DEPLOY_GROUP" "$BASE/deploy/VERSION"; chmod 664 "$BASE/deploy/VERSION"
fi

# Prvotná kópia (ďalšie verzie uloží sám deploy.sh z balíčka). Predtým bol
# $BASE/deploy.sh root-owned súbor — nič nechránil (beží ako pbr-deploy a
# kto ovláda CI, nasadí aj kód appky), len sa musel ručne aktualizovať.
[ -f "$BASE/deploy/deploy.sh" ] || install -g "$DEPLOY_GROUP" -m 775 "$HERE/deploy.sh" "$BASE/deploy/deploy.sh"
ln -sfn deploy/deploy.sh "$BASE/deploy.sh"

# ── sudoers ──────────────────────────────────────────────────────────────────
SUDOERS=/etc/sudoers.d/pgbrdashboard-deploy
TMP=$(mktemp)
cat > "$TMP" <<EOF
# CI/CD deploy pgBackRest Dashboardu (deploy/setup-server.sh) — len reštart služby
$DEPLOY_USER ALL=(root) NOPASSWD: /usr/bin/systemctl restart $SERVICE
EOF
visudo -cf "$TMP" >/dev/null || { rm -f "$TMP"; die "sudoers syntax"; }
install -o root -g root -m 440 "$TMP" "$SUDOERS"
rm -f "$TMP"

echo
echo "Hotovo — $DEPLOY_USER: $(id -nG "$DEPLOY_USER")"
echo "Služba $SVC_USER dostane skupinu $DEPLOY_GROUP až po reštarte — spusti"
echo "deploy.sh --update (reštartuje ju), alebo: sudo systemctl restart $SERVICE"
