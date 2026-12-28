"""JSON API pre frontend: stav stanz, zálohy, verify, check, logy, export."""
import csv
import io
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta

from apscheduler.triggers.cron import CronTrigger
from flask import Blueprint, Response, current_app, jsonify, request, session

import audit
import capacity
import data_backup
import expire_logic
import failures_logic
import ldap_health
import maintenance
import recovery_logic
import report_logic
import scheduler_ipc
import scheduler_runtime
import timeline_logic
import whatsnew
from auth import login_required, may_see_details
from common import BACKUP_TYPES, NOTE_MAX, UI_DATETIME_FMT, clean_note, is_valid_label, is_valid_stanza
from extensions import authorized, client_ip, limiter, user_rate_key
from http_utils import backup_repo_key, bad_stanza, json_body, stanza_arg
from log_logic import LOG_PATH, get_backup_status, get_last_expire, get_latest_logs
from monitoring_logic import (
    PGBACKREST_CONF,
    REPO_PATH,
    get_pgbr_info,
    get_retention_settings,
    get_stanza_ips,
    get_zabbix_metrics,
    is_stanza_busy,
    list_pgbackrest_processes,
    pgbackrest_binary_ok,
    read_conf_stanzas,
)
from scheduler_logic import (
    backup_interval_s,
    cron_to_trigger_kwargs,
    is_backup_stale,
    detect_stanza_env,
    load_schedules,
    load_verify_history,
    record_verify_result,
    scheduler,
    spawn_backup,
    verify_logpath,
)
from storage_logic import get_disk_usage
from version import VERSION_INFO
from version_check import load_version_health

bp = Blueprint('api', __name__)


def _health_payload():
    """Kontroly pre /api/health a box System Health: pgbackrest, repozitár,
    logy, plánovač (heartbeat), záloha data/, AD.
    """
    checks = {
        'pgbackrest': 'ok' if pgbackrest_binary_ok() else 'error',
        'repo_mount': 'ok' if os.path.isdir(REPO_PATH) else 'error',
        'repo_writable': 'ok' if os.access(REPO_PATH, os.W_OK) else 'read-only',
        'conf_readable': 'ok' if os.access(PGBACKREST_CONF, os.R_OK) else 'unreadable',
        'log_path': 'ok' if os.path.isdir(LOG_PATH) else 'error',
        # pgbackrest info — to je to, čo reálne robí celý dashboard. Samotná
        # prítomnosť binárky a adresára nestačí: ak je repo/konfig rozbitý,
        # dashboard nefunguje, ale health by inak hlásil 'ok'.
        'pgbackrest_info': 'ok' if get_pgbr_info() is not None else 'error',
    }
    disk = get_disk_usage()
    checks['disk_space'] = 'critical' if (isinstance(disk.get('percent'), (int, float)) and disk['percent'] >= 95) else 'ok'
    sch = scheduler_runtime.status()
    checks['scheduler'] = ('ok' if sch['alive'] else
                           f"nebeží ({sch['heartbeat_age_s']} s bez heartbeatu)" if sch['heartbeat_age_s'] else 'nebeží')
    age = data_backup.age_h(sch['state'])
    checks['data_backup'] = 'ok' if age is None or age < 48 else f'stará ({age:.0f} h)'
    ldap = ldap_health.status()
    if ldap:
        checks['ldap'] = ('ok' if ldap['ok'] or ldap['checked_age_s'] is None else (ldap['error'] or 'chyba')[:80])
        if ldap['ok'] and ldap['stale']:
            checks['ldap'] = 'kontrola nebeží'
    overall = 'ok' if all(v == 'ok' for v in checks.values()) else 'degraded'
    return {"status": overall, "checks": checks, "version": VERSION_INFO['version'],
            "package": VERSION_INFO['package']}


@bp.route('/api/health')
def health():
    """Bez prihlásenia len celkový stav; kontroly a verzia pre session alebo token."""
    h = _health_payload()
    return jsonify(h if may_see_details() else {'status': h['status']}), 200 if h['status'] == 'ok' else 503


