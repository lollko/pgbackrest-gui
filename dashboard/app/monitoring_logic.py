"""Stav pgBackRest: `pgbackrest info` s cache, metriky stanz, pgbackrest.conf
(stanzy, IP, retencia), bežiace procesy z /proc a rozrobené zálohy v repozitári.
"""
import configparser
import json
import os
import subprocess
import threading
import time

import anomaly_logic

REPO_PATH = os.environ.get('PBR_REPO_PATH', '/var/lib/pgbackrest')
PGBACKREST_CONF = os.environ.get('PGBACKREST_CONF', '/etc/pgbackrest/pgbackrest.conf')

# --- Shared cache pre pgbackrest info ---
_info_cache = {"data": None, "ts": 0, "lock": threading.Lock()}
INFO_CACHE_TTL = 60

# --- Cache pre `pgbackrest version` (volane z verejneho /api/health) ---
_binary_cache = {"ok": None, "ts": 0}
BINARY_CACHE_TTL = 30


def read_conf_stanzas():
    """Vrati {stanza: sekcia} z pgbackrest.conf. Vynecha [global] a sekcie
    viazane na prikaz ([global:backup], [stanza:archive-push] ...)."""
    # interpolation=None: hodnota s '%' (napr. repo1-cipher-pass) by inak
    # zhodila parser; strict=False: duplicitny kluc nie je fatalny.
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.read(PGBACKREST_CONF)
    return {s: cfg[s] for s in cfg.sections()
            if s.lower() != 'global' and ':' not in s}


# pgBackRest defaulty (retention-full nemá default — bez neho pgbackrest
# pri backup varuje a nič neexpiruje)
_RETENTION_DEFAULTS = {'retention-full-type': 'count', 'retention-archive-type': 'full'}


def get_retention_settings(stanza, repo=1):
    """repoN-retention-* z pgbackrest.conf; sekcia stanzy prebíja [global]."""
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.read(PGBACKREST_CONF)
    prefix = f'repo{repo}-retention-'
    out = dict(_RETENTION_DEFAULTS)
    for section in ('global', stanza):
        if cfg.has_section(section):
            for k, v in cfg[section].items():
                if k.startswith(prefix):
                    out[k[len(f'repo{repo}-'):]] = v.strip()
    return out


def get_stanza_ips():
    """Vytiahne IP adresy stanz z pgbackrest.conf"""
    ips = {}
    for name, section in read_conf_stanzas().items():
        ip = section.get('pg1-host')
        if ip:
            ips[name] = ip
    return ips


# Staršie dáta ako toto sa už nevracajú (radšej chyba ako mesiac staré info).
INFO_MAX_STALE = 600
INFO_TIMEOUT = int(os.environ.get('PBR_INFO_TIMEOUT', '120'))
_info_fetch_lock = threading.Lock()       # naraz beží najviac jeden `pgbackrest info`
_info_refreshing = threading.Event()


def _fetch_info():
    """`pgbackrest info --output=json` -> zoznam stanz, None pri chybe/timeoute."""
    try:
        result = subprocess.run(['pgbackrest', 'info', '--output=json'],
                                capture_output=True, text=True, timeout=INFO_TIMEOUT, check=False)
        return json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _store_info(data):
    """Uloží výsledok do cache (None = neúspech, cache sa nemení)."""
    if data is not None:
        with _info_cache["lock"]:
            _info_cache["data"], _info_cache["ts"] = data, time.time()


def _refresh_in_background():
    """Obnoví cache v samostatnom vlákne (stale-while-revalidate)."""
    def job():
        """Telo vlákna: jedno `pgbackrest info` naraz, potom zhodí príznak obnovy."""
        try:
            with _info_fetch_lock:
                _store_info(_fetch_info())
        finally:
            _info_refreshing.clear()
    _info_refreshing.set()
    threading.Thread(target=job, name='pgbr-info-refresh', daemon=True).start()


