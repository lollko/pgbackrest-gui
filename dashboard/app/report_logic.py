"""SLA / compliance report: ako spoľahlivo sa stanzy zálohovali za posledných N dní.

Pre každú stanzu:
  * pokrytie dní — % dní s aspoň jednou úspešnou zálohou (deň = lokálny dátum
    servera; dnešok sa nepočíta, ešte nie je celý). Počíta sa od staršieho
    z (začiatok obdobia, najstaršia záloha v repozitári) — staršie zálohy už
    retencia zmazala a nedá sa o nich nič povedať,
  * najdlhšia medzera medzi úspešnými zálohami (aj od poslednej po teraz)
    voči limitu z plánu (2× interval + 30 min, rovnako ako ZASTARANÁ),
  * zlyhané behy (audit) s príčinou ľudskou rečou (failures_logic) a zálohy s chybou (pgbackrest info),
  * verify v období (audit verify.finished) a posledný verify.
Stanza vyhovuje, keď medzera nepresiahla limit a nezlyhal žiadny verify.
"""
import csv
import io
import time
from datetime import datetime, timedelta
from itertools import pairwise

import audit
import failures_logic
import i18n
import maintenance
import timeline_logic
from monitoring_logic import get_pgbr_info, read_conf_stanzas
from scheduler_logic import backup_interval_s, detect_stanza_env, load_schedules, load_verify_history

FIELDS = [('stanza', 'stanza'), ('env', 'prostredie'), ('status', 'výsledok'), ('days_ok_pct', 'pokrytie dní %'),
          ('days_counted', 'počítaných dní'), ('max_gap_h', 'najdlhšia medzera (h)'), ('limit_h', 'limit (h)'),
          ('backups', 'úspešných záloh'), ('failed_runs', 'zlyhaných behov'), ('error_backups', 'záloh s chybou'),
          ('verify_ok', 'verify OK'), ('verify_error', 'verify chyba'), ('last_verify', 'posledný verify'),
          ('maintenance', 'v údržbe'), ('failure_causes', 'príčiny zlyhaní')]


def _verify_counts(since):
    """{stanza: [ok, error]} z auditu (verify.finished) od `since`."""
    out = {}
    entries, _ = audit.query(100000, 0, {'since': since, 'action': 'verify.finished', 'actor': 'system'})
    for e in entries:
        c = out.setdefault(e.get('stanza'), [0, 0])
        c[0 if e.get('result') == 'ok' else 1] += 1
    return out


def _stanza_row(st, ctx):
    """Riadok reportu pre jednu stanzu; ctx = spoločné vstupy z build()."""
    name, now, tl = st.get('name'), ctx['now'], ctx['timeline']
    window_start = now - ctx['days'] * 86400
    cells = tl['stanzas'].get(name) or []
    oldest = tl['oldest'].get(name)
    oldest_day = datetime.fromtimestamp(oldest).date().isoformat() if oldest else None
    counted = ok_days = 0
    for day, c in zip(tl['days'][:-1], cells[:-1], strict=False):       # bez dneška
        if oldest_day is None or day < oldest_day:
            continue
        counted += 1
        ok_days += 1 if (c[0] + c[1] + c[2]) else 0
    all_stops = sorted(s for s in ((b.get('timestamp') or {}).get('stop') for b in st.get('backup', [])
                                   if not b.get('error')) if s)
    stops = [s for s in all_stops if s >= window_start]
    # medzera sa meria aj od poslednej zálohy PRED obdobím — inak by týždeň bez
    # zálohy na začiatku obdobia nebol vidieť
    before = [s for s in all_stops if s < window_start][-1:]
    gaps = [b - a for a, b in pairwise(before + stops)] + ([now - stops[-1]] if stops else [])
    max_gap = max(gaps) if gaps else None
    interval = backup_interval_s(ctx['schedules'], name)
    limit = 2 * interval + 1800 if interval else None
    v_ok, v_err = ctx['verify'].get(name, [0, 0])
    vh = ctx['verify_history'].get(name) or {}
    failed = sum(c[4] for c in cells)
    if not stops:
        status = 'nodata'
    elif (limit and max_gap > limit) or v_err:
        status = 'fail'
    else:
        status = 'ok'
    return {
        'stanza': name, 'env': detect_stanza_env(name), 'status': status,
        'days_ok_pct': round(ok_days / counted * 100, 1) if counted else None, 'days_counted': counted,
        'max_gap_h': round(max_gap / 3600, 1) if max_gap is not None else None,
        'limit_h': round(limit / 3600, 1) if limit else None,
        'backups': len(stops), 'failed_runs': failed, 'error_backups': sum(c[3] for c in cells),
        'verify_ok': v_ok, 'verify_error': v_err,
        'last_verify': datetime.fromtimestamp(vh['timestamp']).strftime('%Y-%m-%d %H:%M') if vh.get('timestamp') else None,
        'last_verify_status': vh.get('status'),
        'maintenance': 1 if name in ctx['maintenance'] else 0,
        # príčina ľudskou rečou (nie „kód 50“) — detail s logom je v stanze
        'failures': (ctx['failures'].get(name) or {}).get('items', []),
        'failure_causes': failures_logic.csv_text(ctx['failures'].get(name)),
    }


def build(days=30, now=None):
    """Report pre všetky stanzy z pgbackrest info + súhrn."""
    now = now or time.time()
    info = get_pgbr_info() or []
    since = datetime.combine((datetime.fromtimestamp(now) - timedelta(days=days - 1)).date(), datetime.min.time())
    ctx = {'now': now, 'days': days, 'timeline': timeline_logic.build(info, days, now),
           'schedules': load_schedules(), 'verify': _verify_counts(since.timestamp()),
           'verify_history': load_verify_history(), 'maintenance': maintenance.active(now),
           'failures': failures_logic.summaries(since.timestamp())}
    known = set(read_conf_stanzas())
    rows = sorted((_stanza_row(st, ctx) for st in info),
                  key=lambda r: ({'fail': 0, 'nodata': 1, 'ok': 2}[r['status']], r['stanza']))
    return {
        'days': days, 'generated_at': int(now), 'from': since.strftime('%Y-%m-%d'),
        'to': datetime.fromtimestamp(now).strftime('%Y-%m-%d'),
        'summary': {
            'stanzas': len(rows),
            'ok': sum(r['status'] == 'ok' for r in rows),
            'fail': sum(r['status'] == 'fail' for r in rows),
            'nodata': sum(r['status'] == 'nodata' for r in rows),
            'failed_runs': sum(r['failed_runs'] for r in rows),
            'verify_error': sum(r['verify_error'] for r in rows),
            'not_in_conf': sorted(r['stanza'] for r in rows if r['stanza'] not in known),
        },
        'rows': rows,
    }


def to_csv(report):
    """Report ako CSV (oddeľovač ';' a BOM — Excel s českým/slovenským nastavením)."""
    out = io.StringIO()
    w = csv.writer(out, delimiter=';')
    w.writerow([i18n.localize(label) for _, label in FIELDS])
    for r in report['rows']:
        w.writerow(['' if r[k] is None else r[k] for k, _ in FIELDS])
    return '﻿' + out.getvalue()
