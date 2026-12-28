# Changelog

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
