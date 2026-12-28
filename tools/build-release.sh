#!/usr/bin/env bash
# Builds dist/pgbrdashboard-<version>.tar.gz and its SHA-256 from a commit.
#   bash tools/build-release.sh [commit]      (default: HEAD)
set -euo pipefail
cd "$(dirname "$0")/.."
REF="${1:-HEAD}"
V=$(git show "$REF:dashboard/VERSION" | tr -d '[:space:]')
OUT="pgbrdashboard-$V.tar.gz"
mkdir -p dist
git archive --format=tar "$REF" README.md LICENSE SECURITY.md CHANGELOG.md deploy \
    dashboard/VERSION dashboard/requirements.txt dashboard/app \
    zabbix/pgbackrest_dashboard_template.yaml | gzip -9n > "dist/$OUT"
(cd dist && sha256sum "$OUT" | tee "$OUT.sha256")
