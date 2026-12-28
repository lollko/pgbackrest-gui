"""Zabbix HTTP agent endpointy — autentifikácia tokenom, nie session."""
import os
import re
import time

from flask import Blueprint, jsonify

import capacity
import data_backup
import i18n
import ldap_health
import login_guard
import maintenance
import scheduler_runtime
from auth import zabbix_token_required
from monitoring_logic import REPO_PATH, get_pgbr_info, get_zabbix_metrics, last_archived_wal_ts, pgbackrest_binary_ok
from scheduler_logic import backup_interval_s, detect_stanza_env, is_backup_stale, load_schedules, load_verify_history
from storage_logic import get_disk_usage
from version import VERSION_INFO
from version_check import load_version_health, zabbix_fields

bp = Blueprint('zabbix', __name__)


def _last_of_type(backups, btype, now):
    """(ts, vek_s, velkost) poslednej uspesnej zalohy daneho typu."""
    ok = [b for b in backups if b.get("type") == btype and not b.get("error")]
    if not ok:
        return 0, None, 0
    ts = ok[-1]["timestamp"]["stop"]
    return ts, now - ts, ok[-1]["info"]["size"]


def _hours(seconds):
    return round(seconds / 3600, 2) if seconds else None


def _text(msg):
    """Hláška (aj viac spojených „; “) v jazyku odpovede; bez cookie platí UI_LANG."""
    return '; '.join(i18n.localize(m) for m in msg.split('; ')) if msg else None


def _parse_duration(s):
    """Konvertuje '2h 30m' alebo '45s' na sekundy."""
    if not s or s == "---":
        return 0
    return sum(int(val) * {"h": 3600, "m": 60, "s": 1}[unit]
               for val, unit in re.findall(r'(\d+)([hms])', s))


