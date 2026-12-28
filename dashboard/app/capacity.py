"""Kapacita repozitára v čase — história zaplnenia a odhad, kedy dôjde miesto.

Plánovač raz za hodinu zapíše vzorku do data/capacity.jsonl:
    {"ts", "total", "used", "free"} + raz denne "stanzas": {meno: bajty}
(veľkosť stanzy = súčet repository.delta jej záloh — WAL archív nie je
zahrnutý, pgbackrest info ho nemeria). Vzorky staršie ako CAPACITY_KEEP_DAYS
sa raz denne odstránia.

Odhad: lineárna regresia obsadeného miesta za posledných FORECAST_DAYS dní
(retencia robí pílu — full sa zmaže, keď pribudne nová — preto trend za
dva týždne, nie posledný deň). Kým história nemá aspoň deň, použije sa
pôvodný odhad z delta záloh za 7 dní.
"""
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta

import scheduler_ipc as ipc
from storage_logic import disk_bytes

log = logging.getLogger('app')

CAPACITY_FILE = os.path.join(ipc.DATA_DIR, 'capacity.jsonl')
CAPACITY_KEEP_DAYS = int(os.environ.get('CAPACITY_KEEP_DAYS', '400'))
FORECAST_DAYS = 14
MIN_SPAN_S = 24 * 3600          # trend až z aspoň dňa histórie
MAX_POINTS = 400                # do grafu (90 dní po hodine = 2160 vzoriek)
_lock = threading.Lock()


def stanza_sizes(info):
    """{stanza: bajty záloh v repozitári} z pgbackrest info."""
    out = {}
    for st in info or []:
        total = 0
        for b in st.get('backup', []):
            total += ((b.get('info') or {}).get('repository') or {}).get('delta') or 0
        out[st.get('name')] = total
    return out


def sample(now=None):
    """Zapíše jednu vzorku (volá plánovač každú hodinu)."""
    from monitoring_logic import get_pgbr_info  # noqa: PLC0415
    now = int(now or time.time())
    try:
        total, used, free = disk_bytes()
    except OSError as e:
        log.warning("[CAPACITY] disk repozitára nedostupný: %s", e)
        return None
    entry = {'ts': now, 'total': total, 'used': used, 'free': free}
    # veľkosti stanz stačia raz denne (pri 100 stanzách by hodinové vzorky
    # mali za rok desiatky MB)
    if not any('stanzas' in s and now - s['ts'] < 23 * 3600 for s in load(2, now)):
        info = get_pgbr_info()
        if info:
            entry['stanzas'] = stanza_sizes(info)
    try:
        with _lock:
            with open(CAPACITY_FILE, 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry) + '\n')
            _trim(now)
    except OSError as e:
        log.error("[CAPACITY] zápis %s zlyhal: %s", CAPACITY_FILE, e)
    return entry


def _trim(now):
    """Zahodí vzorky staršie ako CAPACITY_KEEP_DAYS (len keď nejaká je)."""
    cutoff = now - CAPACITY_KEEP_DAYS * 86400
    try:
        with open(CAPACITY_FILE, encoding='utf-8') as f:
            first = f.readline()
        if not first or json.loads(first).get('ts', now) >= cutoff:
            return
    except (OSError, ValueError):
        return
    keep = [s for s in load(now=now) if s['ts'] >= cutoff]
    tmp = CAPACITY_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.writelines(json.dumps(s) + '\n' for s in keep)
    os.replace(tmp, CAPACITY_FILE)


def load(days=None, now=None):
    """Vzorky (najstaršie prvé), voliteľne len za posledných `days` dní."""
    since = (now or time.time()) - days * 86400 if days else 0
    out = []
    try:
        with open(CAPACITY_FILE, encoding='utf-8') as f:
            for line in f:
                try:
                    s = json.loads(line)
                except ValueError:
                    continue
                if isinstance(s, dict) and s.get('ts', 0) >= since and s.get('used') is not None:
                    out.append(s)
    except OSError:
        pass
    return out


def trend(samples, now=None):
    """Lineárny trend obsadeného miesta -> bajty/deň (None = málo dát)."""
    now = now or time.time()
    pts = [(s['ts'], s['used']) for s in samples if s['ts'] >= now - FORECAST_DAYS * 86400]
    if len(pts) < 6 or pts[-1][0] - pts[0][0] < MIN_SPAN_S:
        return None
    n = len(pts)
    mx = sum(t for t, _ in pts) / n
    my = sum(u for _, u in pts) / n
    var = sum((t - mx) ** 2 for t, _ in pts)
    if not var:
        return None
    slope = sum((t - mx) * (u - my) for t, u in pts) / var      # bajty / s
    return slope * 86400


