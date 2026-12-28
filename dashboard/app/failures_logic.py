"""Zlyhané behy: prečo záloha / verify neprebehli, ľudskou rečou.

pgbackrest info zlyhanú zálohu vôbec neobsahuje (do repozitára sa nezapíše),
preto ju história záloh neukázala — v SLA reporte a heatmape bola len ako
číslo. Zdroj je audit (backup.finished / backup.skipped / verify.finished /
verify.skipped s výsledkom error) a k nemu:
  * explain() — príčina a čo s tým, bežnou rečou (nie „kód 50“),
  * výťah z logu stanzy z času behu (ERROR/WARN, začiatok a koniec príkazu)
    pre detail stanzy — presné znenie chyby od pgbackrest.
Používa ho detail stanzy (/api/failures) aj SLA report (summaries()).
"""
import os
import re
import time
from datetime import datetime

import audit
import i18n
from log_logic import LOG_PATH, _parse_log_ts
from scheduler_logic import verify_logpath

# Návratové kódy pgbackrest (error.yaml) -> (príčina, čo s tým). Rozhodujúci
# je riadok ERROR z logu; tu je vysvetlenie pre človeka, ktorý kódy nepozná.
_RC = {
    -1: ('Beh trval príliš dlho a dashboard ho po limite ukončil.',
         'Pozri log stanzy, na čom stál (veľká DB, pomalý disk alebo sieť).'),
    49: ('Backup server sa nevedel spojiť s DB serverom (SSH).',
         'Beží DB server? Funguje SSH ako pgbackrest z backup servera (kľúč, host key, firewall)?'),
    50: ('Stanzu práve zamykal iný beh pgbackrest (iná záloha, verify alebo expire), '
         'preto sa tento beh vôbec nespustil.',
         'Zvyčajne kolízia dvoch plánov v tej istej chvíli — dáta pokryl beh, ktorý bežal. '
         'Ak sa to opakuje, skontroluj časy v Plánovači.'),
    56: ('pgbackrest sa nepripojil k PostgreSQL na DB serveri.',
         'Beží PostgreSQL? Sedí pg1-path, port a práva používateľa v pgbackrest.conf?'),
    59: ('PostgreSQL neposlal WAL do archívu v časovom limite (archive-push).',
         'Na DB serveri skontroluj archive_command a log archive-push.'),
}
_ACTIONS = ('backup.finished', 'backup.skipped', 'verify.finished', 'verify.skipped')
_RE_INTERESTING = re.compile(r'\b(?:ERROR|WARN|FATAL):|command (?:begin|end)')
_RE_ERROR_MSG = re.compile(r'\b(?:ERROR|FATAL): \[\d+\]: (.+)$')
_SCAN_BYTES = 32 * 1024 * 1024
_MAX_LINES = 30


def explain(e, log=()):
    """{'cause', 'hint'} pre záznam auditu (a voliteľne výťah z logu)."""
    action, rc = e.get('action', ''), e.get('rc')
    if action.endswith('.skipped'):
        what = 'Verify' if action.startswith('verify.') else 'Záloha'
        return {'cause': f"{what} sa nespustila: {e.get('reason') or 'dôvod nie je zaznamenaný'}.",
                'hint': 'Plánovač to niekoľkokrát skúšal a vzdal — pozri, čo stanzu v tom čase blokovalo.'}
    if rc in _RC:
        cause, hint = _RC[rc]
        return {'cause': cause, 'hint': hint}
    msg = next((m.group(1) for m in map(_RE_ERROR_MSG.search, log) if m), None)
    if action.startswith('verify.'):
        cause = 'Verify našiel problém v zálohách alebo vo WAL archíve.'
        hint = 'Pozri verify log stanzy (Logy → verify) — ktoré súbory sú poškodené alebo chýbajú.'
    else:
        cause = f'pgbackrest skončil chybou (kód {rc}).' if rc is not None else 'Beh skončil chybou.'
        hint = 'Presné znenie je v riadku ERROR z logu stanzy.'
    if msg:
        cause += f' pgbackrest hlási: {msg}'
    return {'cause': cause, 'hint': hint}


def log_excerpt(path, started, finished, max_bytes=_SCAN_BYTES):
    """ERROR/WARN a begin/end riadky logu z intervalu behu (lokálny čas logu).

    Číta len posledných max_bytes súboru — starší beh môže byť už mimo (vtedy
    prázdny zoznam, nie chyba)."""
    lo = datetime.fromtimestamp(started - 5)
    hi = datetime.fromtimestamp(finished + 90)       # koniec príkazu + expire
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            f.seek(max(0, size - max_bytes))
            raw = f.read()
    except OSError:
        return []
    out = []
    for line in raw.decode('utf-8', 'replace').splitlines():
        ts = _parse_log_ts(line)
        if ts is None or ts < lo:
            continue
        if ts > hi:
            break
        if _RE_INTERESTING.search(line):
            out.append(line.strip()[:500])
            if len(out) >= _MAX_LINES:
                break
    return out


def _failed_entries(since, stanza=None):
    """Zlyhané/vzdané behy z auditu od since (najnovšie prvé)."""
    flt = {'since': since, 'result': 'error', 'actor': 'system'}
    if stanza:
        flt['q'] = stanza
    entries, _ = audit.query(100000, 0, flt)
    return [e for e in entries if e.get('action') in _ACTIONS and (stanza is None or e.get('stanza') == stanza)]


def _what(e):
    """Krátky názov behu: 'DIFF', 'VERIFY'."""
    return 'VERIFY' if e['action'].startswith('verify.') else (e.get('type') or 'záloha').upper()


def get(stanza, days=30, now=None):
    """Zlyhané behy stanzy za posledných days dní (detail stanzy), najnovšie prvé."""
    now = now or time.time()
    out = []
    for e in _failed_entries(now - days * 86400, stanza)[:200]:
        started = e.get('started') or e['ts']
        run = {k: e.get(k) for k in ('ts', 'action', 'type', 'trigger', 'rc', 'duration_s', 'reason', 'by')}
        run['started'], run['what'], run['log'] = started, _what(e), []
        if e['action'].endswith('.finished'):
            path = (verify_logpath(stanza) if e['action'].startswith('verify.')
                    else os.path.join(LOG_PATH, f'{stanza}-backup.log'))
            run['log'] = log_excerpt(path, started, started + (e.get('duration_s') or 0))
        run.update(explain(e, run['log']))
        out.append(run)
    return out


def summaries(since, limit=5, prefix='backup.'):
    """{stanza: {'count', 'items': [{started, what, cause, hint}]}} pre SLA report —
    jedno čítanie auditu, bez logov (tie sú v detaile stanzy). Len zálohy
    (prefix) — zodpovedá stĺpcu „zlyhané behy“; verify má vlastný stĺpec."""
    out = {}
    for e in _failed_entries(since):
        if not e['action'].startswith(prefix):
            continue
        s = out.setdefault(e.get('stanza'), {'count': 0, 'items': []})
        s['count'] += 1
        if len(s['items']) < limit:
            s['items'].append({'started': e.get('started') or e['ts'], 'what': _what(e), **explain(e)})
    return out


def csv_text(summary):
    """Príčiny do jedného stĺpca CSV: '2026-10-02 05:45 DIFF: …; …'."""
    return '; '.join(f"{datetime.fromtimestamp(i['started']).strftime('%Y-%m-%d %H:%M')} {i18n.localize(i['what'])}: {i18n.localize(i['cause'])}"
                     for i in (summary or {}).get('items', []))
