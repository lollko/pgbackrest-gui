"""Časová os záloh (heatmapa v prehľade): pre každú stanzu a deň počty záloh.

Bunka dňa = [full, diff, incr, zálohy s chybou, zlyhané behy]:
  * full/diff/incr a „s chybou“ (príznak error) z pgbackrest info — podľa
    začiatku zálohy v lokálnom čase servera,
  * zlyhané behy z auditu (backup.finished / backup.skipped s výsledkom
    error) — pgbackrest info zlyhanú zálohu vôbec neobsahuje.
Výsledok je v cache TIMELINE_CACHE_S (audit sa číta celý za dané obdobie).
"""
import time
from datetime import datetime, timedelta

import audit
from monitoring_logic import get_pgbr_info

TIMELINE_CACHE_S = 120
_cache = {'key': None, 'ts': 0, 'data': None}
_COLUMN = {'full': 0, 'diff': 1, 'incr': 2}


def build(info, days, now):
    """{days: [YYYY-MM-DD…], stanzas: {meno: [bunka…]}, oldest: {meno: ts}}."""
    today = datetime.fromtimestamp(now).date()
    dates = [today - timedelta(days=days - 1 - i) for i in range(days)]
    index = {d.isoformat(): i for i, d in enumerate(dates)}
    first = datetime.combine(dates[0], datetime.min.time()).timestamp()
    out, oldest = {}, {}
    for st in info:
        name = st.get('name')
        cells = out.setdefault(name, [[0, 0, 0, 0, 0] for _ in dates])
        starts = [(b.get('timestamp') or {}).get('start') for b in st.get('backup', [])]
        oldest[name] = min((s for s in starts if s), default=None)
        for b in st.get('backup', []):
            ts = (b.get('timestamp') or {}).get('start')
            i = index.get(datetime.fromtimestamp(ts).date().isoformat()) if ts else None
            if i is None:
                continue
            if b.get('type') in _COLUMN:
                cells[i][_COLUMN[b['type']]] += 1
            if b.get('error'):
                cells[i][3] += 1
    failed, _ = audit.query(100000, 0, {'since': first, 'action': 'backup.', 'actor': 'system', 'result': 'error'})
    for e in failed:
        i = index.get(datetime.fromtimestamp(e.get('started') or e['ts']).date().isoformat())
        if i is not None and e.get('stanza') in out:
            out[e['stanza']][i][4] += 1
    return {'days': [d.isoformat() for d in dates], 'stanzas': out, 'oldest': oldest}


def get(days, now=None):
    """build() nad aktuálnym pgbackrest info, s cache."""
    now = now or time.time()
    if _cache['key'] == days and now - _cache['ts'] < TIMELINE_CACHE_S:
        return _cache['data']
    data = build(get_pgbr_info() or [], days, now)
    _cache.update(key=days, ts=now, data=data)
    return data
