"""pgBackRest logy: posledné riadky pre log viewer, priebeh bežiacej zálohy
(percentá, MB/s, ETA, zaseknutie) a posledný expire.

Logy rastú bez obmedzenia (full záloha = milióny riadkov), preto sa číta len
koniec súboru a stav behu sa dopočítava prírastkovo z nových bajtov.
"""
import os
import re
import threading
from collections import deque
from datetime import datetime

from monitoring_logic import get_pgbr_info
from scheduler_logic import verify_logpath

LOG_PATH = os.environ.get('PBR_LOG_PATH', '/var/log/pgbackrest')

# Riadok postupu, varianty podľa nastavenia repa:
#   backup file host:/path (8KB, 50.00%) checksum …
#   backup file host:/path (bundle 5/2537791, 8KB, 50.00%) checksum …   (repo1-bundle)
#   backup file host:/path (bundle 1/0, 1MB->256KB, 50.00%) …           (repo1-block)
#   match file from prior backup host:/path (8KB, 50.00%) …             (--delta, bez prenosu)
# Predtým regex poznal len prvý tvar — s repo1-bundle (produkcia) nesedel
# žiadny riadok a progress bar/MB/s/ETA ostali prázdne.
_RE_PROGRESS = re.compile(
    r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+).*DETAIL: (?:backup|match) file .+?'
    r'\((?:bundle \d+/\d+, )?([\d.]+)([KMGT]?B)(?:->[\d.]+[KMGT]?B)?,\s*([\d.]+)%\)')
_RE_START    = re.compile(r'INFO:\s+backup command begin')
_RE_COMPLETE = re.compile(r'INFO:\s+backup command end:\s+completed successfully')
# Každý iný koniec behu ("aborted with exception [082]", "terminated on signal
# [SIGTERM]") = beh skončil neúspešne. Predtým sa ignoroval: záloha, ktorá
# spadla uprostred kopírovania, ostala RUNNING a po 10 min sa ukázala ako
# "stalled", hoci pgBackRest už dávno nebežal.
_RE_END      = re.compile(r'INFO:\s+backup command end:')
# Len skutocna uroven logu ("P00  ERROR: [050]: ..."), nie lubovolny vyskyt
# slova -- predtym (IGNORECASE, bez hranic) stacil subor .../error.log v
# DETAIL riadku a beh sa tvaril ako zlyhany.
_RE_ERROR    = re.compile(r'\b(?:ERROR|FATAL):')
_START_MARKER = b'backup command begin'
_TAIL_CHUNK = 1024 * 1024
_TS_FMT = "%Y-%m-%d %H:%M:%S.%f"


def _size_to_mb(value, unit):
    """Konvertuje hodnotu s jednotkou na MB."""
    multipliers = {'B': 1 / 1024 / 1024, 'KB': 1 / 1024, 'MB': 1, 'GB': 1024, 'TB': 1024 * 1024}
    return float(value) * multipliers.get(unit.upper(), 1)


def _parse_log_ts(line):
    """Vytiahne timestamp zo začiatku log riadku (lokálny čas, naive datetime)."""
    m = re.match(r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})', line or '')
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


_line_count_cache = {}          # cesta -> (inode, začiatok súboru, prečítaných bajtov, počet \n)
_line_count_lock = threading.Lock()
_HEAD_BYTES = 4096


def _head(path):
    """Prvé bajty súboru — odtlačok pre prírastkové čítanie. Samotný inode a
    veľkosť nestačia: logrotate copytruncate vyprázdni ten istý súbor a ak
    medzitým nikto nepolluje, narastie späť nad uložený offset — bez
    odtlačku by sa nový obsah bral ako pokračovanie starého."""
    with open(path, 'rb') as f:
        return f.read(_HEAD_BYTES)


def _same_file(path, st, ino, head, done):
    """Je to ten istý súbor, ktorý sme čítali (inode, nezmenšil sa, sedí
    odtlačok začiatku)? False = rotácia/orezanie -> čítať odznova.
    """
    if ino != st.st_ino or st.st_size < done:
        return False
    now = _head(path)
    return now[:len(head)] == head