@bp.route('/api/dashboard')
@login_required
def api_dashboard():
    """Všetko, čo prehľad potrebuje, jedným volaním. Predtým UI každých
    30 s volalo info, metrics, storage, health a orphans zvlášť (+ backup-status
    všetkých stanz) — za HAProxy sú všetci používatelia jedna IP a limit 200/min
    sa pri dvoch otvorených kartách minul rýchlo."""
    raw = get_pgbr_info()
    import routes_schedules  # noqa: PLC0415 -- routes_schedules importuje scheduler_runtime
    orphans = routes_schedules._find_orphan_schedules(raw)
    procs = list_pgbackrest_processes()
    return jsonify({
        'info': _info_slim(raw) if raw is not None else None,
        'metrics': _metrics_payload(),
        'storage': _storage_payload(raw),
        'health': _health_payload(),
        'orphans': orphans or [],
        'backup_status': {s: _status_with_verify(s, procs) for s in sorted(read_conf_stanzas())},
    })


def _metrics_payload():
    """Metriky stanz pre UI: stav z pgbackrest info doplnený o plány,
    zastaranosť, verify, version check a čas ďalšej zálohy.
    """
    m = get_zabbix_metrics()
    schedules = load_schedules()
    vh = load_verify_history()
    version_health = load_version_health()
    jobs = scheduler_runtime.next_runs()
    in_maintenance = maintenance.active()
    for name, data in m.get("stanzas", {}).items():
        data["version_check"] = version_health.get(name)
        data["maintenance"] = in_maintenance.get(name)
        stanza_scheds = [s for s in schedules if s.get('stanza') == name]
        data["has_schedule"] = bool(stanza_scheds)
        # Zastaraná záloha: status je OK (posledná nezlyhala), ale je stará —
        # plán sa nespúšťa, zálohy padajú pred zápisom do repa, …
        interval = backup_interval_s(schedules, name)
        data["expected_interval_s"] = interval
        # v údržbe sa plánované zálohy nespúšťajú — stará záloha je vtedy očakávaná
        data["stale"] = (data.get("status") == "OK" and not data.get("backup_running") and not data["maintenance"]
                         and is_backup_stale(data.get("last_success_timestamp"), interval))
        vinfo = vh.get(name) or {}
        data["last_verify_ts"] = vinfo.get("last_verify_ts")
        data["last_verify_ok"] = vinfo.get("last_verify_ok")
        # Najdi casovo NAJBLIZSI job (nie prvy v zozname)
        next_time = next_type = None
        for sch in stanza_scheds:
            nr = (jobs.get(sch['id']) or {}).get('next_run')
            if nr and (next_time is None or nr < next_time):
                next_time, next_type = nr, sch['type']
        if next_time:
            data["next_run"] = datetime.fromtimestamp(next_time).strftime(UI_DATETIME_FMT)
            data["next_type"] = next_type
            data["next_run_ts"] = next_time
        else:
            data["next_run"] = "Zastavené" if stanza_scheds else "Nenastavené"
            data["next_type"] = ""
            data["next_run_ts"] = None
    sch = scheduler_runtime.status()
    m['scheduler'] = {k: sch[k] for k in ('alive', 'mode', 'heartbeat_age_s', 'pending_restart', 'queue')}
    m['stanza_ips'] = get_stanza_ips()
    # Env tag (prod/test/devl/qa/ta) z nazvu stanzy (common.detect_stanza_env)
    m['stanza_envs'] = {name: detect_stanza_env(name) for name in m.get('stanzas', {})}
    return m


@bp.route('/api/metrics')
@login_required
def api_metrics():
    return jsonify(_metrics_payload())


@bp.route('/api/cron-preview', methods=['POST'])
@login_required
def cron_preview():
    """Najbližších 5 spustení cron výrazu (rovnaký preklad ako pri uložení plánu)."""
    cron = str(json_body().get('cron', '')).strip()
    try:
        # Rovnaky preklad ako pri ukladani planu -> nahlad = realne spustenia
        trigger = CronTrigger(**cron_to_trigger_kwargs(cron))
    except ValueError as e:
        return jsonify({"status": "ERROR", "message": str(e)})
    next_runs = []
    curr = datetime.now()
    for _ in range(5):
        curr = trigger.get_next_fire_time(None, curr)
        if not curr:
            break
        next_runs.append(curr.strftime(UI_DATETIME_FMT))
        curr = curr + timedelta(seconds=1)
    return jsonify({"status": "OK", "next_runs": next_runs})


