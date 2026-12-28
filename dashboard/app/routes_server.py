"""Stav backup servera (stránka Server): load, pamäť, disk, procesy, WAL."""
import os
import time
from datetime import datetime

from flask import Blueprint, jsonify

from auth import login_required
from common import UI_DATETIME_FMT
from monitoring_logic import find_active_backups, get_pgbr_info, last_archived_wal_ts, list_pgbackrest_processes
import scheduler_runtime
from scheduler_logic import detect_stanza_env
from storage_logic import get_disk_usage

bp = Blueprint('server', __name__)


def _read_loadavg():
    """Load average 1/5/15 min z /proc/loadavg doplnený o počet vCPU a % vyťaženie."""
    cores = max(1, os.cpu_count() or 1)
    try:
        with open('/proc/loadavg', encoding='utf-8') as f:
            parts = f.read().split()
        l1, l5, l15 = float(parts[0]), float(parts[1]), float(parts[2])
        return {
            "1m": l1, "5m": l5, "15m": l15,
            "cores": cores,
            "pct_1m": round((l1 / cores) * 100, 1),
            "pct_5m": round((l5 / cores) * 100, 1),
            "pct_15m": round((l15 / cores) * 100, 1),
        }
    except (OSError, ValueError, IndexError):
        return {"1m": None, "5m": None, "15m": None, "cores": cores, "pct_1m": None, "pct_5m": None, "pct_15m": None}


def _read_meminfo():
    """Pamäť servera z /proc/meminfo (MB a % využitia podľa MemAvailable)."""
    out = {"total_mb": None, "available_mb": None, "free_mb": None, "used_pct": None}
    try:
        info = {}
        with open('/proc/meminfo', encoding='utf-8') as f:
            for line in f:
                k, _, v = line.partition(':')
                v = v.split()
                if v:
                    info[k] = int(v[0])  # kB
    except (OSError, ValueError):
        return out
    total = info.get('MemTotal', 0)
    avail = info.get('MemAvailable', info.get('MemFree', 0))
    out["total_mb"] = round(total / 1024, 1)
    out["available_mb"] = round(avail / 1024, 1)
    out["free_mb"] = round(info.get('MemFree', 0) / 1024, 1)
    if total:
        out["used_pct"] = round((total - avail) / total * 100, 1)
    return out


def _spool_stats():
    """Stav spool adresára pre archive-async (ak je nakonfigurovaný)."""
    path = os.environ.get('PBR_SPOOL_PATH', '/var/spool/pgbackrest')
    out = {"path": path, "exists": os.path.isdir(path), "size_bytes": 0, "file_count": 0}
    if out["exists"]:
        for dirpath, _, filenames in os.walk(path):
            for fn in filenames:
                try:
                    out["size_bytes"] += os.path.getsize(os.path.join(dirpath, fn))
                    out["file_count"] += 1
                except OSError:
                    pass
    return out


_wal_lag_cache: dict = {}


def wal_archive_lag_per_stanza():
    """Vek posledného archivovaného WAL per stanza.
    Primárne mtime segmentu archive.max priamo v repozitári (source='repo').
    Záloha: čas, kedy dashboard zmenu archive.max *zaznamenal* (source=
    'observed') — ten po každom reštarte ukáže čerstvé OK, aj keď archivácia
    stojí, preto len keď súbor v repe nenájdeme."""
    out = {}
    now = int(time.time())
    for stanza_data in get_pgbr_info() or []:
        stanza = stanza_data.get('name')
        if not stanza:
            continue
        archive_list = stanza_data.get('archive', [])
        wal_max = archive_list[0].get('max') if archive_list else None
        last_push_ts, source = last_archived_wal_ts(stanza_data), 'repo'
        prev = _wal_lag_cache.get(stanza, {})
        if wal_max and wal_max != prev.get('wal_max'):
            _wal_lag_cache[stanza] = prev = {'wal_max': wal_max, 'last_push_ts': now}
        if last_push_ts is None:
            last_push_ts, source = prev.get('last_push_ts'), 'observed'
        age_s = max(0, now - last_push_ts) if last_push_ts else None
        out[stanza] = {'last_push_ts': last_push_ts, 'age_s': age_s,
                       'age_h': round(age_s / 3600, 2) if age_s is not None else None,
                       'wal_max': wal_max, 'source': source, 'env': detect_stanza_env(stanza)}
    return out


def _verify_jobs_overview():
    """Automatické verify joby (auto_verify_*) z APScheduleru pre server stránku."""
    out = []
    for job_id, j in sorted(scheduler_runtime.next_runs().items()):
        if not job_id.startswith('auto_verify_'):
            continue
        minute, hour = [*(j.get('cron') or '').split(), '?', '?'][:2]
        out.append({
            'stanza':   job_id.removeprefix('auto_verify_'),
            'job_id':   job_id,
            'next_run': datetime.fromtimestamp(j['next_run']).strftime(UI_DATETIME_FMT) if j.get('next_run') else None,
            'cron':     f"každú nedeľu o {hour}:{int(minute) if minute.isdigit() else 0:02d}",
        })
    return out


@bp.route('/api/server/health', methods=['GET'])
@login_required
def server_health():
    """Všetko pre stránku Server jedným volaním."""
    return jsonify({
        "timestamp":      int(time.time()),
        "loadavg":        _read_loadavg(),
        "memory":         _read_meminfo(),
        "disk":           get_disk_usage(),
        "wal_lag":        wal_archive_lag_per_stanza(),
        "processes":      list_pgbackrest_processes(),
        "active_backups": find_active_backups(),
        "spool":          _spool_stats(),
        "verify_jobs":    _verify_jobs_overview(),
    })
