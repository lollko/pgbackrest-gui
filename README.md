# pgBackRest Dashboard

[![CI](https://github.com/lollko/pgbackrest-gui/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lollko/pgbackrest-gui/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/lollko/pgbackrest-gui)](https://github.com/lollko/pgbackrest-gui/releases/latest)
[![License: MIT](https://img.shields.io/github/license/lollko/pgbackrest-gui)](LICENSE)

**See at a glance whether your PostgreSQL backups are healthy, and how far back you
can restore.** A self-hosted web dashboard for [pgBackRest](https://pgbackrest.org):
monitor, schedule and verify backups from the browser.

![Tour: overview, running backup, WAL gap, scheduler and SLA report](docs/screenshots/demo.gif)

**[Try the demo](#try-the-demo)** ·
**[Installation guide](https://github.com/lollko/pgbackrest-gui/wiki/Installation-Guide)** ·
**[Návod po slovensky](https://github.com/lollko/pgbackrest-gui/wiki/Instalacny-navod)** ·
**[Changelog](CHANGELOG.md)**

## Why

`pgbackrest info` prints only the first and last archived WAL segment. If one in between
is missing, it still looks fine, and without a regular `pgbackrest verify` you may find
out during a restore. The dashboard looks for such gaps and shows the time range you can
really restore to:

![A gap in the WAL archive and the recovery window after it](docs/screenshots/wal-gap.png)

## Try the demo

It shows invented databases, one of them with a WAL gap. You do not need pgBackRest or
PostgreSQL, and there is nothing to clone:

```bash
docker build -t pgbackrest-gui-demo -f tools/demo.Dockerfile "https://github.com/lollko/pgbackrest-gui.git#main"
docker run --rm -p 127.0.0.1:5055:5055 pgbackrest-gui-demo
```

Open <http://127.0.0.1:5055> and select **test-orders** to see the gap.

<details>
<summary>Without Docker (Linux, Python 3.11+)</summary>

```bash
git clone https://github.com/lollko/pgbackrest-gui.git
cd pgbackrest-gui
python3 -m venv .venv
.venv/bin/pip install -r dashboard/requirements.txt
.venv/bin/python tools/demo.py
```

</details>

## Features

**Monitoring**
- Status of all stanzas, last backup, WAL age, sizes and a backup timeline
- Live progress of running backups with speed and ETA, log viewer
- Repository usage history and an estimate of when the disk fills up
- Reasons for failed runs in plain language, SLA report with CSV export
- Zabbix 7.4 template with low-level discovery

**Backups and recovery**
- Scheduled and manual backups (full / diff / incr) and verify, with a queue
- Recovery window (PITR) with WAL gap detection
- Restore command generator: the dashboard shows the command, it never runs it
- Maintenance mode that silences alerts for a stanza

**Security**
- Local account, Active Directory (LDAPS) or Microsoft Entra ID sign-in
- Audit log, rate limiting, server-side logout
- No external requests from the browser: all frontend libraries are bundled

The interface is in English and Slovak.

<details>
<summary>More screenshots</summary>

**Overview**
![Backup overview with status, backup age and timeline](docs/screenshots/overview.png)

**Stanza detail: live progress, recovery window and restore command**
![Stanza detail](docs/screenshots/stanza.png)

**Scheduler**
![Scheduler](docs/screenshots/scheduler.png)

**SLA report**
![SLA report](docs/screenshots/report.png)

**Backup server**
![Backup server](docs/screenshots/server.png)

</details>

All data in the screenshots is invented.

## Good to know

- It runs on the backup (repository) host and calls the `pgbackrest` binary there.
  The dashboard itself installs nothing on the database servers.
- The recovery window, WAL gap detection and repository usage need `repo1` on a local
  file system. They do not work with S3 or other object storage yet.
- Everyone who can log in is an administrator; there are no read-only accounts.
- Code comments and service logs are in Slovak.
- It is an independent project, not affiliated with pgBackRest.

## Installation

This is the short version for a server where pgBackRest already runs. The
[installation guide](https://github.com/lollko/pgbackrest-gui/wiki/Installation-Guide)
starts with two empty servers and explains every step.

### Requirements

- Linux with systemd and Python 3.11 or newer (including the `venv` module)
- pgBackRest installed on this host, with stanzas in `/etc/pgbackrest/pgbackrest.conf`
- pgBackRest runs as user `pgbackrest` with home `/home/pgbackrest` and the
  repository in `/var/lib/pgbackrest`

If your user or paths differ, change them in the files under `deploy/` first. The
installer stops if existing pgBackRest directories belong to another user.

### Install

Download the package and its `.sha256` file from
[Releases](https://github.com/lollko/pgbackrest-gui/releases), then:

```bash
sha256sum -c pgbrdashboard-1.4.0.tar.gz.sha256
mkdir pgbrdashboard-1.4.0
tar xzf pgbrdashboard-1.4.0.tar.gz -C pgbrdashboard-1.4.0
sudo bash pgbrdashboard-1.4.0/deploy/install.sh
```

The installer asks for the admin password, generates the secrets, installs
everything into `/opt/pgbrdashboard` and starts the service on `127.0.0.1:8080`.

Put a TLS reverse proxy in front of port 8080. Session cookies are HTTPS-only by
default; see `SESSION_COOKIE_SECURE`, `ALLOWED_HOSTS` and `TRUSTED_PROXIES` in
[`deploy/environment.example`](deploy/environment.example), which documents all
common settings.

### Sign in with Microsoft

Off by default. It needs a working Active Directory login: Microsoft confirms who
the user is, the AD group still decides who has access. Fill in
[`deploy/oidc.env.example`](deploy/oidc.env.example), save it as
`/etc/pgbrdashboard/oidc.env` and set `OIDC_ENABLED=1`. Setting it to `0` turns it
off again, without a restart.

### Backup plans

A new installation plans nothing. Add plans on the scheduler page, or set
`AUTO_PLANS=1` in `/etc/pgbrdashboard/environment` and restart the service to get
default backup plans and a weekly verify for every stanza. If you already run
pgBackRest from cron, remove those jobs first or backups will run twice.

### Scheduler service

By default the web process also runs the scheduler, so restarting it interrupts
running backups. A separate service avoids that. Run the script from a directory
owned by root and not writable by others (paths are relative to the extracted package):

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
sudo -u pbr-deploy /opt/pgbrdashboard/deploy.sh --update /tmp/pgbrdashboard-1.4.0.tar.gz
```

## Stanza environments

Badges, automatic plans and Zabbix thresholds depend on the environment, which is
read from words in the stanza name: `prod-pg01`, `billing_test`, `dev-db`. For
other naming schemes set `STANZA_ENV_REGEX`.

## Zabbix

Import [`zabbix/pgbackrest_dashboard_template.yaml`](zabbix/pgbackrest_dashboard_template.yaml)
and set the `{$PBR_URL}` and `{$PBR_TOKEN}` macros on the host. The YAML is
generated: edit `zabbix/gen_template.py` and run it.

## Contributing

Ideas, bug reports and pull requests are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).
If the dashboard is useful to you, a ⭐ helps others find it.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r dashboard/requirements-dev.txt
cd dashboard
../.venv/bin/python -m pytest tests
../.venv/bin/ruff check app tests ../zabbix ../tools
```

Dependencies are listed in `requirements*.in` and locked with hashes in
`requirements*.txt`. After changing the `.in` files, run in `dashboard` with
Python 3.11:

```bash
pip-compile --generate-hashes --allow-unsafe --strip-extras requirements.in
pip-compile --generate-hashes --allow-unsafe --strip-extras requirements-dev.in
```

### Release

Update `dashboard/VERSION` and `CHANGELOG.md`, then push a matching tag
(`v1.4.0`). GitHub Actions tests the installation, upgrade and rollback on a
clean machine and publishes the package.

## License

[MIT](LICENSE)