def get_pgbr_info():
    """`pgbackrest info` s cache 60 s. Po expirácii sa vrátia doterajšie dáta
    a obnova beží na pozadí (stale-while-revalidate) — pri 100 stanzách trvá
    info desiatky sekúnd a predtým na neho čakala požiadavka, ktorá cache
    trafila po expirácii (a pod zámkom aj všetky súbežné)."""
    with _info_cache["lock"]:
        data, age = _info_cache["data"], time.time() - _info_cache["ts"]
    if data is not None and age < INFO_CACHE_TTL:
        return data
    if data is not None and age < INFO_MAX_STALE:
        if not _info_refreshing.is_set():
            _refresh_in_background()
        return data
    with _info_fetch_lock:
        with _info_cache["lock"]:        # medzitým mohol obnoviť iný thread
            if _info_cache["data"] is not None and time.time() - _info_cache["ts"] < INFO_CACHE_TTL:
                return _info_cache["data"]
        data = _fetch_info()
        _store_info(data)
        return data


def pgbackrest_binary_ok():
    """True ak `pgbackrest version` prejde. Cache 30s -- /api/health je bez
    autentifikacie, takze nesmie pri kazdom volani spustat proces."""
    now = time.time()
    if _binary_cache["ok"] is not None and now - _binary_cache["ts"] < BINARY_CACHE_TTL:
        return _binary_cache["ok"]
    try:
        r = subprocess.run(['pgbackrest', 'version'], capture_output=True,
                           text=True, timeout=5, check=False)
        ok = r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    _binary_cache.update(ok=ok, ts=now)
    return ok


# ===== Bežiace pgBackRest procesy (/proc) =====
_PROC_COMMANDS = ('backup', 'restore', 'verify', 'check', 'expire',
                  'archive-push', 'archive-get', 'stanza-create', 'stanza-upgrade')


def proc_stat(pid):
    """Polia /proc/<pid>/stat za názvom procesu: [0] = stav (R/S/Z…),
    [1] = PPID, [19] = starttime (man proc(5): pole 3 a ďalej). OSError keď
    proces medzitým skončil. comm (2. pole) môže obsahovať medzery aj zátvorky,
    preto sa delí až za poslednou ')'."""
    with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
        stat = f.read()
    return stat[stat.rindex(')') + 2:].split()


def _proc_age_s(pid):
    """Vek procesu v sekundach z /proc/<pid>/stat (None ak sa neda zistit)."""
    try:
        starttime = int(proc_stat(pid)[19])
        hz = os.sysconf(os.sysconf_names['SC_CLK_TCK'])
        with open('/proc/uptime', encoding='utf-8') as f:
            uptime = float(f.read().split()[0])
        return int(uptime - starttime / hz)
    except (OSError, ValueError, IndexError, KeyError, AttributeError):
        return None


def list_pgbackrest_processes(with_age=True):
    """Zoznam bežiacich pgBackRest procesov -- cita priamo z /proc (bez
    závislosti na `ps`; pôvodne kvôli Dockeru s pid: host).

    Proces sa berie len ak je spustitelny subor naozaj `pgbackrest` (argv[0]).
    Predtym stacil podretazec 'pgbackrest' kdekolvek v prikazovom riadku, takze
    napr. `tail -f /var/log/pgbackrest/x.log` alebo `vim pgbackrest.conf` sa
    tvarili ako bežiaca zaloha a blokovali plánované joby."""
    procs = []
    try:
        pids = [p for p in os.listdir('/proc') if p.isdigit()]
    except OSError:
        return procs
    for pid in pids:
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                raw = f.read()
        except OSError:
            continue
        args = [a.decode('utf-8', 'replace') for a in raw.split(b'\x00') if a]
        if not args or os.path.basename(args[0]) != 'pgbackrest':
            continue
        stanza = btype = None
        command = 'unknown'
        for a in args[1:]:
            if a.startswith('--stanza='):
                stanza = a.split('=', 1)[1]
            elif a.startswith('--type='):
                btype = a.split('=', 1)[1]
            elif not a.startswith('-') and command == 'unknown':
                # lokalne worker procesy maju prikaz v tvare "backup:local"
                cmd = a.split(':', 1)[0]
                if cmd in _PROC_COMMANDS:
                    command = cmd
        procs.append({
            'pid':     int(pid),
            'stanza':  stanza,
            'command': command,
            'type':    btype,
            'age_s':   _proc_age_s(pid) if with_age else None,
            'cmd':     ' '.join(args)[:120],
        })
    return procs