def _calc_compression(b):
    """Vypočíta pomer kompresie (ratio) a úsporu miesta (saved_pct)."""
    if not isinstance(b, dict):
        return None, None
    info = b.get("info")
    if not isinstance(info, dict):
        return None, None
    repo = info.get("repository")
    if not isinstance(repo, dict):
        return None, None
    orig = info.get("delta") or info.get("size") or 0
    comp = repo.get("delta") or repo.get("size") or 0
    try:
        if orig > 0 and comp > 0 and orig >= comp:
            ratio = round(orig / comp, 1)
            saved_pct = round((1 - comp / orig) * 100)
            return ratio, saved_pct
    except (TypeError, ZeroDivisionError):
        pass
    return None, None


def _info_slim(raw):
    """Zálohy stanz pre UI (bez manifestov a WAL detailov). None = zlý formát."""
    try:
        out = []
        for stanza in raw:
            st_backups = []
            for b in stanza.get("backup", []):
                ratio, saved_pct = _calc_compression(b)
                st_backups.append({
                    "label":      b["label"],
                    "type":       b["type"],
                    "timestamp":  b["timestamp"],
                    "info":       {"delta": b["info"]["delta"], "size": b["info"]["size"]},
                    "ratio":      ratio,
                    "saved_pct":  saved_pct,
                    "error":      b.get("error", False),
                    "repo":       backup_repo_key(b),
                    "annotation": b.get("annotation"),     # --annotation (poznámka k manuálnej zálohe)
                })
            out.append({
                "name":   stanza["name"],
                "status": stanza.get("status"),
                "repos":  stanza.get("repo", []),
                "backup": st_backups,
            })
        return out
    except (KeyError, TypeError):
        current_app.logger.exception("api/info: neocakavany format pgbackrest info")
        return None


@bp.route('/api/info')
@login_required
def get_info():
    """Zálohy všetkých stanz (zúžené, pre zoznam stanz a históriu)."""
    raw = get_pgbr_info()
    if raw is None:
        return jsonify({"error": "pgBackRest info zlyhalo"}), 500
    slim = _info_slim(raw)
    if slim is None:
        return jsonify({"error": "neočakávaný formát pgBackRest info"}), 500
    return jsonify(slim)


def _storage_payload(raw):
    """Disk repozitára v GB + odhad dní do zaplnenia (trend z capacity)."""
    disk = get_disk_usage()
    if 'error' not in disk:
        # trend z histórie kapacity (capacity.jsonl); kým nie je, delta záloh za 7 dní
        days = capacity.days_left()
        disk['days_until_full'] = round(days) if days is not None else None
    return disk


@bp.route('/api/storage')
@login_required
def api_storage():
    return jsonify(_storage_payload(get_pgbr_info()))


@bp.route('/api/capacity')
@login_required
def api_capacity():
    """História zaplnenia repozitára, odhad a veľkosť stanz. ?days=7|30|90|365"""
    try:
        days = max(1, min(400, int(request.args.get('days', 30))))
    except ValueError:
        days = 30
    return jsonify(capacity.report(days))


@bp.route('/api/whatsnew')
@login_required
def api_whatsnew():
    """Záznam changelogu nasadenej verzie (banner „Čo je nové“); {} keď nie je."""
    return jsonify(whatsnew.current() or {})


def _report_days():
    try:
        return max(7, min(90, int(request.args.get('days', 30))))
    except ValueError:
        return 30


@bp.route('/api/report')
@login_required
def api_report():
    """SLA report za ?days= (7–90): pokrytie dní, medzery, zlyhania, verify."""
    return jsonify(report_logic.build(_report_days()))


