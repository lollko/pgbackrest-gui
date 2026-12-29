# pgBackRest Dashboard

A web dashboard for monitoring and scheduling PostgreSQL backups made with
[pgBackRest](https://pgbackrest.org). It runs directly on the backup
(repository) host and uses the `pgbackrest` binary installed there.

> The interface is in **English** and **Slovak** (switch in the top bar, default set by
> `UI_LANG`). Code comments and service logs are in Slovak.
> This is an independent project, not affiliated with pgBackRest.

![Backup overview with status, backup age and timeline](docs/screenshots/overview.png)

<details>
<summary>More screenshots</summary>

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

## Features

- Overview of all stanzas: status, last backup, WAL age, sizes, backup heatmap
- Backup history and detail, live progress with speed and ETA, log viewer
- Manual and scheduled backups (full / diff / incr) and verify, with a queue
- Recovery window (PITR) with WAL gap detection and a restore command generator
  — the dashboard only displays restore commands, it never runs them
- Reasons for failed runs, maintenance mode, SLA report with CSV export
- Repository capacity history and estimate
- Local account or Active Directory (LDAPS) login, optional sign-in with Microsoft
  (Entra ID), audit log, rate limiting
- Zabbix 7.4 template with low-level discovery
- English and Slovak interface

Stack: Python 3.11+, Flask 3, APScheduler, Vue 3, Bootstrap 5.3, Chart.js.
Frontend libraries are bundled, so browsers need no internet access.

## Try the UI locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r dashboard/requirements.txt
.venv/bin/python tools/demo.py     # http://127.0.0.1:5055
```

The demo (Linux only) needs no pgBackRest and shows invented databases.
`tools/devserver.py` starts an empty dashboard instead (login `admin` / `dev`).

## Installation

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
sha256sum -c pgbrdashboard-1.3.0.tar.gz.sha256
mkdir pgbrdashboard-1.3.0
tar xzf pgbrdashboard-1.3.0.tar.gz -C pgbrdashboard-1.3.0
sudo bash pgbrdashboard-1.3.0/deploy/install.sh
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
sudo -u pbr-deploy /opt/pgbrdashboard/deploy.sh --update /tmp/pgbrdashboard-1.3.0.tar.gz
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

Dependencies are listed in `requirements*.in` and locked with hashes in
`requirements*.txt`. After changing the `.in` files, run in `dashboard` with
Python 3.11:

```bash
pip-compile --generate-hashes --allow-unsafe --strip-extras requirements.in
pip-compile --generate-hashes --allow-unsafe --strip-extras requirements-dev.in
```

### Release

Update `dashboard/VERSION` and `CHANGELOG.md`, then push a matching tag
(`v1.3.0`). GitHub Actions tests the installation, upgrade and rollback on a
clean machine and publishes the package.

## License

[MIT](LICENSE)