def forecast(samples, free, info=None, now=None):
    """{method, per_day, days_left, full_date}. days_left None = miesto
    neubúda (alebo nevieme)."""
    now = now or time.time()
    per_day = trend(samples, now)
    method = 'trend'
    if per_day is None:
        from monitoring_logic import get_disk_prediction  # noqa: PLC0415
        method = 'delta_7d'
        days = get_disk_prediction({'free': free / 1024 ** 3}, info) if info else None
        per_day = free / days if days else None
    if not per_day or per_day <= 0:
        return {'method': method, 'per_day': per_day, 'days_left': None, 'full_date': None}
    days_left = free / per_day
    full = datetime.fromtimestamp(now) + timedelta(days=min(days_left, 36500))
    return {'method': method, 'per_day': int(per_day), 'days_left': round(days_left, 1),
            'full_date': full.strftime('%Y-%m-%d')}


def _downsample(samples, n=MAX_POINTS):
    """Najviac n vzoriek pre graf (rovnomerne vybrané, posledná vždy ostane)."""
    if len(samples) <= n:
        return samples
    step = len(samples) / n
    picked = [samples[int(i * step)] for i in range(n)]
    if picked[-1] is not samples[-1]:
        picked[-1] = samples[-1]
    return picked


def growth(samples, days=7, now=None):
    """{stanza: prírastok za `days` dní} z najstaršej vzorky v okne."""
    now = now or time.time()
    daily = [s for s in samples if s.get('stanzas')]
    if len(daily) < 2:
        return {}
    last = daily[-1]['stanzas']
    base = next((s for s in daily if s['ts'] >= now - days * 86400), daily[0])
    if base is daily[-1]:
        base = daily[-2]
    prev = base['stanzas']
    return {k: v - prev[k] for k, v in last.items() if k in prev}


def report(days=30, now=None):
    """Pre /api/capacity: aktuálny disk, história na graf, odhad, stanzy."""
    from monitoring_logic import get_pgbr_info  # noqa: PLC0415
    now = now or time.time()
    try:
        total, used, free = disk_bytes()
    except OSError as e:
        return {'error': str(e)}
    info = get_pgbr_info()
    all_samples = load(max(days, FORECAST_DAYS), now)
    window = [s for s in all_samples if s['ts'] >= now - days * 86400]
    daily = [s for s in all_samples if s.get('stanzas')]
    sizes = stanza_sizes(info) if info else (daily[-1]['stanzas'] if daily else {})
    grow = growth(all_samples, 7, now)
    total_stanzas = sum(sizes.values()) or 1
    return {
        'disk': {'total': total, 'used': used, 'free': free, 'percent': round(used / total * 100, 1) if total else None},
        'samples': [[s['ts'], s['used'], s['total']] for s in _downsample(window)],
        'history_days': round((now - all_samples[0]['ts']) / 86400, 1) if all_samples else 0,
        'forecast': forecast(all_samples, free, info, now),
        'stanzas': sorted(({'name': k, 'size': v, 'share': round(v / total_stanzas * 100, 1),
                            'growth_7d': grow.get(k)} for k, v in sizes.items()),
                          key=lambda x: -x['size']),
    }


def days_left(now=None):
    """Dni do zaplnenia (Zabbix, /api/storage). None = neubúda / nevieme."""
    from monitoring_logic import get_pgbr_info  # noqa: PLC0415
    try:
        _, _, free = disk_bytes()
    except OSError:
        return None
    return forecast(load(FORECAST_DAYS, now), free, get_pgbr_info(), now)['days_left']


def _sample_if_old():
    """Po štarte plánovača vzorka hneď, ak posledná je staršia ako hodina."""
    last = load(1)
    if not last or time.time() - last[-1]['ts'] > 3600:
        sample()


def register_job():
    """Hodinová vzorka (xx:07) + jednorazová 1 min po štarte."""
    from scheduler_logic import scheduler  # noqa: PLC0415
    scheduler.add_job(id='_capacity', func=sample, trigger='cron', minute=7,
                      misfire_grace_time=1800, coalesce=True, replace_existing=True)
    scheduler.add_job(id='_capacity_start', func=_sample_if_old, trigger='date',
                      run_date=datetime.now() + timedelta(minutes=1), replace_existing=True)
