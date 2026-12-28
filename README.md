# pgBackRest Dashboard

A web dashboard for monitoring and scheduling PostgreSQL backups made with
[pgBackRest](https://pgbackrest.org). It runs directly on the backup
(repository) host and uses the `pgbackrest` binary installed there.

> The user interface, code comments and log messages are currently in **Slovak**.
> This is an independent project, not affiliated with pgBackRest.

## Features

- Overview of all stanzas: status, last backup, WAL age, sizes, backup heatmap
- Backup history and detail, live progress with speed and ETA, log viewer
- Manual and scheduled backups (full / diff / incr) and verify, with a queue
- Recovery window (PITR) with WAL gap detection and a restore command generator
  — the dashboard only displays restore commands, it never runs them
- Reasons for failed runs, maintenance mode, SLA report with CSV export
- Repository capacity history and estimate
- Local account or Active Directory (LDAPS) login, audit log, rate limiting
- Zabbix 7.4 template with low-level discovery

Stack: Python 3.11, Flask 3, APScheduler, Vue 3, Bootstrap 5.3, Chart.js.
Frontend libraries are loaded from public CDNs, so browsers need access to them.

## Try the UI locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r dashboard/requirements.txt
.venv/bin/python tools/devserver.py     # http://127.0.0.1:5055, admin / dev
```

This runs without pgBackRest, so the stanza has no backups.

## Installation

Requirements: Linux with systemd, Python 3.11, a working pgBackRest repository
host with stanzas in `/etc/pgbackrest/pgbackrest.conf`. The examples assume that
pgBackRest runs as user `pgbackrest` with home `/home/pgbackrest` and the
repository in `/var/lib/pgbackrest`. If yours differ, change them in the unit
files, scripts and environment file first.

Run from a checkout of this repository, as root:

```bash
install -d -o pgbackrest -g pgbackrest /opt/pgbrdashboard/{app,data,logs/verify}
# pgBackRest lock directory; must exist after every reboot before the service starts
echo 'd /tmp/pgbackrest 0770 pgbackrest pgbackrest -' > /etc/tmpfiles.d/pgbackrest.conf
systemd-tmpfiles --create /etc/tmpfiles.d/pgbackrest.conf
cp -r dashboard/app/. /opt/pgbrdashboard/app/
cp dashboard/VERSION /opt/pgbrdashboard/VERSION
python3 -m venv /opt/pgbrdashboard/venv
/opt/pgbrdashboard/venv/bin/pip install -r dashboard/requirements.txt

install -d /etc/pgbrdashboard
install -m 640 -o root -g pgbackrest deploy/environment.example /etc/pgbrdashboard/environment
```

Edit `/etc/pgbrdashboard/environment` (at least `SECRET_KEY` and
`ZABBIX_API_TOKEN`), then create the password hash. It prompts for the password,
so it does not end up in the shell history:

```bash
/opt/pgbrdashboard/venv/bin/python -c 'import getpass; from werkzeug.security import generate_password_hash as g; print(g(getpass.getpass()))' > /opt/pgbrdashboard/data/dashboard_pass.hash
chown root:pgbackrest /opt/pgbrdashboard/data/dashboard_pass.hash
chmod 640 /opt/pgbrdashboard/data/dashboard_pass.hash

install -m 644 deploy/pgbrdashboard.service /etc/systemd/system/
install -D -m 644 deploy/pgbrdashboard-hardening.conf /etc/systemd/system/pgbrdashboard.service.d/hardening.conf
systemctl daemon-reload
systemctl enable --now pgbrdashboard
curl -s http://127.0.0.1:8080/healthz
```

Put a TLS reverse proxy in front of port 8080. Session cookies are HTTPS-only by
default; see `SESSION_COOKIE_SECURE`, `ALLOWED_HOSTS` and `TRUSTED_PROXIES` in
[`deploy/environment.example`](deploy/environment.example), which documents all
common settings.

### Scheduler service

By default the web process also runs the scheduler, so restarting it interrupts
running backups. A separate service avoids that. Run the script from a directory
owned by root and not writable by others:

```bash
install -d -m 755 /root/pgbrdashboard-deploy
install -m 644 deploy/* /root/pgbrdashboard-deploy/
bash /root/pgbrdashboard-deploy/install-scheduler.sh
```

### Service logs

`install-logging.sh` from the same root-owned directory sets up log rotation for
`/var/log/pgbrdashboard`:

```bash
bash /root/pgbrdashboard-deploy/install-logging.sh
```

### Upgrades

Run `bash deploy/setup-server.sh` once as root. It creates the unprivileged
`pbr-deploy` account and the directories that upgrades need. After that,
`deploy.sh --update` backs up the app, installs the new
version, checks its health and rolls back on failure:

```bash
V=$(cat dashboard/VERSION)
git archive --format=tar.gz -o "pgbrdashboard-$V.tar.gz" HEAD dashboard deploy CHANGELOG.md
/opt/pgbrdashboard/deploy.sh --update "pgbrdashboard-$V.tar.gz"
```

## Stanza environments

Badges, automatic plans and Zabbix thresholds depend on the environment, which is
read from words in the stanza name: `prod-pg01`, `billing_test`, `dev-db`. For
other naming schemes set `STANZA_ENV_REGEX`.

## Zabbix

Import [`zabbix/pgbackrest_dashboard_template.yaml`](zabbix/pgbackrest_dashboard_template.yaml)
and set the `{$PBR_URL}` and `{$PBR_TOKEN}` macros on the host. The YAML is
generated: edit `zabbix/gen_template.py` and run it.

## Development

```bash
.venv/bin/pip install -r dashboard/requirements-dev.txt
cd dashboard
../.venv/bin/python -m pytest tests
../.venv/bin/ruff check app tests ../zabbix ../tools
```

## License

[MIT](LICENSE)
