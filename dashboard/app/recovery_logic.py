"""Okno obnovy (PITR) stanzy — kam v čase sa dá databáza obnoviť.

Obnova na ľubovoľný okamih (point-in-time) potrebuje zálohu a SÚVISLÝ rad WAL
segmentov od tej zálohy až po cieľový čas. pgbackrest info dá len najmenší
a najväčší archivovaný segment — chýbajúci segment medzi nimi (zlyhaný
archive-push, ručne zmazaný súbor) nevidno. Preto sa tu prechádzajú súbory
v repozitári:

    <repo>/archive/<stanza>/<archive-id>/<prvých 16 znakov>/<segment>-<sha1>[.ext]

Názov segmentu = timeline (8 hex) + log (8 hex) + číslo segmentu v logu
(8 hex). Pri default veľkosti WAL 16 MB má log 256 segmentov (00–FF); pri inej
veľkosti menej — počet sa odvodí z najvyššieho videného čísla segmentu.
Čas segmentu = mtime súboru (kedy ho archive-push zapísal), čítajú sa len
okrajové súbory úsekov.

K tomu odhad doby obnovy na teraz (RTO, estimate_rto): kopírovanie dát
poslednej zálohy rýchlosťou, akou bežali full zálohy, + prehranie WAL od
konca poslednej zálohy (PBR_RTO_WAL_MBPS, default 40 MB/s). Je to odhad
pre plánovanie, nie meranie — skutočnú dobu ukáže až skúšobná obnova.

Výsledok je informatívny (repozitár repo1 na tomto serveri); samotný restore
dashboard nerobí.
"""
import math
import os
import re
import threading
import time
from datetime import datetime
from statistics import median

from monitoring_logic import REPO_PATH, get_pgbr_info

CACHE_S = 600                       # prechod adresárov pri veľkom archíve trvá
RTO_WAL_BPS = float(os.environ.get('PBR_RTO_WAL_MBPS', '40')) * 1024 * 1024
_LOG_BYTES = 1 << 32                # jeden „log“ WAL = 4 GiB adresného priestoru
_cache = {}                         # stanza -> (ts, výsledok)
_lock = threading.Lock()
_SEG = re.compile(r'^([0-9A-F]{8})([0-9A-F]{8})([0-9A-F]{8})-')


def _segments(arch_dir):
    """{(timeline, index): (podadresár, meno súboru)} všetkých WAL segmentov."""
    out = {}
    try:
        subdirs = [e.name for e in os.scandir(arch_dir) if e.is_dir() and len(e.name) == 16]
    except OSError:
        return out
    for sub in subdirs:
        try:
            names = [e.name for e in os.scandir(os.path.join(arch_dir, sub))]
        except OSError:
            continue
        for n in names:
            m = _SEG.match(n)
            if m:
                tli, log, seg = (int(g, 16) for g in m.groups())
                out[(tli, log, seg)] = (sub, n)
    return out


def _per_log(keys):
    """Segmentov v jednom logu: najbližšia mocnina 2 nad najvyšším číslom segmentu."""
    top = max((k[2] for k in keys), default=255)
    n = 1
    while n <= top:
        n *= 2
    return max(n, 1)


def _mtime(arch_dir, entry):
    try:
        return int(os.path.getmtime(os.path.join(arch_dir, *entry)))
    except OSError:
        return None


def _name(key):
    return f'{key[0]:08X}{key[1]:08X}{key[2]:08X}'