def _count_lines(path, st):
    """Počet riadkov súboru; pri raste súboru dopočíta len pribudnutú časť."""
    with _line_count_lock:
        ino, head, done, newlines = _line_count_cache.get(path, (None, b'', 0, 0))
        if not _same_file(path, st, ino, head, done):
            done, newlines = 0, 0
        with open(path, 'rb') as f:
            f.seek(done)
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                newlines += chunk.count(b'\n')
            done = f.tell()
            last = b''
            if done:
                f.seek(done - 1)
                last = f.read(1)
        _line_count_cache[path] = (st.st_ino, _head(path), done, newlines)
    return newlines + (1 if last and last != b'\n' else 0)


def _tail_file(path, lines):
    """Poslednych `lines` riadkov + celkovy pocet riadkov. Koniec sa číta
    odzadu po 64 kB a počet riadkov sa dopočítava prírastkovo — predtým sa
    každých 5 s (log viewer) prechádzal celý, neobmedzene rastúci log."""
    st = os.stat(path)
    total = _count_lines(path, st)
    with open(path, 'rb') as f:
        pos, buf = st.st_size, b''
        while pos > 0 and buf.count(b'\n') <= lines:
            step = min(64 * 1024, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + buf
    return buf.decode('utf-8', 'replace').splitlines()[-lines:], total


def _read_last_run(path, with_end=False, marker=_START_MARKER, max_bytes=None):
    """Riadky od posledneho 'backup command begin' po koniec suboru.
    Cita subor odzadu po 1 MB blokoch, takze 5s polling nemusi zakazdym
    prechadzat cely backup log. None ak zaciatok behu v logu nie je.
    with_end=True: (riadky, offset za posledným celým riadkom) — rozpísaný
    posledný riadok sa vynechá, prečíta sa pri ďalšom (prírastkovom) čítaní."""
    overlap = len(marker) - 1
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        pos = end = f.tell()
        later = []      # uz precitane bloky za aktualnym (v poradi od konca)
        head = b''      # prvych `overlap` bajtov textu za aktualnym blokom
        while pos > 0 and (max_bytes is None or end - pos < max_bytes):
            step = min(_TAIL_CHUNK, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step)
            # Hladame len v novom bloku + presahu do nasledujuceho textu
            # (marker moze lezat cez hranicu) -- nie v celom doteraz nacitanom
            # buffri, inak je cena kvadraticka voci dlzke behu.
            idx = (chunk + head).rfind(marker)
            if idx == -1:
                later.append(chunk)
                head = (chunk + head)[:overlap]
                continue
            nl = chunk.rfind(b'\n', 0, idx)
            first = chunk[nl + 1:] if nl != -1 else _read_back_to_newline(f, pos) + chunk
            data = first + b''.join(reversed(later))
            if with_end:
                cut = data.rfind(b'\n') + 1
                end -= len(data) - cut
                return data[:cut].decode('utf-8', 'replace').splitlines(), end
            return data.decode('utf-8', 'replace').splitlines()
    return (None, end) if with_end else None


def _read_back_to_newline(f, pos):
    """Bajty od posledneho '\\n' pred `pos` po `pos` (zaciatok riadku, ktory
    zacina v skorsom bloku nez marker)."""
    parts = []
    while pos > 0:
        step = min(_TAIL_CHUNK, pos)
        pos -= step
        f.seek(pos)
        chunk = f.read(step)
        nl = chunk.rfind(b'\n')
        if nl != -1:
            parts.append(chunk[nl + 1:])
            break
        parts.append(chunk)
    return b''.join(reversed(parts))


def _backup_finished_in_info(stanza, run_start):
    """True ak pgBackRest info ukazuje úspešnú zálohu dokončenú po štarte tohto
    behu. Beh teda reálne skončil, aj keď to log nezachytil — napr. orezaný či
    zrotovaný log, alebo proces ktorý dopadol dobre ale nestihol zapísať
    'completed successfully'. Bez tejto kontroly mohol dashboard ukazovať
    RUNNING/stalled donekonečna."""
    if run_start is None:
        return False
    info = get_pgbr_info()
    if not info:
        return False
    run_start_ts = run_start.timestamp()
    for s in info:
        if s.get("name") != stanza:
            continue
        for b in s.get("backup", []):
            if not b.get("error") and b.get("timestamp", {}).get("stop", 0) >= run_start_ts:
                return True
    return False


def get_latest_logs(stanza=None, lines=200, log_type='backup'):
    """log_type: 'backup' (default, PBR_LOG_PATH/<stanza>-backup.log)
    alebo 'verify' (PBR_VERIFY_DIR/pbr-verify-<stanza>.log — kam zapisuje
    plánovaný aj manuálny verify)."""
    if log_type == 'verify':
        if not stanza:
            return ["Pre verify logy je potrebné zadať stanzu"], 0
        full_path = verify_logpath(stanza)
        if not os.path.exists(full_path):
            return ["Verify pre túto stanzu ešte nikdy nebežal."], 0
    else:
        if stanza:
            file_name = f"{stanza}-backup.log"
        else:
            try:
                files = sorted(f for f in os.listdir(LOG_PATH) if f.endswith('.log'))
            except OSError as e:
                return [f"Chyba: {e}"], 0
            if not files:
                return [], 0
            file_name = files[-1]
        full_path = os.path.join(LOG_PATH, file_name)
        if not os.path.exists(full_path):
            return [f"Súbor neexistuje: {full_path}"], 0
    try:
        return _tail_file(full_path, lines)
    except OSError as e:
        return [f"Chyba: {e}"], 0


def _speed_and_eta(points):
    """points = [(ts_str, kumulativne_mb, percent)] -> (MB/s, ETA s).
    Rychlost z poslednych 60 s: spracovane MB / cas. Predtym sa brala
    velkost POSLEDNEHO suboru ako keby to bol celkovy spracovany objem, takze
    MB/s bolo nezmyselne (skakalo podla velkosti aktualneho suboru)."""
    # Okno posledných 60 s (odzadu, parsuje len koniec): 10 riadkov pri
    # process-max=4 a malých súboroch často trvalo zlomok sekundy -> MB/s
    # skákalo alebo chýbalo.
    if len(points) < 2:
        return None, None
    try:
        last_t = datetime.strptime(points[-1][0], _TS_FMT)
        first = points[-2]
        for p in reversed(points[:-1]):
            if (last_t - datetime.strptime(p[0], _TS_FMT)).total_seconds() > 60:
                break
            first = p
        dt = (last_t - datetime.strptime(first[0], _TS_FMT)).total_seconds()
    except ValueError:
        return None, None
    d_mb = points[-1][1] - first[1]
    d_pct = points[-1][2] - first[2]
    if dt <= 0 or d_pct <= 0:
        return None, None
    speed = round(d_mb / dt, 1) if d_mb > 0 else None
    eta = int((100 - points[-1][2]) / (d_pct / dt))
    return speed, eta


class _RunState:
    """Stav posledného behu zálohy poskladaný z riadkov logu. Drží sa medzi
    volaniami — ďalšie volanie dočíta len nové bajty (predtým sa každých 5 s
    pre každú stanzu parsoval celý beh; full záloha s miliónmi súborov = stovky
    MB logu opakovane)."""

    def __init__(self, start_line, ino):
        """Nový beh od riadku 'backup command begin'."""
        self.ino = ino
        self.head = b''
        self.offset = 0
        self.run_start = _parse_log_ts(start_line)
        self.completed = False
        self.aborted = None             # riadok "backup command end: aborted …"
        self.has_error = None
        self.last_info = start_line.strip()
        self.last_progress = None
        self.done_mb = 0.0
        self.n_points = 0
        # (ts, kumulatívne MB, %) — pre MB/s stačí koniec (okno 60 s)
        self.points = deque(maxlen=20000)

    def feed(self, line):
        """Spracuje jeden riadok logu: priebeh (percentá, MB), chyba, koniec behu."""
        m = _RE_PROGRESS.search(line)
        if m:
            self.done_mb += _size_to_mb(m.group(2), m.group(3))
            self.points.append((m.group(1), self.done_mb, float(m.group(4))))
            self.n_points += 1
            self.last_progress = line
            return
        if 'INFO' in line:
            self.last_info = line.strip()
        if _RE_COMPLETE.search(line):
            self.completed = True
        elif _RE_END.search(line):
            self.aborted = line.strip()
        elif self.has_error is None and _RE_ERROR.search(line):
            self.has_error = line.strip()


_run_cache = {}                 # cesta k logu -> _RunState
_run_cache_lock = threading.Lock()


def _feed_lines(state, lines, ino):
    """Riadky do stavu; nový 'backup command begin' začne nový beh."""
    for line in lines:
        if _RE_START.search(line):
            state = _RunState(line, ino)
        elif state is not None:
            state.feed(line)
    return state


def _run_state(path):
    """Aktuálny _RunState pre log (None = v logu nie je žiadny beh)."""
    st = os.stat(path)
    with _run_cache_lock:
        state = _run_cache.get(path)
        if state is None or not _same_file(path, st, state.ino, state.head, state.offset):
            # prvé čítanie / rotácia / orezaný log -> od posledného začiatku behu
            lines, end = _read_last_run(path, with_end=True)
            state = _feed_lines(None, lines or [], st.st_ino)
            if state is None:
                _run_cache.pop(path, None)
                return None
            state.offset = end
            state.head = _head(path)
        elif st.st_size > state.offset:
            with open(path, 'rb') as f:
                f.seek(state.offset)
                data = f.read(st.st_size - state.offset)
            cut = data.rfind(b'\n') + 1
            if cut:
                new_offset = state.offset + cut
                head = state.head
                state = _feed_lines(state, data[:cut].decode('utf-8', 'replace').splitlines(), st.st_ino)
                state.offset, state.head = new_offset, state.head or head
        _run_cache[path] = state
        return state


def get_backup_status(stanza):
    """Stav posledného behu zálohy stanzy z jej backup logu.

    -> running, percent, MB/s, ETA, spracovaný objem, posledný riadok,
    stalled (>10 min bez novej aktivity) a chyba behu.
    """
    full_path = os.path.join(LOG_PATH, f"{stanza}-backup.log")
    if not os.path.exists(full_path):
        return {"running": False, "percent": None, "last_line": None, "error": f"log nenajdeny: {full_path}"}
    try:
        state = _run_state(full_path)
    except OSError as e:
        return {"running": False, "percent": None, "last_line": None, "error": str(e)}
    if state is None:
        return {"running": False, "percent": None, "last_line": None, "error": None}

    completed = state.completed
    has_error = state.has_error
    # Ak log síce nezachytil "completed successfully", ale pgBackRest info
    # potvrdzuje dokončenú zálohu po štarte behu — beh reálne skončil.
    if not completed and not has_error and _backup_finished_in_info(stanza, state.run_start):
        completed = True

    if completed:
        return {"running": False, "percent": 100, "last_line": state.last_info, "error": None,
                "speed_mb_s": None, "eta_s": None, "stalled": False}

    progress_points = list(state.points)
    # Beh skončil chybou: pgBackRest zapísal koniec behu bez "completed
    # successfully", alebo chyba prišla ešte pred kopírovaním (napr. lock conflict).
    if state.aborted or (has_error and not progress_points):
        err = has_error or state.aborted
        percent = round(min(progress_points[-1][2], 99), 1) if progress_points else None
        return {"running": False, "percent": percent, "last_line": err, "error": err,
                "speed_mb_s": None, "eta_s": None, "stalled": False, "failed": True,
                "failed_at": state.aborted[:23] if state.aborted else None}

    percent = speed_mb_s = eta_s = None
    stalled = False
    running = True
    if progress_points:
        percent = round(min(progress_points[-1][2], 99), 1)
        speed_mb_s, eta_s = _speed_and_eta(progress_points)
        # Stalled detekcia - posledny DETAIL starsi ako 10 minut
        try:
            last_ts = datetime.strptime(progress_points[-1][0], _TS_FMT)
            stalled = (datetime.now() - last_ts).total_seconds() > 600
        except ValueError:
            pass
    elif state.run_start and (datetime.now() - state.run_start).total_seconds() > 7200:
        # Žiadne DETAIL riadky — buď beh len začal, alebo dávno zomrel bez
        # zápisu konca. Ak je štart starší ako 2h, nepovažujeme to za bežiace
        # (inak by stanza ukazovala RUNNING donekonečna).
        running = False

    return {
        "running":    running and not stalled,
        "stalled":    stalled,
        "percent":    percent,
        # počas behu posledný spracovaný súbor (posledný INFO je len
        # "backup command begin" až do konca zálohy)
        "last_line":  state.last_progress.strip() if state.last_progress else state.last_info,
        "error":      has_error,
        "speed_mb_s": None if stalled else speed_mb_s,
        "eta_s":      None if stalled else eta_s,
        # spracovaný objem behu (súčet veľkostí súborov z DETAIL riadkov)
        "done_mb":    round(state.done_mb, 1) if state.n_points else None,
    }


# ===== Expire (retencia) =====
# pgbackrest backup po úspešnej zálohe sám spustí expire; loguje do toho istého
# <stanza>-backup.log (ručný `pgbackrest expire` do <stanza>-expire.log):
#   INFO: expire command begin 2.59.1: ...
#   INFO: repo1: expire full backup set 20260901-010000F, 20260901-010000F_20260902-020000D
#   INFO: repo1: remove expired backup 20260901-010000F_20260902-020000D
#   INFO: repo1: 17-1 remove archive, start = 0000000100000190000000A1, stop = 0000000100000191000000B7
#   INFO: expire command end: completed successfully (412ms)
_RE_EXPIRE_SET = re.compile(r'expire (full|diff|incr) backup(?: set)?:? (.+)$')
_RE_EXPIRE_REMOVED = re.compile(r'remove expired backup (\S+)')
_RE_EXPIRE_ARCHIVE = re.compile(r'(\d+-\d+) remove archive, start = (\S+), stop = (\S+)')
_RE_EXPIRE_END = re.compile(r'expire command end: (.+?)(?: \((\d+)ms\))?$')
_EXPIRE_SCAN_BYTES = 32 * 1024 * 1024   # expire býva na konci behu — ďalej nehľadáme


def parse_expire_run(lines):
    """Riadky od 'expire command begin' -> súhrn behu."""
    out = {'started': None, 'finished': None, 'result': 'running', 'error': None, 'duration_ms': None,
           'expired': [], 'removed_backups': [], 'archive_removed': []}
    out['started'] = _parse_log_ts(lines[0]).isoformat(sep=' ') if lines and _parse_log_ts(lines[0]) else None
    for line in lines[1:]:
        if _RE_START.search(line):          # ďalší backup — expire tohto behu skončil bez 'end'
            break
        m = _RE_EXPIRE_SET.search(line)
        if m:
            out['expired'].append({'type': m.group(1), 'labels': [x.strip() for x in m.group(2).split(',') if x.strip()]})
            continue
        m = _RE_EXPIRE_REMOVED.search(line)
        if m:
            out['removed_backups'].append(m.group(1))
            continue
        m = _RE_EXPIRE_ARCHIVE.search(line)
        if m:
            out['archive_removed'].append({'archive_id': m.group(1), 'start': m.group(2), 'stop': m.group(3)})
            continue
        if out['error'] is None and _RE_ERROR.search(line):
            out['error'] = line.strip()
        m = _RE_EXPIRE_END.search(line)
        if m:
            ts = _parse_log_ts(line)
            out['finished'] = ts.isoformat(sep=' ') if ts else None
            out['result'] = 'ok' if 'completed successfully' in m.group(1) else 'error'
            out['duration_ms'] = int(m.group(2)) if m.group(2) else None
            break
    return out


def _last_real_expire(path):
    """Riadky posledného OSTRÉHO expire v logu (posledných _EXPIRE_SCAN_BYTES).

    Náhľad z dashboardu (`expire --dry-run`) sa zapisuje do toho
    istého logu — bez preskočenia by sa tváril ako posledný expire, ktorý
    „odstránil“ desiatky záloh, hoci sa nič nezmazalo."""
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        f.seek(max(0, size - _EXPIRE_SCAN_BYTES))
        lines = f.read().decode('utf-8', 'replace').splitlines()
    starts = [i for i, ln in enumerate(lines) if 'expire command begin' in ln]
    for n, i in reversed(list(enumerate(starts))):
        if '--dry-run' in lines[i]:
            continue
        return lines[i:starts[n + 1] if n + 1 < len(starts) else len(lines)]
    return None


def get_last_expire(stanza):
    """Posledný ostrý expire stanzy z backup aj expire logu (novší vyhráva), None ak žiadny."""
    best = None
    for name in (f'{stanza}-backup.log', f'{stanza}-expire.log'):
        path = os.path.join(LOG_PATH, name)
        try:
            lines = _last_real_expire(path)
        except OSError:
            continue
        if not lines:
            continue
        run = parse_expire_run(lines)
        if best is None or (run['started'] or '') > (best['started'] or ''):
            best = run
    return best