@bp.route('/api/zabbix')
@zabbix_token_required
def zabbix_metrics():
    """Flat JSON endpoint optimalizovany pre Zabbix HTTP agent + JSONPath."""
    now = int(time.time())
    verify_history = load_verify_history()
    out = {
        "timestamp": now,
        "app_version": VERSION_INFO['version'],
        "overall_status": "ERROR",
        "repo_disk_percent": None,
        "repo_disk_free_gb": None,
        "repo_disk_days_left": None,
        "pgbackrest_ok": 1 if pgbackrest_binary_ok() else 0,
        "repo_mount_ok": 1 if os.path.isdir(REPO_PATH) else 0,
        "stanzas": {}
    }

    # plánovač (samostatná služba alebo vo webe), záloha data/, AD prihlásenie
    sch = scheduler_runtime.status()
    ldap = ldap_health.status() or {}
    db = data_backup.last_run() if sch['running_here'] else (sch['state'].get('data_backup') or {})
    out.update({
        "scheduler_ok": 1 if sch['alive'] else 0,
        "scheduler_heartbeat_age_s": sch['heartbeat_age_s'],
        "scheduler_mode": sch['mode'],
        "scheduler_pending_restart": 1 if sch['pending_restart'] else 0,
        "data_backup_age_h": data_backup.age_h(sch['state']),
        "data_backup_ok": 0 if db.get('ok') is False else 1,
        "ldap_enabled": 1 if ldap else 0,
        "ldap_ok": (1 if ldap.get('ok') else 0) if ldap and ldap.get('checked_age_s') is not None else None,
        "ldap_error": _text(ldap.get('error')),
        "ldap_cert_days_left": ldap.get('cert_days_left'),
        "ldap_checked_age_s": ldap.get('checked_age_s'),
        # neúspešné / zablokované (429) prihlásenia za 5 min (v pamäti webu)
        **login_guard.counts(),
    })

    disk = get_disk_usage()
    if "error" not in disk:
        out["repo_disk_percent"] = disk.get("percent")
        out["repo_disk_free_gb"] = disk.get("free")
        # trend z capacity.jsonl; None = miesto neubúda / málo histórie
        days = capacity.days_left(now)
        out["repo_disk_days_left"] = round(days, 1) if days is not None else None

    m = get_zabbix_metrics()
    out["overall_status"] = m.get("overall_status", "ERROR")
    schedules = load_schedules()
    raw_info = get_pgbr_info() or []
    version_health = load_version_health()
    in_maintenance = maintenance.active(now)

    for name, d in m.get("stanzas", {}).items():
        ts_stop = d.get("last_success_timestamp", 0)
        age_s = now - ts_stop if ts_stop else None
        stanza_raw = next((s for s in raw_info if s.get("name") == name), {})
        backups = stanza_raw.get("backup", [])
        last_full_ts, last_full_age, last_full_size = _last_of_type(backups, "full", now)
        last_diff_ts, last_diff_age, last_diff_size = _last_of_type(backups, "diff", now)
        sched_types = {s.get("type") for s in schedules if s.get("stanza") == name}
        # RPO = vek poslednej zalohy v minutach (max strata dat)
        rpo_minutes = int(age_s / 60) if age_s else None
        counts = d.get("retention", {}).get("counts", {})
        vh = verify_history.get(name)
        interval = backup_interval_s(schedules, name)
        wal_ts = last_archived_wal_ts(stanza_raw) if stanza_raw else None

        out["stanzas"][name] = {
            "status":                   d.get("status", "ERROR"),
            "last_backup_ts":           ts_stop,
            "last_backup_age_s":        age_s,
            "last_backup_age_h":        _hours(age_s),
            "last_backup_size_b":       d.get("size", 0),
            "last_backup_type":         d.get("type", ""),
            "last_backup_duration_s":   _parse_duration(d.get("duration", "0s")),
            "backup_running":           1 if d.get("backup_running") else 0,
            "count_full":               counts.get("full", 0),
            "count_diff":               counts.get("diff", 0),
            "count_incr":               counts.get("incr", 0),
            "count_total":              d.get("retention", {}).get("total", 0),
            "wal_status":               d.get("wal", {}).get("status", "unknown"),
            "wal_max_segment":          d.get("wal", {}).get("max"),
            "last_full_ts":             last_full_ts,
            "last_full_age_s":          last_full_age,
            "last_full_age_h":          _hours(last_full_age),
            "last_full_size_b":         last_full_size,
            "last_diff_ts":             last_diff_ts,
            "last_diff_age_s":          last_diff_age,
            "last_diff_age_h":          _hours(last_diff_age),
            "last_diff_size_b":         last_diff_size,
            "failed_count":             d.get("failed_count", 0),
            "last_backup_failed":       1 if d.get("last_backup_failed") else 0,
            "has_full_schedule":        1 if "full" in sched_types else 0,
            # nezvyčajná najnovšia záloha (veľkosť / trvanie voči bežným) — anomaly_logic
            "backup_anomaly":           1 if d.get("anomaly") else 0,
            "backup_anomaly_text":      _text("; ".join((d.get("anomaly") or {}).get("reasons", []))),
            "has_diff_schedule":        1 if "diff" in sched_types else 0,
            "has_incr_schedule":        1 if "incr" in sched_types else 0,
            "rpo_minutes":              rpo_minutes,
            "rpo_hours":                round(rpo_minutes / 60, 2) if rpo_minutes else None,
            "env":                      detect_stanza_env(name),
            "verify_status":            vh.get("status", "NEVER") if vh else "NEVER",
            "verify_age_h":             round((now - vh["timestamp"]) / 3600, 2) if vh and vh.get("timestamp") else None,
            # status ostáva kompatibilný, stale je samostatný flag
            "expected_interval_h":      round(interval / 3600, 2) if interval else None,
            "stale":                    1 if (d.get("status") == "OK" and not d.get("backup_running")
                                              and name not in in_maintenance
                                              and is_backup_stale(ts_stop, interval, now)) else 0,
            "wal_last_archive_age_s":   now - wal_ts if wal_ts else None,
            # 1 = stanza v režime údržby — triggery stanzy v template vtedy mlčia
            "maintenance":              1 if name in in_maintenance else 0,
            "maintenance_until":        (in_maintenance.get(name) or {}).get('until'),
            # version check (pgbackrest check každých 5 min) — kľúče z pôvodného template
            **zabbix_fields(version_health.get(name), now),
        }
        out["stanzas"][name]["version_error"] = _text(out["stanzas"][name]["version_error"])

    return jsonify(out)


@bp.route('/api/zabbix/discovery')
@zabbix_token_required
def zabbix_discovery():
    """LLD endpoint pre Zabbix — vracia zoznam stanz vo formáte {#MACRO}.
    Zabbix HTTP agent + JSONPath: $.data[*].{#PBR_STANZA}"""
    info = get_pgbr_info()
    if info is None:
        return jsonify({"data": []}), 200
    data = []
    for stanza in info:
        name = stanza.get("name", "")
        repos = stanza.get("repos", stanza.get("repo", []))
        status = stanza.get("status")
        data.append({
            "{#PBR_STANZA}": name,
            "{#PBR_REPOS}":  ",".join(str(r.get("key", 1)) for r in repos if isinstance(r, dict)),
            "{#PBR_STATUS}": status.get("message", "unknown") if isinstance(status, dict) else str(status or "unknown"),
            "{#PBR_ENV}":    detect_stanza_env(name),
        })
    return jsonify({"data": data})