def build(stanza_raw, repo_path=None, now=None):
    """Okno obnovy z pgbackrest info stanzy + súborov archívu.

    -> {available, archive_id, runs: [{from, to, from_ts, to_ts, count, timeline}],
        gaps: [{after, before, missing, from_ts, to_ts}], pitr_from_ts, pitr_to_ts,
        last_wal_ts, backups: [{label, type, stop, pitr}], segments, reason}"""
    repo_path = repo_path or REPO_PATH
    now = now or time.time()
    name = stanza_raw.get('name')
    archives = [a for a in stanza_raw.get('archive') or [] if a.get('id')]
    if not archives:
        return {'available': False, 'reason': 'pgbackrest info neuvádza WAL archív'}
    arch = archives[-1]                         # aktuálna DB (po upgrade PG pribudne nové id)
    arch_dir = os.path.join(repo_path, 'archive', name, arch['id'])
    segs = _segments(arch_dir)
    if not segs:
        return {'available': False, 'archive_id': arch['id'],
                'reason': f'v {arch_dir} nie sú WAL segmenty (iný repozitár / repo2?)'}
    per_log = _per_log(segs)
    # súvislé úseky: v rámci timeline idú indexy log*per_log+seg po jednom;
    # zmena timeline (promote) nie je diera, len nový úsek
    keys = sorted(segs, key=lambda k: (k[0], k[1] * per_log + k[2]))
    runs, gaps = [], []
    start = prev = keys[0]
    for k in [*keys[1:], None]:
        if k is not None and k[0] == prev[0] and k[1] * per_log + k[2] == prev[1] * per_log + prev[2] + 1:
            prev = k
            continue
        runs.append((start, prev))
        if k is not None and k[0] == prev[0]:
            gaps.append((prev, k, (k[1] * per_log + k[2]) - (prev[1] * per_log + prev[2]) - 1))
        if k is not None:
            start = prev = k

    def seg_index(s):
        m = _SEG.match((s or '') + '-')
        if not m:
            return None
        tli, log, seg = (int(g, 16) for g in m.groups())
        return tli, log * per_log + seg

    last_run = runs[-1]
    last_from, last_to = seg_index(_name(last_run[0])), seg_index(_name(last_run[1]))
    backups = []
    for b in sorted(stanza_raw.get('backup', []), key=lambda x: (x.get('timestamp') or {}).get('stop') or 0):
        if b.get('error'):
            continue
        a_start = seg_index((b.get('archive') or {}).get('start'))
        # PITR od tejto zálohy po koniec archívu: jej prvý WAL je v poslednom súvislom úseku
        pitr = bool(a_start and last_from and a_start[0] == last_from[0] and last_from[1] <= a_start[1] <= last_to[1])
        backups.append({'label': b.get('label'), 'type': b.get('type'),
                        'stop': (b.get('timestamp') or {}).get('stop'), 'pitr': pitr})
    rto = estimate_rto(stanza_raw.get('backup', []), keys, per_log, seg_index)
    first_pitr = next((b for b in backups if b['pitr']), None)
    last_wal_ts = _mtime(arch_dir, segs[last_run[1]])
    return {
        'available': True,
        'archive_id': arch['id'],
        'segments': len(segs),
        'segments_per_log': per_log,
        'runs': [{'from': _name(a), 'to': _name(z), 'timeline': a[0],
                  'count': (z[1] * per_log + z[2]) - (a[1] * per_log + a[2]) + 1,
                  'from_ts': _mtime(arch_dir, segs[a]), 'to_ts': _mtime(arch_dir, segs[z])} for a, z in runs],
        'gaps': [{'after': _name(a), 'before': _name(z), 'missing': n,
                  'from_ts': _mtime(arch_dir, segs[a]), 'to_ts': _mtime(arch_dir, segs[z])} for a, z, n in gaps],
        'pitr_from_ts': first_pitr['stop'] if first_pitr else None,
        'pitr_to_ts': last_wal_ts,
        'last_wal_ts': last_wal_ts,
        'wal_age_s': int(now - last_wal_ts) if last_wal_ts else None,
        'backups': backups,
        'rto': rto,
        '_keys': keys,
        '_segs': segs,
        '_per_log': per_log,
        '_arch_dir': arch_dir,
    }


