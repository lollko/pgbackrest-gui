"""Beh plánovača — vo webe (gunicorn) alebo v samostatnej službe.

start(app, mode) rozbehne všetko, čo plánovač robí: plány zo schedules.json
+ auto plány, zmeškané zálohy, version check, zálohu data/, kontrolu AD,
frontu manuálnych požiadaviek z webu a heartbeat do scheduler_state.json.

Služba (mode='service') sa po nasadení novej verzie reštartuje sama, keď
práve nebeží žiadna jej pgbackrest úloha (systemd Restart=always ju spustí
s novým kódom) — deploy webu tak nemusí čakať na dobehnutie záloh.
"""
import logging
import os
import signal
import time
from datetime import datetime, timedelta

import audit
import capacity
import maintenance
import scheduler_ipc as ipc
from common import BACKUP_TYPES, clean_note, is_valid_stanza
from monitoring_logic import proc_stat
from scheduler_logic import (
    SCHEDULE_TYPES,
    _schedules_lock,
    add_cron_job,
    init_scheduler,
    load_schedules,
    run_verify_task,
    scheduler,
    spawn_backup,
    stanza_blockers,
)
from version import VERSION_INFO, _load as load_version_info

log = logging.getLogger('app')

# mode: 'embedded' | 'service' | None (tento proces neplánuje)
_rt = {'mode': None, 'started': None, 'pending_restart_since': None}
_file_jobs = {}              # id -> cron plánov prevzatých zo schedules.json


# ===== synchronizácia schedules.json -> APScheduler =====
def sync_jobs_from_file():
    """Plány pridané/zmazané/zmenené v schedules.json (webom) premietne do
    APScheduleru. Joby, ktoré nie sú zo súboru (auto_verify_*, retry_*,
    catchup_*, interné _*), nechá tak."""
    with _schedules_lock:
        wanted = {s['id']: s for s in load_schedules() if s.get('id') and s.get('type') in SCHEDULE_TYPES}
    changed = 0
    for job_id in list(_file_jobs):
        if job_id not in wanted:
            if scheduler.get_job(job_id):
                scheduler.remove_job(job_id)
            _file_jobs.pop(job_id)
            changed += 1
    for job_id, s in wanted.items():
        if _file_jobs.get(job_id) == s['cron'] and scheduler.get_job(job_id):
            continue
        try:
            if scheduler.get_job(job_id):
                scheduler.remove_job(job_id)
            add_cron_job(job_id, s['stanza'], s['type'], s['cron'])
            _file_jobs[job_id] = s['cron']
            changed += 1
        except Exception as e:  # noqa: BLE001 -- jeden zlý plán nesmie zastaviť ostatné
            log.warning("[SCHEDULER] plán %s sa nedá načítať: %s", job_id, e)
    if changed:
        log.info("[SCHEDULER] synchronizované plány zo schedules.json (%d zmien)", changed)
    return changed


# ===== stav pre web =====
def _job_entry(job):
    args = list(job.args or [])
    cron = None
    fields = {f.name: str(f) for f in getattr(job.trigger, 'fields', [])}
    if fields:
        cron = f"{fields.get('minute')} {fields.get('hour')} {fields.get('day')} {fields.get('month')} {fields.get('day_of_week')}"
    kind = 'verify' if job.func is run_verify_task else (args[1] if len(args) > 1 else None)
    return {'id': job.id, 'next_run': int(job.next_run_time.timestamp()) if job.next_run_time else None,
            'stanza': args[0] if args and isinstance(args[0], str) else None, 'type': kind, 'cron': cron}


def job_snapshot():
    return [_job_entry(j) for j in scheduler.get_jobs() if not j.id.startswith('_')]


def next_runs():
    """{job_id: {next_run (ts), stanza, type, cron}} — z bežiaceho plánovača
    v tomto procese, inak zo stavu, ktorý zapisuje služba."""
    jobs = job_snapshot() if scheduler.running else ipc.read_state().get('jobs', [])
    return {j['id']: j for j in jobs if isinstance(j, dict) and j.get('id')}


def status():
    """Stav plánovača pre web (/api/health, /api/metrics, /api/zabbix)."""
    here = scheduler.running
    state = ipc.read_state()
    age = 0 if here else ipc.state_age_s(state)
    return {'running_here': here, 'alive': here or ipc.scheduler_alive(state),
            'mode': _rt['mode'] if here else state.get('mode'), 'heartbeat_age_s': age,
            'version': VERSION_INFO.get('version') if here else state.get('version'),
            'pending_restart': bool(state.get('pending_restart')) if not here else _rt['pending_restart_since'] is not None,
            'queue': len(ipc.pending()), 'state': state}


def write_heartbeat():
    """Každých 15 s: synchronizácia plánov zo súboru, kontrola novej verzie
    a zápis stavu (heartbeat, ďalšie behy, fronta) pre web.
    """
    import data_backup  # noqa: PLC0415 -- cyklický import
    try:
        sync_jobs_from_file()
    except Exception:
        log.exception("[SCHEDULER] synchronizácia plánov zlyhala")
    _check_restart()
    ipc.write_state({
        'mode': _rt['mode'], 'started': _rt['started'], 'version': VERSION_INFO.get('version'),
        'package': VERSION_INFO.get('package'), 'jobs': job_snapshot(),
        'queue': len(ipc.pending()), 'pending_restart': _rt['pending_restart_since'] is not None,
        'pending_restart_since': _rt['pending_restart_since'], 'data_backup': data_backup.last_run(),
    })