@bp.route('/api/report.csv')
@login_required
def report_csv():
    """Ten istý report ako CSV na stiahnutie (export sa zapisuje do auditu)."""
    days = _report_days()
    rep = report_logic.build(days)
    return Response(report_logic.to_csv(rep), mimetype='text/csv',
                    headers={"Content-Disposition": f"attachment; filename=pgbackrest_sla_{rep['to']}_{days}d.csv"})


@bp.route('/api/recovery')
@login_required
def api_recovery():
    """Okno obnovy (PITR) stanzy: súvislé úseky WAL, diery, od ktorej zálohy sa dá obnoviť."""
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza()
    data = recovery_logic.get(stanza)
    if data is None:
        return jsonify({"error": "stanza nie je v pgbackrest info"}), 404
    # interné polia (_segs s tuple kľúčmi, _keys …) sú v cache pre /api/recovery/evaluate,
    # do JSON nepatria — jsonify na nich padal s 500
    return jsonify({k: v for k, v in data.items() if not k.startswith('_')})


@bp.route('/api/recovery/evaluate')
@login_required
def api_recovery_evaluate():
    """Prepočet obnovy na cieľový čas (PITR): základná záloha, WAL segmenty, RTO a bezpečný príkaz."""
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza()
    target_raw = request.args.get('target')
    if not target_raw:
        return jsonify({"valid": False, "reason": "Chýba parameter target", "code": "MISSING_TARGET"}), 400
    action = request.args.get('action', 'pause')
    delta = request.args.get('delta', '1') not in ('0', 'false', 'False')
    result = recovery_logic.evaluate_target_for_stanza(stanza, target_raw, target_action=action, delta=delta)
    if result.get('code') == 'STANZA_NOT_FOUND':
        return jsonify({"error": "stanza nie je v pgbackrest info"}), 404
    if result.get('code') in ('INVALID_TIMESTAMP', 'MISSING_TARGET'):
        return jsonify(result), 400
    return jsonify(result)



@bp.route('/api/failures')
@login_required
def api_failures():
    """Zlyhané behy stanzy z auditu s vysvetlením kódu a výťahom z logu (?days= 1–90)."""
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza()
    try:
        days = max(1, min(90, int(request.args.get('days', 30))))
    except ValueError:
        days = 30
    return jsonify({'stanza': stanza, 'days': days, 'runs': failures_logic.get(stanza, days)})


@bp.route('/api/timeline')
@login_required
def api_timeline():
    """Heatmapa: pre každú stanzu a deň počty záloh a zlyhaných behov (timeline_logic)."""
    try:
        days = max(7, min(90, int(request.args.get('days', 30))))
    except ValueError:
        days = 30
    return jsonify(timeline_logic.get(days))


@bp.route('/api/logs')
@login_required
def api_logs():
    """Posledné riadky backup alebo verify logu stanzy (?lines= najviac 2000)."""
    stanza = request.args.get('stanza')
    if stanza and not is_valid_stanza(stanza):
        return bad_stanza()
    log_type = request.args.get('log_type', 'backup')
    if log_type not in ('backup', 'verify'):
        log_type = 'backup'
    try:
        lines = max(1, min(int(request.args.get('lines', 200)), 2000))
    except (ValueError, TypeError):
        lines = 200
    log_lines, total = get_latest_logs(stanza, lines, log_type=log_type)
    return jsonify({"lines": log_lines, "total": total, "returned": len(log_lines)})


def _status_with_verify(stanza, procs):
    """Stav zálohy z logu + či pre stanzu beží verify (podľa /proc)."""
    status = get_backup_status(stanza)
    # Doplníme info o bežiacom verify (pgbackrest verify nemá vlastný log
    # ktory by get_backup_status parsoval, takže to riešime cez /proc rovnako
    # ako server stránka).
    verify_proc = next((p for p in procs if p['stanza'] == stanza and p['command'] == 'verify'), None)
    status['verify_running'] = verify_proc is not None
    status['verify_age_s'] = verify_proc['age_s'] if verify_proc else None
    return status


@bp.route('/api/backup-status')
@login_required
def api_backup_status():
    """Priebeh zálohy jednej stanzy (detail, polling 5–15 s)."""
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza()
    return jsonify(_status_with_verify(stanza, list_pgbackrest_processes()))