# Príkazy, ktoré s backup/verify nekolidujú: archive-push/-get z DB servera
# bežia na repo hoste ako `archive-push:remote` neustále (každý WAL segment) a
# pgbackrest ich pustí súbežne so zálohou. Predtým sa rátali ako "obsadené",
# takže plánovaná záloha sa pri vyťaženej DB potichu preskočila.
# `check` (version check plánovača každých 5 min, tlačidlo Check) neberie
# backup lock — záloha môže bežať súčasne. Predtým ju blokoval: pokusy INCR
# o :49, :59, :09, :19 (opakovanie po 10 min = násobok 5-min intervalu
# checku) sa po reštarte plánovača trafili zakaždým do checku tej istej
# stanzy a INCR sa celý deň vzdával.
_NON_BLOCKING_COMMANDS = ('archive-push', 'archive-get', 'check')


def stanza_blockers(stanza):
    """Bežiace pgBackRest procesy stanzy, ktoré bránia spusteniu backup/verify."""
    return [p for p in list_pgbackrest_processes(with_age=False)
            if p['stanza'] == stanza and p['command'] not in _NON_BLOCKING_COMMANDS]


def is_stanza_busy(stanza):
    """True ak pre stanzu bezi pgBackRest proces, ktory blokuje backup/verify.
    Porovnava sa presna hodnota --stanza= -- predtym podretazec, takze stanza
    'abc' sa tvarila ako obsadena aj pri bežiacom '--stanza=abcd'."""
    return bool(stanza_blockers(stanza))


# ===== Rozrobené zálohy v repozitári =====
_REPO_SKIP = ('backup.info', 'backup.info.copy', 'backup.history', 'latest')


def _label_type(label):
    """Typ zalohy z labelu (…F = full, …_…D = diff, …_…I = incr)."""
    suffix = label.split('_')[-1]
    return {'F': 'full', 'D': 'diff', 'I': 'incr'}.get(suffix[-1:], 'unknown')


DIR_SIZE_CACHE_TTL = 60
_dir_size_cache = {}
_dir_size_lock = threading.Lock()


def _dir_size(path):
    """(bajty, počet súborov) adresára rekurzívne s TTL cache (60 s).

    Chráni pred nadmerným I/O zaťažovaním disku pri behu veľkých (TB) záloh,
    kde by neobmedzený os.walk pri každom 8s polle prechádzal státisíce súborov.
    """
    now = time.time()
    with _dir_size_lock:
        cached = _dir_size_cache.get(path)
        if cached and (now - cached[0]) < DIR_SIZE_CACHE_TTL:
            return cached[1]

    total = count = 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
                count += 1
            except OSError:
                pass

    res = (total, count)
    with _dir_size_lock:
        if len(_dir_size_cache) > 200:
            expired = [k for k, v in _dir_size_cache.items() if now - v[0] >= DIR_SIZE_CACHE_TTL]
            for k in expired:
                _dir_size_cache.pop(k, None)
        _dir_size_cache[path] = (now, res)
    return res



def find_active_backups():
    """Bežiace zálohy zistené priamo z repo.
    pgBackRest 2.50+ ukladá rozrobené zálohy ako adresár BEZ backup.manifest.
    Hotová záloha má backup.manifest + backup.manifest.copy.
    """
    out = []
    backup_dir = os.path.join(REPO_PATH, 'backup')
    try:
        stanzas = os.listdir(backup_dir)
    except OSError:
        return out
    for stanza in stanzas:
        stanza_dir = os.path.join(backup_dir, stanza)
        try:
            entries = os.listdir(stanza_dir)
        except OSError:
            continue
        for entry in entries:
            fp = os.path.join(stanza_dir, entry)
            if entry in _REPO_SKIP or not os.path.isdir(fp):
                continue
            if os.path.exists(os.path.join(fp, 'backup.manifest')):
                continue  # hotova zaloha
            try:
                age_s = int(time.time() - os.path.getmtime(fp))
            except OSError:
                age_s = None
            size, count = _dir_size(fp)
            out.append({
                'stanza': stanza,
                'label': entry,
                'type': _label_type(entry),
                'age_s': age_s,
                'temp_size_bytes': size,
                'file_count': count,
            })
    return out