# ===== fronta manuálnych požiadaviek z webu =====
def process_queue():
    for item in ipc.take_all():
        action, stanza = item.get('action'), str(item.get('stanza', ''))
        who = item.get('user') or '?'
        if not is_valid_stanza(stanza):
            log.error("[QUEUE] neplatná požiadavka %s", item)
            continue
        if action == 'backup':
            btype = item.get('type')
            if btype not in BACKUP_TYPES:
                log.error("[QUEUE] neplatný typ zálohy %r", btype)
                continue
            if stanza_blockers(stanza):
                log.warning("[QUEUE] %s %s (od %s) — pre stanzu už beží pgbackrest, nespúšťam", stanza, btype, who)
                continue
            log.info("[BACKUP] %s %s — manuálne z UI (%s)", stanza, btype, who)
            note = clean_note(item.get('note'))
            spawn_backup(stanza, btype, 'manual', user=item.get('user'), note=note or None)
        elif action == 'verify':
            log.info("[VERIFY] %s — manuálne z UI (%s)", stanza, who)
            scheduler.add_job(id=f'manual_verify_{stanza}', func=run_verify_task, args=[stanza],
                              kwargs={'manual': True, 'user': item.get('user')}, trigger='date',
                              run_date=datetime.now(), replace_existing=True)
        else:
            log.error("[QUEUE] neznáma akcia %r", action)


# ===== reštart služby po nasadení novej verzie =====
def own_pgbackrest_children():
    """PID bežiacich (nie zombie) pgbackrest procesov, ktoré spustil tento proces."""
    me, out = os.getpid(), []
    try:
        pids = [p for p in os.listdir('/proc') if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            rest = proc_stat(pid)
            if rest[0] == 'Z' or int(rest[1]) != me:
                continue
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                argv0 = f.read().split(b'\0')[0].decode(errors='replace')
        except (OSError, IndexError, ValueError):
            continue
        if os.path.basename(argv0) == 'pgbackrest':
            out.append(int(pid))
    return out


def _check_restart():
    """Služba: nová verzia nasadená (deploy/PACKAGE sa zmenil) -> reštart,
    keď nebeží žiadna vlastná pgbackrest úloha ani požiadavka vo fronte."""
    if _rt['mode'] != 'service':
        return
    current = load_version_info()
    if (current.get('package'), current.get('version')) == (VERSION_INFO.get('package'), VERSION_INFO.get('version')):
        _rt['pending_restart_since'] = None
        return
    if _rt['pending_restart_since'] is None:
        _rt['pending_restart_since'] = int(time.time())
        log.info("[SCHEDULER] nasadená v%s — reštartujem sa, keď nebude bežať záloha/verify", current.get('version'))
    busy = own_pgbackrest_children()
    if busy or ipc.pending():
        return
    log.warning("[SCHEDULER] reštart na v%s (nič nebeží)", current.get('version'))
    audit.system('scheduler.restart', from_version=VERSION_INFO.get('version'), to_version=current.get('version'),
                 waited_s=int(time.time() - _rt['pending_restart_since']))
    os.kill(os.getpid(), signal.SIGTERM)


# ===== štart =====
def start(app, mode):
    """Rozbehne plánovanie v tomto procese (volajúci drží zámok)."""
    import data_backup  # noqa: PLC0415
    import ldap_health  # noqa: PLC0415
    import version_check  # noqa: PLC0415
    _rt.update(mode=mode, started=int(time.time()))
    init_scheduler(app)
    if not scheduler.running:
        return False
    # plány zo súboru, ktoré init_scheduler zaregistroval, sleduje synchronizácia
    for s in load_schedules():
        if s.get('id') and scheduler.get_job(s['id']):
            _file_jobs[s['id']] = s.get('cron')
    version_check.register_job()
    data_backup.register_job()
    ldap_health.register_job()
    if os.environ.get('AUTO_SCHEDULE_NEW_STANZAS', '0').strip().lower() in ('1', 'true', 'yes'):
        import routes_schedules  # noqa: PLC0415
        scheduler.add_job(id='_auto_reconcile_schedules', func=routes_schedules.auto_reconcile_schedules,
                          trigger='interval', minutes=5, replace_existing=True)
        log.info("AUTO_SCHEDULE_NEW_STANZAS=1: auto-reconcile beží každých 5 min")
    scheduler.add_job(id='_queue', func=process_queue, trigger='interval', seconds=2,
                      replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(id='_heartbeat', func=write_heartbeat, trigger='interval', seconds=ipc.HEARTBEAT_S,
                      next_run_time=datetime.now() + timedelta(seconds=1),
                      replace_existing=True, coalesce=True, max_instances=1)
    capacity.register_job()
    maintenance.register_job()
    log.info("[SCHEDULER] plánovač beží (%s, v%s, pid %d)", mode, VERSION_INFO.get('version'), os.getpid())
    audit.system('scheduler.start', mode=mode, version=VERSION_INFO.get('version'), pid=os.getpid())
    return True
