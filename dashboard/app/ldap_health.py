"""Zdravie AD prihlásenia — beží v plánovači každých 10 min, ak je LDAP zapnuté.

Pre každý DC z LDAP_URL: TLS spojenie s overením reťaze aj hostname (rovnako
ako pri prihlásení) a koľko dní ešte platí jeho certifikát; potom bind
servisného účtu. Výsledok ide do data/ldap_health.json — číta ho /api/health
(box System Health) a /api/zabbix (ldap_ok, ldap_cert_days_left, …).

Zachytí to, čo by inak nikto nevidel, kým by sa niekto nepokúsil prihlásiť:
expirovaný certifikát DC, chýbajúce CA, vypnutý/zamknutý servisný účet,
expirované heslo servisného účtu, nedostupný DC.
"""
import logging
import os
import socket
import ssl
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import ldap_auth
import scheduler_ipc as ipc

log = logging.getLogger('app')

HEALTH_FILE = os.path.join(ipc.DATA_DIR, 'ldap_health.json')
CHECK_INTERVAL_MIN = 10
STALE_AFTER_S = 3 * CHECK_INTERVAL_MIN * 60


def cert_not_after(url, timeout=None):
    """Dátum konca platnosti certifikátu DC (ts). Rovnaké overenie ako
    prihlásenie: reťaz k CA + hostname; chyba = výnimka ssl/OSError."""
    u = urlsplit(url)
    host, port = u.hostname, u.port or 636
    ctx = ssl.create_default_context(cafile=ldap_auth.LDAP_CA_FILE)
    with socket.create_connection((host, port), timeout=timeout or ldap_auth.LDAP_TIMEOUT) as raw, \
            ctx.wrap_socket(raw, server_hostname=host) as tls:
        return ssl.cert_time_to_seconds(tls.getpeercert()['notAfter'])


def check(now=None):
    """Jedna kontrola: TLS + certifikát každého DC a prihlásenie servisného účtu.

    -> {ok, bind_ok, error, cert_days_left (najmenej zo všetkých DC), servers}.
    """
    now = now or time.time()
    servers, errors = [], []
    for url in ldap_auth.LDAP_URLS:
        entry = {'url': url}
        try:
            na = cert_not_after(url)
            entry.update(cert_not_after=int(na), cert_days_left=int((na - now) // 86400))
        except (OSError, ssl.SSLError, ValueError, KeyError) as e:
            entry['error'] = f'{type(e).__name__}: {e}'[:300]
            errors.append(f"{url}: {entry['error']}")
        servers.append(entry)
    bind_ok, bind_error = False, None
    try:
        conn = ldap_auth._bind(ldap_auth.LDAP_BIND_DN, ldap_auth.LDAP_BIND_PASSWORD)
        if conn is None:
            bind_error = 'servisný účet sa nevie prihlásiť (heslo? zamknutý/vypnutý? expirované heslo?)'
        else:
            conn.unbind()
            bind_ok = True
    except ldap_auth.LdapUnavailable as e:
        bind_error = str(e)[:300]
    if bind_error:
        errors.append(bind_error)
    days = [s['cert_days_left'] for s in servers if 'cert_days_left' in s]
    return {'checked_at': int(now), 'ok': bind_ok and not any('error' in s for s in servers),
            'bind_ok': bind_ok, 'error': '; '.join(errors)[:500] or None,
            'cert_days_left': min(days) if days else None, 'servers': servers}


def run():
    """Job plánovača: check() -> data/ldap_health.json, log a pri zmene stavu
    záznam do auditu. None, keď LDAP nie je zapnuté/nakonfigurované.
    """
    from scheduler_logic import _write_json_atomic  # noqa: PLC0415 -- cyklický import
    if not ldap_auth.ENABLED or ldap_auth.config_errors():
        return None
    was_ok = load().get('ok')
    try:
        result = check()
    except Exception as e:
        log.exception("[LDAP-HEALTH] kontrola zlyhala")
        result = {'checked_at': int(time.time()), 'ok': False, 'error': f'{type(e).__name__}: {e}'[:300]}
    try:
        _write_json_atomic(HEALTH_FILE, result, indent=2)
    except OSError as e:
        log.error("[LDAP-HEALTH] zápis %s zlyhal: %s", HEALTH_FILE, e)
    if result['ok']:
        log.info("[LDAP-HEALTH] OK, certifikát DC platí ešte %s dní", result.get('cert_days_left'))
    else:
        log.warning("[LDAP-HEALTH] PROBLÉM: %s", result.get('error'))
    # do auditu len zmena stavu (kontrola beží každých 10 min)
    if was_ok is not None and bool(was_ok) != bool(result['ok']):
        import audit  # noqa: PLC0415
        audit.system('ldap.health', 'ok' if result['ok'] else 'error',
                     reason=None if result['ok'] else result.get('error'), cert_days_left=result.get('cert_days_left'))
    return result


def load():
    from scheduler_logic import _load_json  # noqa: PLC0415
    return _load_json(HEALTH_FILE, dict)


def status(now=None):
    """Pre /api/health a /api/zabbix. None = LDAP nie je zapnuté."""
    if not ldap_auth.ENABLED:
        return None
    h = load()
    now = now or time.time()
    age = int(now - h['checked_at']) if h.get('checked_at') else None
    return {'enabled': True, 'ok': bool(h.get('ok')) if h else None, 'error': h.get('error'),
            'cert_days_left': h.get('cert_days_left'), 'checked_age_s': age,
            'stale': age is None or age > STALE_AFTER_S}


def register_job():
    """Každých 10 min, prvý beh 30 s po štarte; len pri zapnutom LDAP."""
    from scheduler_logic import scheduler  # noqa: PLC0415
    if not ldap_auth.ENABLED:
        return
    scheduler.add_job(id='_ldap_health', func=run, trigger='interval', minutes=CHECK_INTERVAL_MIN,
                      next_run_time=datetime.now() + timedelta(seconds=30),
                      replace_existing=True, coalesce=True, max_instances=1)