@bp.route('/api/backup-status/all')
@login_required
def api_backup_status_all():
    """Stav všetkých stanz jedným volaním (štítky v zozname stanz). Predtým UI
    volalo /api/backup-status pre každú stanzu zvlášť — pri 100 stanzách
    a bežiacej zálohe ~20 požiadaviek/s a /proc prechádzaný 100x."""
    procs = list_pgbackrest_processes()
    return jsonify({s: _status_with_verify(s, procs) for s in sorted(read_conf_stanzas())})


@bp.route('/api/expire-preview')
@limiter.limit('6 per minute', key_func=user_rate_key, deduct_when=authorized)
@limiter.limit('60 per minute', key_func=client_ip)   # strop aj pre neprihlásené (401)
@login_required
def api_expire_preview():
    """Čo by expire zmazal (pgbackrest expire --dry-run), voliteľne pri inej ?retention_full=1–50."""
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza()
    raw = request.args.get('retention_full') or ''
    if raw and not (raw.isdigit() and 1 <= int(raw) <= 50):
        return jsonify({"error": "retention_full musí byť 1–50"}), 400
    # dry-run drží zámok stanzy ako bežný expire — nekolidovať so zálohou/verify
    if is_stanza_busy(stanza):
        return jsonify({"error": "Pre stanzu práve beží pgBackRest proces — skús o chvíľu."}), 409
    return jsonify(expire_logic.preview(stanza, int(raw) if raw else None))


@bp.route('/api/retention')
@login_required
def api_retention():
    """Retencia stanzy: nastavenie z pgbackrest.conf, čo repo drží (najstaršia
    záloha = najskorší bod obnovy, rozsah WAL) a posledný expire z logu."""
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza()
    raw = next((s for s in get_pgbr_info() or [] if s.get('name') == stanza), None)
    backups = sorted((raw or {}).get('backup', []), key=lambda b: b.get('timestamp', {}).get('start', 0))
    fulls = [b for b in backups if b.get('type') == 'full']
    archive = ((raw or {}).get('archive') or [{}])[0]

    def brief(b):
        return {'label': b.get('label'), 'type': b.get('type'),
                'start': b.get('timestamp', {}).get('start'), 'stop': b.get('timestamp', {}).get('stop')} if b else None
    return jsonify({
        'settings':      get_retention_settings(stanza),
        'counts':        {t: sum(1 for b in backups if b.get('type') == t) for t in BACKUP_TYPES},
        'oldest_backup': brief(backups[0] if backups else None),
        'oldest_full':   brief(fulls[0] if fulls else None),
        'newest_backup': brief(backups[-1] if backups else None),
        'wal_min':       archive.get('min'),
        'wal_max':       archive.get('max'),
        'last_expire':   get_last_expire(stanza),
    })


# ---- Export CSV ----
@bp.route('/api/export/csv')
@login_required
def export_csv():
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza()
    raw = get_pgbr_info()
    if raw is None:
        return jsonify({"error": "pgBackRest info zlyhalo"}), 500
    stanza_data = next((s for s in raw if s.get("name") == stanza), None)
    if not stanza_data:
        return jsonify({"error": "stanza nenájdená"}), 404

    def fmt(ts):
        return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S') if ts else ""

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["label", "type", "start", "stop", "duration_s", "size_bytes", "delta_bytes", "repo", "error"])
    for b in stanza_data.get("backup", []):
        ts = b.get("timestamp", {})
        start, stop = ts.get("start", 0), ts.get("stop", 0)
        info = b.get("info", {})
        repo_key = backup_repo_key(b)
        writer.writerow([
            b.get("label"), b.get("type"), fmt(start), fmt(stop),
            stop - start if start and stop else "",
            info.get("size", ""), info.get("delta", ""),
            repo_key if repo_key is not None else "",
            "yes" if b.get("error") else "no",
        ])
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={"Content-Disposition": f"attachment; filename={stanza}_backups.csv"}
    )


