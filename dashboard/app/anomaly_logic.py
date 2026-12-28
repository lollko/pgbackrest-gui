"""Nezvyčajné zálohy: veľkosť alebo trvanie mimo bežných hodnôt stanzy.

Každá úspešná záloha sa porovná s mediánom predchádzajúcich (najviac
BASELINE) záloh toho istého typu a stanzy. Prvý signál, že sa deje niečo
neplánované — veľký import, nekontrolovane rastúca tabuľka, pomalý disk alebo
sieť, alebo naopak podozrivo malý full (chýbajúce dáta?). Dáta sú len
z pgbackrest info, nič nové sa nezbiera.

Prahy (obe podmienky naraz — malé zálohy kolíšu percentuálne veľa):
  * väčšia:  delta ≥ SIZE_RATIO × medián a aspoň o SIZE_MIN_B viac
  * menší full: veľkosť ≤ SMALL_FULL_RATIO × medián fullov
  * dlhšia:  trvanie ≥ DURATION_RATIO × medián a aspoň o DURATION_MIN_S dlhšie
"""
from statistics import median

BASELINE = 10            # koľko predchádzajúcich záloh typu tvorí „bežné“
MIN_HISTORY = 3          # menej histórie = nič nehodnotiť
SIZE_RATIO = 5.0
SIZE_MIN_B = 1024 ** 3   # 1 GiB
SMALL_FULL_RATIO = 0.5
DURATION_RATIO = 3.0
DURATION_MIN_S = 15 * 60


def _gib(b):
    return f'{b / 1024 ** 3:.1f} GB'


def _dur(s):
    s = int(s)
    return f'{s // 3600} h {s % 3600 // 60} min' if s >= 3600 else f'{s // 60} min'


def check_backup(b, history):
    """Zoznam textov, čím je záloha b nezvyčajná voči history (rovnaký typ)."""
    if len(history) < MIN_HISTORY:
        return []
    out = []
    delta = (b.get('info') or {}).get('delta') or 0
    deltas = [(h.get('info') or {}).get('delta') or 0 for h in history]
    m = median(deltas)
    if m and delta >= SIZE_RATIO * m and delta - m >= SIZE_MIN_B:
        out.append(f'zapísala {_gib(delta)}, bežne {_gib(m)} ({delta / m:.0f}×) — veľký import alebo rast tabuľky?')
    if b.get('type') == 'full':
        size = (b.get('info') or {}).get('size') or 0
        ms = median((h.get('info') or {}).get('size') or 0 for h in history)
        if ms and size <= SMALL_FULL_RATIO * ms:
            out.append(f'databáza má {_gib(size)}, bežne {_gib(ms)} — zmazané dáta alebo iná DB?')
    t = b.get('timestamp') or {}
    dur = (t.get('stop') or 0) - (t.get('start') or 0)
    durs = [((h.get('timestamp') or {}).get('stop') or 0) - ((h.get('timestamp') or {}).get('start') or 0)
            for h in history]
    md = median(durs)
    if md and dur >= DURATION_RATIO * md and dur - md >= DURATION_MIN_S:
        out.append(f'trvala {_dur(dur)}, bežne {_dur(md)} ({dur / md:.0f}×) — pomalý disk, sieť alebo záťaž DB?')
    return out


def detect(backups):
    """{label: {type, stop, reasons}} pre všetky úspešné zálohy stanzy s anomáliou."""
    ok = sorted((b for b in backups if not b.get('error')), key=lambda b: (b.get('timestamp') or {}).get('stop') or 0)
    by_type, out = {}, {}
    for b in ok:
        hist = by_type.setdefault(b.get('type'), [])
        reasons = check_backup(b, hist[-BASELINE:])
        if reasons:
            out[b.get('label')] = {'type': b.get('type'), 'stop': (b.get('timestamp') or {}).get('stop'),
                                   'reasons': reasons}
        hist.append(b)
    return out


def latest(backups):
    """Anomália NAJNOVŠEJ úspešnej zálohy (pre Zabbix a hlavičku detailu) alebo None."""
    ok = [b for b in backups if not b.get('error')]
    if not ok:
        return None
    last = max(ok, key=lambda b: (b.get('timestamp') or {}).get('stop') or 0)
    hit = detect(backups).get(last.get('label'))
    return dict(hit, label=last.get('label')) if hit else None
