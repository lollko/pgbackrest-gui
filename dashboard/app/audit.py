"""Audit log — kto, kedy, odkiaľ a čo urobil.

Záznamy (JSON riadok) idú do dvoch miest:
  * AUDIT_FILE (default data/audit.jsonl vedľa schedules.json) s rotáciou
    podľa veľkosti — číta ho stránka /audit,
  * logger 'audit' -> journal ("AUDIT {...}") — kópia mimo appky, dá sa
    posielať na centrálny syslog a appka ju nevie spätne prepísať.

Meniace požiadavky (POST/PUT/PATCH/DELETE na /api/*) zaznamenáva
automaticky hook v app.py — nový endpoint sa tak nezabudne. Handler môže
pridať podrobnosti cez note(); prihlásenia/odhlásenia zapisuje auth.py
priamo cez record().

Systémové akcie (výsledok plánovanej zálohy/verify, štart/reštart plánovača,
záloha data/, zmena stavu AD) zapisuje plánovač cez system() — user
'system', auth 'system'. Plánovač beží v inom procese ako web, preto zápis
a rotáciu chráni aj flock (nielen threading.Lock).
"""
import json
import logging
import os
import sys
import threading
import time

from flask import g, has_request_context, request, session

import scheduler_ipc as ipc
from extensions import client_ip

log = logging.getLogger('audit')
if not log.handlers:
    # vlastný handler na stderr (-> journal); root logger je WARNING a INFO by zahodil
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter('%(message)s'))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False

AUDIT_FILE = os.environ.get('AUDIT_FILE') or os.path.join(
    os.path.dirname(os.environ.get('SCHEDULE_FILE', '/opt/pgbrdashboard/data/schedules.json')), 'audit.jsonl')
AUDIT_MAX_BYTES = int(os.environ.get('AUDIT_MAX_BYTES', str(10 * 1024 * 1024)))
AUDIT_KEEP = int(os.environ.get('AUDIT_KEEP', '10'))       # rotované súbory (.1 … .N)

_lock = threading.Lock()

# endpoint -> názov akcie v audite. Neznámy meniaci endpoint sa zapíše pod
# svojím menom, len toto je čitateľnejšie. None = nezapisovať (nič nemení).
ACTIONS = {
    'api.start_backup': 'backup.start',
    'api.run_verify': 'verify.start',
    'api.run_check': 'check.run',
    'api.export_csv': 'export.csv',
    'api.cron_preview': None,
    'schedules.manage_schedules': 'schedule.add',
    'schedules.delete_schedule': 'schedule.delete',
    'schedules.auto_schedule_stanza': 'schedule.auto',
    'schedules.cleanup_orphan_schedules': 'schedule.orphans_cleanup',
    'schedules.start_maintenance': 'maintenance.start',
    'schedules.stop_maintenance': 'maintenance.stop',
    'api.report_csv': 'export.report',
}
# GET, ktoré sa tiež zapisujú (export dát)
AUDITED_GETS = {'api.export_csv', 'api.report_csv'}
_SECRET_KEYS = {'password', 'token', 'secret', 'pass'}
_DETAIL_KEYS = ('stanza', 'type', 'cron', 'label', 'id', 'job_id', 'days', 'hours', 'note')


def _client():
    """(IP spojenia, X-Forwarded-For, IP klienta) aktuálnej požiadavky.

    HAProxy pred appkou: skutočný klient je v X-Forwarded-For. Hlavičku vie
    podvrhnúť ktokoľvek, kto ide priamo na :8080 — preto sa ukladá surová aj
    `client` z extensions.client_ip (verí len TRUSTED_PROXIES)."""
    ip = request.remote_addr or ''
    xff = (request.headers.get('X-Forwarded-For') or '')[:200]
    return ip, xff, client_ip()


def _clip(v, n=300):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + '…'


def note(**details):
    """Podrobnosti k práve vykonávanej akcii (zapíše ich hook po odpovedi)."""
    if has_request_context():
        g.setdefault('audit_details', {}).update(details)