@bp.route('/api/backup-detail')
@login_required
def backup_detail():
    """Detail konkretnej zalohy — pgbackrest info --stanza=X --set=LABEL"""
    stanza = stanza_arg(request.args.get('stanza'))
    label = request.args.get('label', '').strip()
    if not stanza:
        return bad_stanza()
    if not is_valid_label(label):
        return jsonify({"error": "neplatný label"}), 400
    try:
        res = subprocess.run(
            ['pgbackrest', f'--stanza={stanza}', f'--set={label}', 'info', '--output=json'],
            capture_output=True, text=True, timeout=30, check=False
        )
        if res.returncode != 0:
            current_app.logger.error("backup_detail rc=%s: %s", res.returncode, res.stderr.strip())
            return jsonify({"error": "pgbackrest info zlyhalo"}), 500
        data = json.loads(res.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        current_app.logger.exception("backup_detail error")
        return jsonify({"error": "Interná chyba servera"}), 500

    s = next((x for x in data if x.get('name') == stanza), None)
    backups = s.get('backup', []) if s else []
    if not backups:
        return jsonify({"error": "záloha nenájdená"}), 404
    b = backups[0]
    # PG verzia z db[] array - najdi zaznam kde id == database.id
    db_id = b.get("database", {}).get("id")
    db = next((d for d in s.get("db", []) if d.get("id") == db_id), {})
    ratio, saved_pct = _calc_compression(b)
    return jsonify({
        "label":      b.get("label"),
        "type":       b.get("type"),
        "timestamp":  b.get("timestamp"),
        "info":       b.get("info"),
        "compression": {"ratio": ratio, "saved_pct": saved_pct} if ratio else None,
        "error":      b.get("error", False),
        "reference":  b.get("reference", []),
        "prior":      b.get("prior"),
        "lsn":        b.get("lsn"),
        "backrest":   b.get("backrest"),
        "database_ref": b.get("database-ref", []),
        "pg_version": db.get("version"),
        # 19-ciferné číslo > 2^53 — ako JSON number ho JS zaokrúhli
        # (7412345678901234567 -> 7412345678901235000)
        "system_id":  str(db["system-id"]) if db.get("system-id") is not None else None,
        "cipher":     s.get("cipher", "none"),
        "archive": {
            "start": b.get("archive", {}).get("start"),
            "stop":  b.get("archive", {}).get("stop"),
        }
    })


# ---- Verify (beží na pozadí) ----
# Verify veľkého repa trvá minúty, čo prekročí timeout gunicornu aj reverznej
# proxy (synchrónny verify končil ako HTTP 504). Preto ho spúšťame na pozadí
# a frontend si ťahá stav cez /api/verify-status.
_verify_lock = threading.Lock()
_verify_jobs = {}   # stanza -> {"proc": Popen, "started": float, "recorded": bool}
_queued_verify = {}  # stanza -> čas odoslania do fronty (plánuje služba)


def _queued_verify_status(stanza, output):
    """Stav verify odoslaného službe: čaká vo fronte / beží / dobehol."""
    asked = _queued_verify[stanza]
    running = scheduler_ipc.pending('verify', stanza) or any(
        p['stanza'] == stanza and p['command'] == 'verify' for p in list_pgbackrest_processes(with_age=False))
    if running:
        return jsonify({"status": "RUNNING", "output": output, "elapsed_s": int(time.time() - asked)})
    h = load_verify_history().get(stanza) or {}
    if (h.get('timestamp') or 0) >= asked - 5:
        _queued_verify.pop(stanza, None)
        return jsonify({"status": h.get('status', 'ERROR'), "returncode": h.get('returncode'),
                        "output": output.strip() or f"Verify dokončený (kód {h.get('returncode')})."})
    if time.time() - asked < 30:     # služba si požiadavku ešte nevyzdvihla / proces štartuje
        return jsonify({"status": "RUNNING", "output": output, "elapsed_s": int(time.time() - asked)})
    _queued_verify.pop(stanza, None)
    return jsonify({"status": "IDLE", "output": output or "Verify sa nespustil — pozri log plánovača."})


@bp.route('/api/verify', methods=['POST'])
@limiter.limit('2 per minute', key_func=user_rate_key, deduct_when=authorized)
@limiter.limit('60 per minute', key_func=client_ip)   # strop aj pre neprihlásené (401)
@login_required
def run_verify():
    """Spustí verify na pozadí: v službe plánovača cez frontu, inak priamo
    vo webe; výsledok si UI ťahá z /api/verify-status.
    """
    stanza = stanza_arg(json_body().get('stanza'))
    if not stanza:
        return bad_stanza(as_output=True)
    if not scheduler.running:
        # plánuje samostatná služba — verify pobeží v nej (reštart webu ho nezabije)
        if is_stanza_busy(stanza) or scheduler_ipc.pending('verify', stanza):
            return jsonify({"status": "RUNNING", "output": "Pre túto stanzu už beží pgBackRest proces alebo čaká verify."})
        scheduler_ipc.enqueue('verify', stanza=stanza, user=session.get('user'))
        _queued_verify[stanza] = time.time()
        audit.note(queued=True)
        return jsonify({"status": "STARTED", "output": f'Verify pre "{stanza}" odoslaný plánovaču…'})
    with _verify_lock:
        job = _verify_jobs.get(stanza)
        if job and job["proc"].poll() is None:
            return jsonify({"status": "RUNNING", "output": "Verify pre túto stanzu už beží."})
        # Skontroluj aj scheduler-spustene procesy (cron verify, catch-up beh) —
        # _verify_jobs vidi len procesy spustene cez tento endpoint.
        if is_stanza_busy(stanza):
            return jsonify({"status": "RUNNING", "output": "Pre túto stanzu už beží iný pgBackRest proces (zrejme naplánovaný verify alebo záloha)."})
        try:
            with open(verify_logpath(stanza), 'w', encoding='utf-8') as logf:
                proc = subprocess.Popen(
                    ['pgbackrest', '--log-level-console=detail', f'--stanza={stanza}', 'verify'],
                    stdout=logf, stderr=subprocess.STDOUT
                )
        except OSError:
            current_app.logger.exception("verify start error")
            return jsonify({"status": "ERROR", "output": "Nepodarilo sa spustiť verify."}), 500
        _verify_jobs[stanza] = {"proc": proc, "started": time.time(), "recorded": False}
    return jsonify({"status": "STARTED", "output": f'Verify pre "{stanza}" spustený na pozadí…'})


@bp.route('/api/verify-status')
@login_required
def verify_status():
    """Stav verify spusteného z UI (RUNNING / OK / ERROR / IDLE) + jeho log."""
    stanza = stanza_arg(request.args.get('stanza'))
    if not stanza:
        return bad_stanza(as_output=True)
    output = ""
    try:
        with open(verify_logpath(stanza), encoding='utf-8', errors='replace') as f:
            output = f.read()
    except OSError:
        pass
    with _verify_lock:
        job = _verify_jobs.get(stanza)
        if not job and stanza in _queued_verify:
            return _queued_verify_status(stanza, output)
        if not job:
            return jsonify({"status": "IDLE", "output": output})
        rc = job["proc"].poll()
        if rc is None:
            return jsonify({"status": "RUNNING", "output": output,
                            "elapsed_s": int(time.time() - job["started"])})
        # dokončené — zaznamenaj do verify history (raz)
        if not job["recorded"]:
            record_verify_result(stanza, rc)
            job["recorded"] = True
    return jsonify({
        "status": "OK" if rc == 0 else "ERROR",
        "output": output.strip() or f"Verify dokončený (kód {rc}).",
        "returncode": rc,
    })


@bp.route('/api/backup', methods=['POST'])
@limiter.limit('5 per minute', key_func=user_rate_key, deduct_when=authorized)
@limiter.limit('60 per minute', key_func=client_ip)   # strop aj pre neprihlásené (401)
@login_required
def start_backup():
    """Manuálna záloha z UI: 409, ak pre stanzu už niečo beží; so službou
    plánovača ide do fronty (reštart webu ju nepreruší).
    """
    data = json_body()
    stanza = str(data.get('stanza', '')).strip()
    backup_type = str(data.get('type', '')).strip()
    if not stanza or not backup_type:
        return jsonify({"error": "chýba stanza alebo type"}), 400
    if backup_type not in BACKUP_TYPES:
        return jsonify({"error": f"neplatný typ: {backup_type}"}), 400
    if not is_valid_stanza(stanza):
        return bad_stanza()
    note = clean_note(data.get('note'))
    if note is False:
        return jsonify({"error": f"poznámka: najviac {NOTE_MAX} znakov, bez riadkov a riadiacich znakov"}), 400
    # Rovnaky guard ako plánované úlohy -- pgbackrest by druhy proces aj tak
    # odmietol na locku [050], takto dostane UI zrozumitelnu odpoved.
    if is_stanza_busy(stanza):
        return jsonify({"error": "Pre túto stanzu už beží iný pgBackRest proces."}), 409
    if not scheduler.running:
        # plánuje samostatná služba — záloha pobeží v nej (reštart webu ju nezabije)
        if scheduler_ipc.pending('backup', stanza):
            return jsonify({"error": "Záloha pre túto stanzu už čaká na spustenie."}), 409
        scheduler_ipc.enqueue('backup', stanza=stanza, type=backup_type, user=session.get('user'), note=note or None)
        audit.note(queued=True)
        return jsonify({"message": "OK", "queued": True})
    current_app.logger.info("[BACKUP] %s %s — manuálne z UI", stanza, backup_type)
    spawn_backup(stanza, backup_type, 'manual', user=session.get('user'), note=note or None)
    return jsonify({"message": "OK"})


@bp.route('/api/check', methods=['POST'])
@limiter.limit('5 per minute', key_func=user_rate_key, deduct_when=authorized)
@limiter.limit('60 per minute', key_func=client_ip)   # strop aj pre neprihlásené (401)
@login_required
def run_check():
    """`pgbackrest check` stanzy synchrónne (timeout 60 s) — výstup do modalu."""
    stanza = stanza_arg(json_body().get('stanza'))
    if not stanza:
        return bad_stanza(as_output=True)
    try:
        # pgBackRest píše konzolový výstup do stderr a pri default
        # log-level-console=warn by úspešný check nevypísal nič. Preto
        # --log-level-console=detail a spájame stdout+stderr.
        res = subprocess.run(
            ['pgbackrest', '--log-level-console=detail', f'--stanza={stanza}', 'check'],
            capture_output=True, text=True, timeout=60, check=False
        )
    except subprocess.TimeoutExpired:
        return jsonify({"status": "ERROR", "output": "Timeout po 60s"}), 500
    except OSError:
        current_app.logger.exception("check error")
        return jsonify({"status": "ERROR", "output": "Nepodarilo sa spustiť check."}), 500
    output = ((res.stdout or '') + (res.stderr or '')).strip()
    ok = res.returncode == 0
    audit.note(check='OK' if ok else f'ERROR (kód {res.returncode})')
    if not output:
        output = "Check prebehol úspešne." if ok else f"Check zlyhal (kód {res.returncode}), žiadny výstup."
    return jsonify({"status": "OK" if ok else "ERROR", "output": output})


@bp.route('/api/audit')
@login_required
def api_audit():
    """Audit log, najnovšie prvé. ?limit=&offset=&q=&action=&user=&result=&days="""
    try:
        limit = max(1, min(500, int(request.args.get('limit', 100))))
        offset = max(0, int(request.args.get('offset', 0)))
        days = float(request.args.get('days', 0) or 0)
    except ValueError:
        return jsonify({"error": "limit/offset/days musia byť čísla"}), 400
    entries, more = audit.query(limit, offset, {
        'q': request.args.get('q', '')[:100], 'action': request.args.get('action', '')[:50],
        'user': request.args.get('user', '')[:100], 'result': request.args.get('result', '')[:20],
        'actor': request.args.get('actor', '')[:10],
        'since': time.time() - days * 86400 if days > 0 else None})
    return jsonify({"entries": entries, "has_more": more, "offset": offset, "limit": limit})