def get_disk_prediction(disk_info, stanzas_info):
    """Vypocita odhadovany pocet dni kym sa zapln disk na zaklade tempa za poslednych 7 dni."""
    if not disk_info or "free" not in disk_info or not stanzas_info:
        return None

    week_ago = time.time() - (7 * 86400)
    total_delta_7d = 0

    for stanza in stanzas_info:
        for backup in stanza.get("backup", []):
            if not backup.get("error") and backup.get("timestamp", {}).get("stop", 0) > week_ago:
                repo_info = backup.get("info", {}).get("repository", {})
                total_delta_7d += repo_info.get("delta", 0)

    daily_avg_bytes = total_delta_7d / 7
    if daily_avg_bytes <= 0:
        return None  # nedostatok dat

    free_bytes = disk_info["free"] * (1024 ** 3)
    return round(free_bytes / daily_avg_bytes)


def format_duration(seconds):
    """Sekundy -> „2h 5m“ / „3m 10s“ / „45s“ (formát čítaný aj Zabbixom)."""
    if seconds < 0:
        return "0s"
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{int(h)}h {int(m)}m"
    if m > 0:
        return f"{int(m)}m {int(s)}s"
    return f"{int(s)}s"


def get_retention_info(stanza_raw):
    """Počty full/diff/incr záloh stanzy z pgbackrest info."""
    backups = stanza_raw.get("backup", [])
    if not isinstance(backups, list):
        backups = []
    counts = {"full": 0, "diff": 0, "incr": 0}
    for b in backups:
        t = b.get("type", "") if isinstance(b, dict) else ""
        if t in counts:
            counts[t] += 1
    return {"counts": counts, "total": len(backups)}


def get_wal_status(stanza_raw):
    """Rozsah WAL archívu (min/max segment) stanzy z pgbackrest info."""
    archive_list = stanza_raw.get("archive", [])
    if not archive_list or not isinstance(archive_list, list):
        return {"status": "unknown", "min": None, "max": None}
    first = archive_list[0]
    # pgbackrest 2.x: archive[].min / archive[].max priamo
    wal_min = first.get("min")
    wal_max = first.get("max")
    # niektoré verzie majú database[].id.min / max
    if not wal_min:
        for db in first.get("database", []):
            db_id = db.get("id", {})
            if isinstance(db_id, dict):
                wal_min = db_id.get("min")
                wal_max = db_id.get("max")
                break
    return {"status": "ok", "min": wal_min, "max": wal_max}


_wal_mtime_cache = {}


def last_archived_wal_ts(stanza_raw):
    """Čas (mtime) posledného archivovaného WAL segmentu priamo z repozitára:
    archive/<stanza>/<archive-id>/<prvých 16 znakov>/<segment>-<sha1>[.ext].
    None, ak súbor nie je (iný repo path, repo2, ešte nič nearchivované).

    Výsledok mtime pre konkrétny segment (seg je nemenný archívny názov) sa
    cachuje v pamäti, aby opakovaný Zabbix scrape (každých 5 min) ani /server
    poll (každých 8 s) neprehľadávali disk, kým nepribudne nový WAL segment.
    """
    name = stanza_raw.get('name')
    best = None
    for a in stanza_raw.get('archive') or []:
        seg, aid = a.get('max'), a.get('id')
        if not (name and seg and aid) or len(seg) != 24:
            continue
        cache_key = (name, aid, seg)
        if cache_key in _wal_mtime_cache:
            m = _wal_mtime_cache[cache_key]
            best = m if best is None else max(best, m)
            continue
        try:
            with os.scandir(os.path.join(REPO_PATH, 'archive', name, aid, seg[:16])) as it:
                for e in it:
                    if e.name.startswith(seg):
                        m = int(e.stat().st_mtime)
                        _wal_mtime_cache[cache_key] = m
                        best = m if best is None else max(best, m)
        except OSError:
            continue
    if len(_wal_mtime_cache) > 500:
        _wal_mtime_cache.clear()
    return int(best) if best else None


