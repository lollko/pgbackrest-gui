# Security policy

Please report vulnerabilities privately through GitHub
(**Security → Report a vulnerability**), not in a public issue. Only the latest
release receives fixes.

## Deployment notes

- The dashboard can start backups and verifies on your backup server. Do not
  expose it to the internet; run it behind a TLS reverse proxy on an internal
  network.
- Gunicorn binds to `127.0.0.1:8080` by default. If you change that, restrict
  the port to the proxy with a firewall.
- Set `TRUSTED_PROXIES` only to a proxy that always appends or overwrites
  `X-Forwarded-For`.
- Keep `ZABBIX_ALLOW_QUERY_TOKEN=0` so the token is accepted only in a header.
- Protect the SSH key of `pbr-deploy` like the backups themselves. The account
  cannot read the repository directly, but the code it deploys runs as
  `pgbackrest`, which can also connect to the database servers.
- Keep `/etc/pgbrdashboard/environment` and `data/` unreadable for other users.
