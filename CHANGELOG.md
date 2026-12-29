# Changelog

## v1.4.0 — Python 3.13

**2026-12-29** — FEATURE, FIX, CHORE

- **FEATURE** — Python 3.13 is tested and supported, next to 3.11 and
  3.12.
- **FIX** — Active Directory login works on Python 3.13 with certificates from an
  internal CA that the stricter checks in 3.13 would reject. The CA and the host
  name are still verified, and TLS 1.2 is now the minimum on every Python version.
- **CHORE** — bundled libraries: Bootstrap 5.3.0 → 5.3.9, Vue 3.5.43 → 3.5.48,
  Chart.js 4.4.1 → 4.6.4, JetBrains Mono (Fontsource) 5.2.8 → 6.0.1.

## v1.3.1 — sturdier sign-in

**2026-12-29** — SECURITY, FIX

- **SECURITY** — an Active Directory account past its expiry date (*Account
  expires*) can no longer log in, with a password or with Microsoft. A session
  that is already open ends at the next account check (`LDAP_RECHECK_S`,
  10 minutes by default).
- **SECURITY** — sign-in with Microsoft is limited to 20 requests per minute from
  one address. Attempts that fail before the user is identified go to `app.log`
  and the journal only, so they cannot flood the Audit page.
- **FIX** — a Microsoft outage no longer blocks the whole dashboard. At most
  3 requests wait for Microsoft at a time; further sign-ins are offered the
  username and password form right away.
- **FIX** — a damaged address or cookie during sign-in ends with a clear message
  instead of error 500. A damaged list of ended logins no longer breaks logout.
- **FIX** — a logout is written to the audit log once, not again for an old
  cookie. The warning about an unreadable `oidc.env` is logged once, not each time
  the login page opens.

## v1.3.0 — sign in with Microsoft

**2026-12-29** — FEATURE

- **FEATURE** — optional sign-in with Microsoft (Entra ID, OpenID Connect with
  PKCE). It is **off by default** and turned on with `OIDC_ENABLED=1` in
  `/etc/pgbrdashboard/oidc.env` (template: `deploy/oidc.env.example`); changes
  apply without a restart. It needs a working Active Directory login: access is
  still granted by the group `LDAP_ADMIN_GROUP_DN`.
- **CHORE** — new dependencies: requests, PyJWT, cryptography.

## v1.2.5 — real logout

**2026-12-28** — SECURITY, CHORE

- **SECURITY** — logging out now ends the login on the server too. A copied
  session cookie stops working, even after a restart of the web service.
- **SECURITY** — a login lasts `SESSION_LIFETIME_H` (12 hours) from the moment of
  login. Until now an open browser tab kept extending it.
- **SECURITY** — changing the password of the local account ends its old logins.
- **CHORE** — the control socket introduced in gunicorn 25.1 is turned off
  (`app/gunicorn.conf.py`); the dashboard does not use it.
- Everyone has to log in once after the upgrade.

## v1.2.4 — bundled frontend libraries

**2026-12-28** — SECURITY

- **SECURITY** — Vue, Bootstrap, Chart.js and the JetBrains Mono font are part of
  the package instead of being loaded from public CDNs. The Content Security
  Policy no longer allows any other server, and the interface works in browsers
  without internet access. Versions are unchanged.

## v1.2.3 — dependency updates

**2026-12-28** — CHORE

- **CHORE** — gunicorn 23.0.0 → 27.0.1 and Flask-Limiter 3.12 → 4.1.1. gunicorn
  now rejects more kinds of malformed HTTP requests.
- **CHORE** — GitHub Actions `checkout` 7.0.1 and `setup-python` 7.1.0 (CI only).

No configuration changes. `deploy.sh --update` installs the new packages.

## v1.2.2 — security hardening

**2026-12-28** — SECURITY

- **SECURITY** — `setup-server.sh` no longer writes as root into directories
  that `pbr-deploy` or the service can write to. A planted symlink could redirect
  it to a system file.
- **SECURITY** — `/api/health` returns only the overall status without a login.
  Checks and version need a session or the `X-Auth-Token` header.
- **SECURITY** — the Zabbix token in the URL (`?token=`) is off by default. The
  template sends it in a header and is not affected.
- **SECURITY** — all Python dependencies are locked with hashes, GitHub Actions
  are pinned to commits, and dependencies are checked every week.

Existing installations keep their settings: set `ZABBIX_ALLOW_QUERY_TOKEN=0` in
`/etc/pgbrdashboard/environment` yourself. If your own monitoring reads the
details of `/api/health`, add the token header.

## v1.2.1 — Zabbix items without data

**2026-12-28** — FIX

- **FIX** — Zabbix items that have no value yet (AD without LDAP, a stanza
  without a backup) no longer turn "Not supported".
- **FIX** — the guide explains restore error `[038]` right after stopping
  PostgreSQL on Debian and Ubuntu.

Reimport the template after upgrading. Items that are already "Not supported"
stay so until they get their first value.

## v1.2.0 — English Zabbix template

**2026-12-28** — FEATURE, FIX

- **FEATURE** — item names, triggers and descriptions in the Zabbix template are
  in English.
- **FIX** — AD errors, version check errors and reasons for unusual backups in
  `/api/zabbix` now follow `UI_LANG`; they were always in Slovak.

Reimport the template after upgrading. Keys and UUIDs are unchanged, so existing
items keep their history and only the names change. Check any Zabbix actions,
dashboards or maps that match the old Slovak names.

## v1.1.0 — English and Slovak interface

**2026-12-28** — FEATURE

- **FEATURE** — the interface is now in English, including the guide, server
  messages and the CSV report. Switch to Slovak with **SK / ENG** in the top
  bar; the choice is remembered in the browser (cookie `pbr_lang`).
- **FEATURE** — `UI_LANG=sk` in `/etc/pgbrdashboard/environment` makes Slovak the
  default. It also applies to API responses without the cookie, including Zabbix.

Upgrading from v1.0.0 changes the default language to English. Service logs, the
audit file and the Zabbix template stay in Slovak.

## v1.0.0 — first public release

**2026-12-28** — FEATURE

- **FEATURE** — backup overview, history, live progress, recovery window (PITR),
  SLA report and repository capacity history.
- **FEATURE** — manual and scheduled backups and verify, with a queue and an
  optional separate scheduler service. Automatic plans are off by default
  (`AUTO_PLANS=1` turns them on).
- **FEATURE** — local account or Active Directory login, audit log, Zabbix 7.4
  template.
- **FEATURE** — `deploy/install.sh` for the first installation and
  `deploy.sh --update` for upgrades with automatic rollback.

The user interface is in Slovak.