def get_multi_repo_info(stanza_raw):
    """Vráti info o všetkých repozitároch pre danú stanzu."""
    return [{
        "key":    repo.get("key"),
        # pgBackRest JSON používa kľúč "cipher" (nie "cipher-type")
        "cipher": repo.get("cipher", repo.get("cipher-type", "none")),
        "status": repo.get("status", {}).get("message", "unknown"),
        "code":   repo.get("status", {}).get("code", -1),
    } for repo in stanza_raw.get("repos", stanza_raw.get("repo", []))]


def get_zabbix_metrics():
    """Stav každej stanzy z pgbackrest info (pre UI aj Zabbix).

    status = výsledok NAJNOVŠIEHO pokusu (aj chybový kód stanzy),
    údaje o veľkosti a čase sú z poslednej ÚSPEŠNEJ zálohy.
    """
    info = get_pgbr_info()
    if info is None:
        # Vždy vraciame aj kľúč "stanzas" (prázdny) — konzumenti
        # (napr. /api/metrics) cez neho iterujú a inak by spadli na KeyError.
        return {"overall_status": "ERROR", "stanzas": {},
                "error": "pgBackRest info failed"}
    # Bežiaca záloha = pgbackrest backup proces pre stanzu. Predtym sa merala
    # velkost adresara backup/<stanza>/temp, ktory pgBackRest nevytvara --
    # Zabbix metrika backup_running bola preto vzdy 0.
    running = {p['stanza'] for p in list_pgbackrest_processes(with_age=False)
               if p['command'] == 'backup'}
    metrics = {"overall_status": "OK", "stanzas": {}}
    try:
        for stanza in info:
            name = stanza["name"]
            backups = stanza.get("backup", [])
            successful = [b for b in backups if not b.get("error")]
            last_backup = backups[-1] if backups else {}
            newest_failed = bool(last_backup.get("error"))
            entry = {
                "status": "ERROR",
                "last_success_timestamp": 0,
                "duration": "---",
                "backup_running": name in running,
                "last_backup_failed": newest_failed,
                "last_backup_type": last_backup.get("type", ""),
                "last_backup_label": last_backup.get("label", ""),
                "failed_count": len(backups) - len(successful),
                "retention": get_retention_info(stanza),
                "wal": get_wal_status(stanza),
                "repos": get_multi_repo_info(stanza),
                # nezvyčajná veľkosť / trvanie (anomaly_logic): najnovšia záloha
                # pre Zabbix a hlavičku, všetky pre zvýraznenie v histórii
                "anomaly": anomaly_logic.latest(backups),
                "anomalies": anomaly_logic.detect(backups),
            }
            if not backups:
                entry["status"] = "NO_BACKUPS"
            elif successful:
                last_success = successful[-1]
                ts = last_success["timestamp"]
                # Status musí odrážať NAJNOVŠÍ pokus o zálohu, nie len poslednú
                # úspešnú — inak by stanza so zlyhanou poslednou zálohou svietila
                # zelená "OK" a zlyhanie by bolo neviditeľné.
                entry.update({
                    "status": "ERROR" if newest_failed else "OK",
                    "last_success_timestamp": ts["stop"],
                    "type": last_success["type"],
                    "size": last_success["info"]["delta"],
                    "duration": format_duration(ts["stop"] - ts["start"]),
                })
            else:
                entry["last_backup_failed"] = True
            # Stavový kód stanzy z pgbackrest info (1 missing stanza path, 3
            # missing stanza data, 4/5 rozdiel medzi repozitármi, 99 iné …).
            # Predtým sa ignoroval — stanza so starými zálohami svietila OK.
            st = stanza.get("status") if isinstance(stanza.get("status"), dict) else {}
            entry["status_code"], entry["status_message"] = st.get("code", 0), st.get("message")
            if st.get("code", 0) not in (0, 2) and entry["status"] == "OK":
                entry["status"] = "ERROR"
            if entry["status"] != "OK":
                metrics["overall_status"] = "ERROR"
            metrics["stanzas"][name] = entry
    except (KeyError, TypeError, IndexError) as e:
        return {"overall_status": "ERROR", "stanzas": {}, "error": str(e)}
    return metrics
