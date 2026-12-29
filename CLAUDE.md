# pgBackRest Dashboard — notes for Claude

Why things are the way they are, and what to check before changing them.
Installation and configuration are in `README.md` and `deploy/environment.example`.

## Overview

- Flask 3 backend in `dashboard/app`: `app.py` only assembles the app, routes are in
  `routes_*.py`, logic in `*_logic.py`, login in `auth.py`.
- Vue 3 + Bootstrap + Chart.js, no build step: templates are in the HTML pages,
  scripts in `static/js`.
- Runs on the backup server as user `pgbackrest` and calls the `pgbackrest` binary.
  State is kept in files under `data/`; there is no database.
- Code comments, logs and audit entries are in Slovak. README, changelog, commit
  messages and `*.example` files are in English.

## Deliberate decisions — do not "fix" these

- **The dashboard never runs a restore.** It only shows the command to copy. Do not
  add an endpoint or button that starts one.
- **One gunicorn worker with threads.** The scheduler starts when `app.py` is
  imported, and the login counters and ended sessions live in process memory. More
  workers would break the login limits and logout.
- **`'unsafe-eval'` in the CSP.** Vue compiles the in-page templates at runtime.
  Inline scripts stay forbidden, so put JavaScript in `static/js`.
- **No CDN.** Libraries are bundled in `static/vendor` and the CSP allows only
  `'self'`. When updating one, follow `static/vendor/README.md` (version, link, hash).
- **pgBackRest is called with an argument list, never through a shell.** Check stanza
  names with `is_valid_stanza()` before using them in a command or path.
- **Active Directory works only over `ldaps://`** with a verified certificate. Do not
  switch to `ssl.create_default_context()`: since Python 3.13 it also rejects internal
  CA certificates that were accepted before (for example without an AKI).
- **Microsoft sign-in is off by default** (`OIDC_ENABLED`). Microsoft only confirms
  who the user is; access always comes from the AD group. It does not work without
  LDAP.
- **The local account stays** as a way in when AD is down. Every use is logged.
- **Logout is remembered on the server** (`revoked_sessions.py`), because deleting a
  cookie does not invalidate a copy of it. Activity does not extend a session.
- **`X-Forwarded-For` is trusted only from `TRUSTED_PROXIES`.** Use
  `extensions.client_ip()`, not `request.remote_addr`, for limits and logs.
- **The Zabbix token belongs in the `X-Auth-Token` header.** URLs end up in access logs.
- **Unauthenticated noise does not go to the audit file** (`to_file=False`), otherwise
  anyone could flood it and push out real entries.
- **The deploy account can only restart the web service.** It must not be able to read
  `data/` or the repository. Keep the sudo rule that narrow.

## Pitfalls

- Vue delimiters are `[[ ]]`. Any other `[[ … ]]` in a page, for example
  `grep [[:space:]]` in the guide, breaks it and leaves it blank.
- `v-html` is used once, for log lines, and `colorLine()` escapes them first. Do not
  pass it anything unescaped.
- In shell examples in the guide, `<placeholder>` is a redirection. Use `STANZA=` with
  `${STANZA:?}` instead.
- `zabbix/pgbackrest_dashboard_template.yaml` is generated. Edit
  `zabbix/gen_template.py` and run it.
- Shell scripts must keep LF line endings.

## Translations

The Slovak text is the translation key, even though the default language is English:

- templates: `{% trans %}…{% endtrans %}` or `_('…')`, English in `app/i18n_en.py`
- JavaScript: `$t('…')` or `pbr.t('…')`, English in `static/js/i18n-en.js`
- messages from the server: written in Slovak, translated in the `/api/*` response
- guide: change both `guide.html` and `guide_en.html`; commands must stay identical

A new text therefore needs both languages. If the user does not speak Slovak, write
the Slovak version for them and say so. `tests/test_i18n.py` finds missing
translations.

## Dependencies

Edit `requirements*.in`, never the generated `requirements*.txt`. Regenerate them with
Python 3.11 using the `pip-compile` commands in `README.md`. The app supports
Python 3.11, 3.12 and 3.13; CI tests all three.

## Checks before a commit

From the repository root, on Linux or WSL (the app uses Linux features such as
`/proc`), with the virtual environment from `README.md`:

```bash
cd dashboard
../.venv/bin/python -m pytest tests -q
../.venv/bin/ruff check app tests ../zabbix ../tools
../.venv/bin/bandit -q -r app -ll
cd ..
.venv/bin/python zabbix/gen_template.py --check
shellcheck -S warning deploy/*.sh tools/*.sh .github/workflows/*.sh
```

- A bug fix needs a test that fails without the fix.
- Look at UI changes in a browser: `tools/demo.py` (or Docker) shows invented databases,
  `tools/devserver.py` an empty dashboard (login `admin` / `dev`, localhost only).
- Use only invented data in tests, examples and screenshots: `example.com`,
  `192.0.2.x`, made-up database names. Never commit real host names, addresses,
  logs or secrets.

## Release (maintainer)

1. Bump `dashboard/VERSION` and the version in the `README.md` commands.
2. Add an entry at the top of `CHANGELOG.md`. It becomes the release notes and the
   "What's new" banner, so write it for users.
3. Push the commit and a matching tag (`vX.Y.Z`). GitHub Actions tests the
   installation, upgrade and rollback and publishes the package.
