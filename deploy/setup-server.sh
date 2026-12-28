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
#   - NIE je to izolácia: kód, ktorý pbr-deploy nasadí, beží ako pgbackrest a
#     k repozitáru aj kľúčom sa dostane. SSH kľúč pbr-deploy chráň ako samotné zálohy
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

# Súbory v adresároch, kam môže zapisovať pbr-deploy alebo služba, nevytvára ani
# nemení root: podstrčený symlink by ho presmeroval na systémový súbor.
#   as_deploy 'príkazy sh' [argumenty $1 $2 …]
as_deploy() {
    local script="$1"; shift
    (cd / && runuser -u "$DEPLOY_USER" -- sh -c "umask 0002; $script" sh "$@")
}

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
    AK="$HOME_DIR/.ssh/authorized_keys"
    as_deploy 'umask 077; mkdir -p "$1/.ssh" && chmod 700 "$1/.ssh" && touch "$2" && chmod 600 "$2" &&
               { grep -qxF -- "$3" "$2" || printf "%s\n" "$3" >> "$2"; }' \
        "$HOME_DIR" "$AK" "$(cat "$PUBKEY_FILE")" || die "kľúč sa nepodarilo zapísať do $AK"
    echo "public kľúč pridaný do $AK"
fi

# ── práva na adresáre ────────────────────────────────────────────────────────
install -d -o "$SVC_USER" -g "$DEPLOY_GROUP" -m 2775 "$BASE/backups" "$BASE/deploy"
for d in app venv backups deploy; do
    chgrp -R "$DEPLOY_GROUP" "$BASE/$d"
    chmod -R g+rwX "$BASE/$d"
    find "$BASE/$d" -type d -exec chmod g+s {} +
done
as_deploy '[ -e "$1" ] || : > "$1"' "$BASE/deploy/.lock" || die "nedá sa vytvoriť $BASE/deploy/.lock"

# Súčasná verzia na serveri — bez nej by prvý deploy nevedel posúdiť downgrade
as_deploy '[ -f "$1" ] || echo 0 > "$1"' "$BASE/deploy/VERSION" || die "nedá sa vytvoriť $BASE/deploy/VERSION"

# Prvotná kópia (ďalšie verzie uloží sám deploy.sh z balíčka). Beží ako
# pbr-deploy, preto nemusí patriť rootovi.
as_deploy '[ -f "$1" ] || { cat > "$1" && chmod 775 "$1"; }' "$BASE/deploy/deploy.sh" < "$HERE/deploy.sh" \
    || die "nedá sa vytvoriť $BASE/deploy/deploy.sh"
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