def estimate_rto(raw_backups, keys, per_log, seg_index):
    """Odhad obnovy na teraz -> {total_s, copy_bytes, copy_bps, copy_s, wal_bytes, wal_s, label} alebo None.

    copy: veľkosť DB z poslednej úspešnej zálohy / medián rýchlosti posledných
    3 full záloh (bajty DB za sekundu behu). wal: segmenty archívu za koncom
    poslednej zálohy × veľkosť segmentu (4 GiB / segmentov v logu)."""
    ok = sorted((b for b in raw_backups if not b.get('error')),
                key=lambda b: (b.get('timestamp') or {}).get('stop') or 0)
    if not ok:
        return None
    last = ok[-1]
    speeds = []
    for b in [b for b in ok if b.get('type') == 'full'][-3:]:
        t = b.get('timestamp') or {}
        dur = (t.get('stop') or 0) - (t.get('start') or 0)
        size = (b.get('info') or {}).get('size') or 0
        if dur > 0 and size:
            speeds.append(size / dur)
    if not speeds:
        return None
    copy_bps = median(speeds)
    copy_bytes = (last.get('info') or {}).get('size') or 0
    stop = seg_index((last.get('archive') or {}).get('stop'))
    wal_segments = sum(1 for k in keys if stop and k[0] == stop[0] and k[1] * per_log + k[2] > stop[1]) if stop else 0
    wal_bytes = wal_segments * (_LOG_BYTES // per_log)
    copy_s, wal_s = copy_bytes / copy_bps, wal_bytes / RTO_WAL_BPS
    return {'total_s': int(copy_s + wal_s), 'copy_bytes': copy_bytes, 'copy_bps': int(copy_bps), 'copy_s': int(copy_s),
            'wal_bytes': wal_bytes, 'wal_s': int(wal_s), 'label': last.get('label')}


def get(stanza, now=None):
    """build() pre stanzu z aktuálneho pgbackrest info, s cache CACHE_S."""
    now = now or time.time()
    with _lock:
        hit = _cache.get(stanza)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
    raw = next((s for s in get_pgbr_info() or [] if s.get('name') == stanza), None)
    if raw is None:
        return None
    data = dict(build(raw, now=now), checked_at=int(now))
    with _lock:
        _cache[stanza] = (now, data)
    return data


def parse_target_ts(val):
    """Prevedie rôzne formáty cieľového času (timestamp, ISO, YYYY-MM-DD HH:MM:SS) na float timestamp."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            return None
        return float(val)
    if isinstance(val, str):
        val = val.strip()
        if not val:
            return None
        try:
            f = float(val)
            if math.isnan(f) or math.isinf(f):
                return None
            return f
        except ValueError:
            pass
        val_clean = val.replace('T', ' ')
        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%d. %m. %Y %H:%M:%S', '%d. %m. %Y %H:%M'):
            try:
                dt = datetime.strptime(val_clean, fmt)
                return dt.timestamp()
            except ValueError:
                continue
    return None


def evaluate_target(stanza_raw, target_ts, *, target_action='pause', delta=True, repo_path=None, now=None, rec=None):  # noqa: PLR0913
    """Prepočet obnovy na cieľový okamih (PITR):
    - overí, či je cieľový čas v súvislom rade WAL a mimo dier
    - nájde základnú zálohu (najnovšiu pred cieľovým časom)
    - spočíta WAL segmenty medzi koncom zálohy a cieľom
    - odhadne dobu obnovy (RTO) pre tento konkrétny čas
    - vygeneruje bezpečný príkaz pgbackrest restore (čisto informatívne, dashboard obnovu nespúšťa)
    """
    ts = parse_target_ts(target_ts)
    if ts is None:
        return {'valid': False, 'reason': 'Neplatný alebo chýbajúci cieľový čas.', 'code': 'INVALID_TIMESTAMP'}

    repo_path = repo_path or REPO_PATH
    now = now or time.time()
    name = stanza_raw.get('name', '')
    if rec is None:
        rec = build(stanza_raw, repo_path=repo_path, now=now)
    if not rec.get('available'):
        return {'valid': False, 'reason': rec.get('reason', 'Archív nie je dostupný.'), 'code': 'UNAVAILABLE'}

    if rec.get('pitr_from_ts') is None:
        return {'valid': False, 'reason': 'Žiadna záloha nemá súvislý rad WAL segmentov až po súčasnosť.', 'code': 'NO_CONTINUOUS_WAL'}

    dt = datetime.fromtimestamp(ts).astimezone()
    tz_str = dt.strftime('%z')
    tz_formatted = f"{tz_str[:3]}:{tz_str[3:]}" if tz_str else ""
    target_str = dt.strftime('%Y-%m-%d %H:%M:%S') + tz_formatted

    if ts < rec['pitr_from_ts']:
        from_str = datetime.fromtimestamp(rec['pitr_from_ts']).strftime('%Y-%m-%d %H:%M:%S')
        return {
            'valid': False,
            'reason': f'Zvolený čas ({target_str}) je pred najstarším možným bodom obnovy ({from_str}).',
            'code': 'BEFORE_EARLIEST',
            'target_ts': int(ts),
            'target_time': target_str,
        }

    if ts > rec['pitr_to_ts']:
        to_str = datetime.fromtimestamp(rec['pitr_to_ts']).strftime('%Y-%m-%d %H:%M:%S')
        return {
            'valid': False,
            'reason': f'Zvolený čas ({target_str}) je novší ako posledný archivovaný WAL segment ({to_str}).',
            'code': 'AFTER_LATEST',
            'target_ts': int(ts),
            'target_time': target_str,
        }

    for g in rec.get('gaps', []):
        if g.get('from_ts') and g.get('to_ts') and g['from_ts'] <= ts <= g['to_ts']:
            return {
                'valid': False,
                'reason': f'Zvolený čas ({target_str}) spadá do diery vo WAL archíve ({g["missing"]} chýbajúcich segmentov medzi {g["after"]} a {g["before"]}).',
                'code': 'IN_GAP',
                'gap': g,
                'target_ts': int(ts),
                'target_time': target_str,
            }

    ok_backups = [b for b in stanza_raw.get('backup', []) if not b.get('error')]
    ok_backups.sort(key=lambda b: (b.get('timestamp') or {}).get('stop') or 0)
    candidates = [b for b in ok_backups if ((b.get('timestamp') or {}).get('stop') or 0) <= ts]
    if not candidates:
        return {
            'valid': False,
            'reason': f'Pre čas {target_str} neexistuje žiadna predchádzajúca záloha.',
            'code': 'NO_BASE_BACKUP',
            'target_ts': int(ts),
            'target_time': target_str,
        }
    base_backup = candidates[-1]
    base_stop = (base_backup.get('timestamp') or {}).get('stop') or 0

    for g in rec.get('gaps', []):
        if g.get('from_ts') and g.get('to_ts') and base_stop <= g['from_ts'] and g['to_ts'] <= ts:
            return {
                'valid': False,
                'reason': f'Medzi základnou zálohou ({base_backup.get("label")}) a cieľovým časom je diera vo WAL ({g["missing"]} chýbajúcich segmentov).',
                'code': 'GAP_BEFORE_TARGET',
                'gap': g,
                'base_backup': {'label': base_backup.get('label'), 'type': base_backup.get('type')},
                'target_ts': int(ts),
                'target_time': target_str,
            }

    keys = rec.get('_keys')
    segs = rec.get('_segs')
    per_log = rec.get('_per_log')
    arch_dir = rec.get('_arch_dir')
    if keys is None or segs is None or per_log is None or arch_dir is None:
        archives = [a for a in stanza_raw.get('archive') or [] if a.get('id')]
        arch = archives[-1]
        arch_dir = os.path.join(repo_path, 'archive', name, arch['id'])
        segs = _segments(arch_dir)
        per_log = _per_log(segs)
        keys = sorted(segs, key=lambda k: (k[0], k[1] * per_log + k[2]))

    def seg_index(s):
        m = _SEG.match((s or '') + '-')
        if not m:
            return None
        tli, log, seg = (int(gr, 16) for gr in m.groups())
        return tli, log * per_log + seg

    base_stop_key = seg_index((base_backup.get('archive') or {}).get('stop'))
    wal_segments = sum(
        1 for k in keys
        if base_stop_key and k[0] == base_stop_key[0]
        and (k[1] * per_log + k[2]) > base_stop_key[1]
        and (_mtime(arch_dir, segs[k]) or 0) <= ts
    ) if base_stop_key else 0
    wal_bytes = wal_segments * (_LOG_BYTES // per_log)

    speeds = []
    for b in [b for b in ok_backups if b.get('type') == 'full'][-3:]:
        t = b.get('timestamp') or {}
        dur = (t.get('stop') or 0) - (t.get('start') or 0)
        size = (b.get('info') or {}).get('size') or 0
        if dur > 0 and size:
            speeds.append(size / dur)
    copy_bps = int(median(speeds)) if speeds else 50 * 1024 * 1024
    copy_bytes = (base_backup.get('info') or {}).get('size') or 0
    copy_s = int(copy_bytes / copy_bps) if copy_bps else 0
    wal_s = int(wal_bytes / RTO_WAL_BPS)
    total_s = copy_s + wal_s

    action = target_action if target_action in ('pause', 'promote') else 'pause'
    delta_flag = ' --delta' if delta else ''
    cmd = f'sudo -u postgres pgbackrest --stanza={name} --type=time --target="{target_str}" --target-action={action}{delta_flag} restore'

    return {
        'valid': True,
        'target_ts': int(ts),
        'target_time': target_str,
        'target_action': action,
        'delta': bool(delta),
        'base_backup': {
            'label': base_backup.get('label'),
            'type': base_backup.get('type'),
            'stop': base_stop,
            'stop_time': datetime.fromtimestamp(base_stop).strftime('%Y-%m-%d %H:%M:%S') if base_stop else None,
            'size': copy_bytes,
        },
        'wal_segments': wal_segments,
        'wal_bytes': wal_bytes,
        'rto': {
            'total_s': total_s,
            'copy_s': copy_s,
            'wal_s': wal_s,
            'copy_bytes': copy_bytes,
            'copy_bps': copy_bps,
            'wal_bytes': wal_bytes,
        },
        'command': cmd,
    }


def evaluate_target_for_stanza(stanza, target_ts, *, target_action='pause', delta=True, repo_path=None, now=None):  # noqa: PLR0913
    """Vyhľadá stanzu v pgbackrest info a vyhodnotí cieľový čas."""
    raw = next((s for s in get_pgbr_info() or [] if s.get('name') == stanza), None)
    if raw is None:
        return {'valid': False, 'reason': 'Stanza nie je v pgbackrest info', 'code': 'STANZA_NOT_FOUND'}
    repo_path = repo_path or REPO_PATH
    rec = get(stanza, now=now)
    if rec is None:
        return {'valid': False, 'reason': 'Stanza nie je v pgbackrest info', 'code': 'STANZA_NOT_FOUND'}
    if not rec.get('available'):
        return {'valid': False, 'reason': rec.get('reason', 'Archív nie je dostupný.'), 'code': 'UNAVAILABLE'}
    return evaluate_target(raw, target_ts, target_action=target_action, delta=delta, repo_path=repo_path, now=now, rec=rec)