def record(action, result='ok', user=None, auth=None, to_file=True, **details):
    """Zapíše jeden záznam auditu do súboru aj do journalu.

    user/auth zadané volajúcim (prihlásenie, systém) majú prednosť pred
    session; details sú ďalšie polia záznamu (prázdne hodnoty sa vynechajú).
    to_file=False: len journal (šum bez prihlásenia — pozri after_request).
    """
    # údaje zo session len keď volajúci nezadal používateľa (napr. neúspešné
    # prihlásenie z prehliadača s cudzou session nesmie dostať jej sid/príznak)
    from_session = user is None and auth is None and has_request_context()
    entry = {'ts': round(time.time(), 3), 'action': action, 'result': result,
             'user': user if user is not None else ((session.get('user') or '') if has_request_context() else 'system'),
             'auth': auth if auth is not None else (session.get('auth', '') if has_request_context() else '')}
    if from_session and session.get('sid'):
        entry['sid'] = session['sid']
    if from_session and session.get('auth') == 'local' and 'break_glass' in session:
        # vždy explicitne true/false — záznam bez kľúča (stará
        # session) sa nedá zaradiť a UI mu štítok nedá
        entry['break_glass'] = bool(session['break_glass'])
    if has_request_context():
        entry['ip'], xff, client = _client()
        if xff:
            entry['xff'] = xff
        if client:
            entry['client'] = client
    entry.update({k: v for k, v in details.items() if v is not None and v not in ('', [], {})})
    line = json.dumps(entry, ensure_ascii=False, default=str)
    log.info("AUDIT %s", line)
    if not to_file:
        return
    try:
        with _lock, ipc.locked(AUDIT_FILE):
            _rotate_if_needed()
            with open(AUDIT_FILE, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
    except OSError as e:
        # audit nesmie zhodiť akciu — záznam ostal aspoň v journale
        log.error("AUDIT zápis do %s zlyhal: %s", AUDIT_FILE, e)


def system(action, result='ok', **details):
    """Záznam akcie, ktorú urobil systém (plánovač), nie používateľ."""
    record(action, result, user='system', auth='system', **details)


def _rotate_if_needed():
    """audit.jsonl nad AUDIT_MAX_BYTES -> .1, .1 -> .2 … (najviac AUDIT_KEEP súborov)."""
    try:
        if os.path.getsize(AUDIT_FILE) < AUDIT_MAX_BYTES:
            return
    except OSError:
        return
    for i in range(AUDIT_KEEP - 1, 0, -1):
        src = f'{AUDIT_FILE}.{i}'
        if os.path.exists(src):
            os.replace(src, f'{AUDIT_FILE}.{i + 1}')
    os.replace(AUDIT_FILE, f'{AUDIT_FILE}.1')


def request_details():
    """Bezpečné podrobnosti z požiadavky (bez hesiel/tokenov)."""
    out = {}
    body = request.get_json(silent=True) if request.is_json else None
    sources = [request.view_args or {}, request.args]
    if isinstance(body, dict):
        sources.append(body)
    for src in sources:
        for k in _DETAIL_KEYS:
            if k in src and not any(s in k.lower() for s in _SECRET_KEYS):
                out[k] = _clip(src[k], 120)
    return out


def after_request(response):
    """Hook (app.after_request): meniace /api/* požiadavky + auditované GET."""
    ep = request.endpoint or ''
    mutating = request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and request.path.startswith('/api/')
    if not (mutating or ep in AUDITED_GETS):
        return response
    action = ACTIONS.get(ep, ep or request.path[:100])
    if action is None:
        return response
    code = response.status_code
    # Neexistujúca cesta (bez endpointu — rate limit ju nevidí) a odmietnutia
    # bez prihlásenia (401, 403 CSRF, 429) idú len do journalu: inak by útočník
    # bez účtu zaplavil audit.jsonl a rotácia by vytlačila celú históriu.
    to_file = bool(ep) and (bool(session.get('user')) or code not in (401, 403, 429))
    result = ('ok' if code < 400 else 'denied' if code in (401, 403) else
              'rate_limited' if code == 429 else 'rejected' if code in (400, 404, 409) else 'error')
    details = request_details()
    details.update(getattr(g, 'audit_details', {}))
    if code >= 400 and response.is_json:
        body = response.get_json(silent=True) or {}
        msg = body.get('error') or body.get('output') if isinstance(body, dict) else None
        if msg:
            details['message'] = _clip(msg, 200)
    record(action, result, status=code, to_file=to_file, **details)
    return response


def _files_newest_first():
    files = [AUDIT_FILE] + [f'{AUDIT_FILE}.{i}' for i in range(1, AUDIT_KEEP + 1)]
    return [f for f in files if os.path.exists(f)]


def _lines_reversed(path):
    """Riadky súboru od konca (súbor má najviac AUDIT_MAX_BYTES)."""
    with open(path, encoding='utf-8', errors='replace') as f:
        lines = f.readlines()
    return reversed(lines)


def query(limit=100, offset=0, filters=None):
    """Najnovšie záznamy prvé. filters: q, action (prefix), user, result, since (ts),
    actor ('user' = ľudia, 'system' = plánovač). -> (zoznam, has_more)."""
    f = filters or {}
    q, action, user, result, actor = (str(f.get(k) or '').lower()
                                      for k in ('q', 'action', 'user', 'result', 'actor'))
    since = f.get('since')
    out, skipped = [], 0
    for path in _files_newest_first():
        try:
            lines = _lines_reversed(path)
        except OSError:
            continue
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if since and e.get('ts', 0) < since:
                return out, False                 # starší už nebudú
            if actor and (e.get('auth') == 'system') != (actor == 'system'):
                continue
            if action and not str(e.get('action', '')).lower().startswith(action):
                continue
            if user and user not in str(e.get('user', '')).lower():
                continue
            if result and str(e.get('result', '')).lower() != result:
                continue
            if q and q not in line.lower():
                continue
            if skipped < offset:
                skipped += 1
                continue
            if len(out) >= limit:
                return out, True
            out.append(e)
    return out, False
