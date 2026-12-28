"""Periodický `pgbackrest check` pre každú stanzu (version health).

Overí spojenie backup server <-> DB server a zhodu verzií pgbackrest na oboch
stranách (po apt upgrade len na jednej strane remote spadne na protokole).
Výsledok ide do data/version_health.json a do /api/zabbix (version_ok,
version_error_kind, version_error, version_checked_age_s) — kľúče, ktoré
číta Zabbix template „pgBackRest Dashboard“.
"""
import logging
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from monitoring_logic import read_conf_stanzas
from scheduler_logic import SCHEDULE_FILE, _load_json, _write_json_atomic, scheduler

log = logging.getLogger('app')

VERSION_HEALTH_FILE = os.environ.get(
    'VERSION_HEALTH_FILE', os.path.join(os.path.dirname(SCHEDULE_FILE), 'version_health.json'))
CHECK_INTERVAL_MIN = 5
CHECK_TIMEOUT_S = 30
# Súbežne bežiace checky — každý otvára SSH na DB server. Pri 7 stanzách
# ~4 s, pri 100 stanzách ~2 min (namiesto ~8 min sekvenčne).
CHECK_WORKERS = int(os.environ.get('PBR_CHECK_WORKERS', '4'))

_lock = threading.Lock()
_running = threading.Lock()

_KIND_PATTERNS = (
    ('version_mismatch', re.compile(
        r"ProtocolError|greeting key 'version'|expected value .{0,40} for greeting|protocol version", re.I)),
    ('connection', re.compile(
        r"unable to connect|Connection (refused|timed out|reset|closed)|Host key verification failed|"
        r"Permission denied|No route to host|Could not resolve|remote-\d+ process on .* terminated unexpectedly|"
        r"\bssh\b", re.I)),
)


def classify_error(output):
    """Druh chyby z výstupu pgbackrest check: version_mismatch / connection / timeout / other."""
    for kind, rx in _KIND_PATTERNS:
        if rx.search(output or ''):
            return kind
    return 'other'


def _error_line(output):
    """Prvý ERROR riadok (bez časovej pečiatky), inak koniec výstupu."""
    for line in (output or '').splitlines():
        if 'ERROR:' in line:
            return line.split('ERROR:', 1)[1].strip()[:500]
    return (output or '').strip()[-500:] or None


def check_stanza(stanza):
    """`pgbackrest check` jednej stanzy (timeout 30 s) -> {ok, error, error_kind, checked_at}."""
    now = int(time.time())
    try:
        res = subprocess.run(['pgbackrest', f'--stanza={stanza}', 'check'],
                             capture_output=True, text=True, timeout=CHECK_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': f'pgbackrest check trval viac ako {CHECK_TIMEOUT_S}s',
                'error_kind': 'timeout', 'checked_at': now}
    except OSError as e:
        return {'ok': False, 'error': str(e), 'error_kind': 'other', 'checked_at': now}
    if res.returncode == 0:
        return {'ok': True, 'error': None, 'error_kind': None, 'checked_at': now}
    out = (res.stdout or '') + (res.stderr or '')
    return {'ok': False, 'error': _error_line(out), 'error_kind': classify_error(out), 'checked_at': now}


def load_version_health():
    return _load_json(VERSION_HEALTH_FILE, dict)


def run_version_health_checks():
    """Check pre všetky stanzy z pgbackrest.conf; sirotky zo súboru vyhodí."""
    if not _running.acquire(blocking=False):
        log.warning("[VERSION-CHECK] predošlý beh ešte nedobehol, preskakujem")
        return
    try:
        stanzas = sorted(read_conf_stanzas())
        with ThreadPoolExecutor(max_workers=max(1, CHECK_WORKERS)) as ex:
            results = dict(zip(stanzas, ex.map(check_stanza, stanzas), strict=True))
        with _lock:
            _write_json_atomic(VERSION_HEALTH_FILE, results, indent=2)
        bad = {s: r['error_kind'] for s, r in results.items() if not r['ok']}
        if bad:
            log.warning("[VERSION-CHECK] %d/%d zlyhalo: %s", len(bad), len(results), bad)
        else:
            log.info("[VERSION-CHECK] %d stanz OK", len(results))
    except Exception:  # job nesmie zhodiť scheduler thread
        log.exception("[VERSION-CHECK] beh zlyhal")
    finally:
        _running.release()


def zabbix_fields(entry, now=None):
    """Kľúče pre /api/zabbix (tvar, ktorý číta existujúci Zabbix template)."""
    now = now or int(time.time())
    if not entry:
        return {'version_ok': None, 'version_error': None, 'version_error_kind': None,
                'version_checked_age_s': None}
    return {
        'version_ok': 1 if entry.get('ok') else 0,
        'version_error': entry.get('error'),
        'version_error_kind': entry.get('error_kind'),
        'version_checked_age_s': now - entry['checked_at'] if entry.get('checked_at') else None,
    }


def register_job():
    """Interval job + prvý beh 1 min po štarte (nie hneď — štart a health
    check pri deployi nemajú čakať na SSH ku všetkým DB)."""
    scheduler.add_job(id='_version_health_checks', func=run_version_health_checks, trigger='interval',
                      minutes=CHECK_INTERVAL_MIN, next_run_time=datetime.now() + timedelta(minutes=1),
                      replace_existing=True, coalesce=True, max_instances=1)
