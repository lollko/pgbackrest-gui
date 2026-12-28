"""Správa plánov (schedules.json): CRUD, auto-plány pre stanzy, sirotky."""
import itertools
import logging
import time
from datetime import datetime

from flask import Blueprint, jsonify, request, session

import audit
import maintenance
from auth import login_required
from common import BACKUP_TYPES, UI_DATETIME_FMT, is_valid_stanza
from http_utils import bad_stanza
from monitoring_logic import get_pgbr_info
import scheduler_runtime
from scheduler_logic import (
    _default_crons,
    _detect_stanza_type,
    _full_dow,
    add_schedule,
    load_schedules,
    remove_schedules,
)

log = logging.getLogger('app')
bp = Blueprint('schedules', __name__)


@bp.route('/api/schedules', methods=['GET', 'POST'])
@login_required
def manage_schedules():
    """GET = plány s časom ďalšieho behu; POST = nový plán (full/diff/incr).

    Vlastný plán nahradí automatický plán rovnakého typu.
    """
    if request.method == 'POST':
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "očakávam JSON objekt"}), 400
        stanza = str(data.get('stanza', '')).strip()
        backup_type = str(data.get('type', '')).strip()
        cron = str(data.get('cron', '')).strip()
        if not is_valid_stanza(stanza):
            return bad_stanza()
        if backup_type == 'verify':
            # zámerne pevný: týždenný automatický verify pre každú stanzu
            return jsonify({"error": "verify beží automaticky raz týždenne (nedeľa) a nedá sa plánovať"}), 400
        if backup_type not in BACKUP_TYPES:
            return jsonify({"error": f"neplatný typ úlohy: {backup_type}"}), 400
        try:
            entry = add_schedule(stanza, backup_type, cron)
        except Exception as e:  # noqa: BLE001 -- napr. APScheduler odmietne neplatný cron výraz
            return jsonify({"error": f"neplatný cron výraz: {e}"}), 400
        # Vlastný plán nahrádza automatický toho istého typu — auto_* sa pri
        # štarte nevytvorí, ale do reštartu by bežali oba (záloha 2x).
        if backup_type in BACKUP_TYPES:
            entry["replaced_auto"] = remove_schedules([f"auto_{backup_type}_{stanza}"]) > 0
        audit.note(id=entry["id"], replaced_auto=entry["replaced_auto"] or None)
        return jsonify(entry)
    schedules = load_schedules()
    jobs = scheduler_runtime.next_runs()
    for s in schedules:
        nr = (jobs.get(s.get('id')) or {}).get('next_run')
        s['next_run_ts'] = nr
        # nový plán, ktorý služba ešte nesynchronizovala (do 15 s)
        s['next_run_str'] = (datetime.fromtimestamp(nr).strftime(UI_DATETIME_FMT) if nr
                             else "čaká na plánovač" if s.get('id') not in jobs else "Zastavené")
    return jsonify(schedules)


@bp.route('/api/schedules/<job_id>', methods=['DELETE'])
@login_required
def delete_schedule(job_id):
    """Zmaže plán (aj z bežiaceho plánovača); do auditu ide, čo presne sa zmazalo."""
    old = next((s for s in load_schedules() if s.get('id') == job_id), None)
    if old:
        audit.note(stanza=old.get('stanza'), type=old.get('type'), cron=old.get('cron'))
    remove_schedules([job_id])
    return jsonify({"status": "deleted"})


# ===== Auto-planovanie stanz =====
_job_id_seq = itertools.count(1)


def _compute_default_plans(stanza, existing_schedules):
    """Pre danu stanzu vrati zoznam {type,cron} pre typy, ktore este nema.

    Rešpektuje prostredie stanzy (prod vs nonprod) a zjednotené default plány:
      - prod:    FULL 1× týždenne, DIFF každý deň okrem dňa full, INCR každé 2 h
      - nonprod: FULL 1× týždenne, DIFF každý deň okrem dňa full, bez INCR
    """
    have = {s.get('type') for s in existing_schedules if s.get('stanza') == stanza}
    previous_full = next(
        (s.get('cron') for s in existing_schedules if s.get('stanza') == stanza and s.get('type') == 'full'),
        None,
    )
    full_dow = _full_dow(stanza, previous_full)
    stype = _detect_stanza_type(stanza)
    crons = _default_crons(stanza, stype, full_dow)
    plans = []
    for t in BACKUP_TYPES:
        if t in have or t not in crons:
            continue
        plans.append({'type': t, 'cron': crons[t]})
    return plans


def _add_default_plans(stanza):
    """Prida default plany pre typy, ktore stanza este nema. Vracia pridane zaznamy."""
    added = []
    for p in _compute_default_plans(stanza, load_schedules()):
        try:
            # nanosec + counter -> unikatne aj pri rychlej slucke
            job_id = f"job_{stanza}_{time.time_ns()}_{next(_job_id_seq)}"
            added.append(add_schedule(stanza, p['type'], p['cron'], job_id=job_id))
        except Exception as e:  # noqa: BLE001
            log.warning("auto plan %s/%s (%s): %s", stanza, p['type'], p['cron'], e)
    return added


def _find_orphan_schedules(info=None):
    """Plány pre stanzy, ktoré už v pgbackrest info nie sú; None = info nedostupné."""
    info = info if info is not None else get_pgbr_info()
    if not info:
        return None  # info nedostupne -> nevieme co je sirotok
    live = {s.get('name') for s in info}
    return [s for s in load_schedules() if s.get('stanza') not in live]


def auto_reconcile_schedules():
    """Bezi periodicky ak AUTO_SCHEDULE_NEW_STANZAS=1.
       Pre stanzy bez planu prida default plany (podla prostredia) a vycisti sirotky."""
    info = get_pgbr_info()
    if not info:
        return
    scheduled = {s.get('stanza') for s in load_schedules()}
    for stanza in sorted({s.get('name') for s in info} - scheduled):
        if not is_valid_stanza(stanza):
            continue
        added = _add_default_plans(stanza)
        if added:
            stype = _detect_stanza_type(stanza)
            log.info("Auto-naplanovana nova stanza '%s' (%s): pridanych %d planov", stanza, stype, len(added))
            audit.system('schedule.auto', stanza=stanza, added=added, trigger='auto_reconcile')
    orphans = _find_orphan_schedules(info) or []
    if orphans:
        remove_schedules(o['id'] for o in orphans)
        for s in orphans:
            log.info("Auto-zmazany sirotok '%s' (stanza '%s')", s.get('id'), s.get('stanza'))
        audit.system('schedule.orphans_cleanup', removed=orphans, trigger='auto_reconcile')



@bp.route('/api/schedules/auto/<stanza>', methods=['POST'])
@login_required
def auto_schedule_stanza(stanza):
    """Manualne tlacitko: pre danu stanzu prida default plany pre typy, ktore zatial nema."""
    if not is_valid_stanza(stanza):
        return bad_stanza()
    info = get_pgbr_info()
    if info is None:
        return jsonify({"error": "pgBackRest info nedostupný"}), 503
    if not any(s.get('name') == stanza for s in info):
        return jsonify({"error": f"stanza '{stanza}' v pgBackRest neexistuje"}), 404
    plans_count = len(_compute_default_plans(stanza, load_schedules()))
    added = _add_default_plans(stanza)
    audit.note(added=added)
    return jsonify({"added": added, "skipped": plans_count - len(added)})


# ===== Režim údržby stanzy =====
@bp.route('/api/maintenance', methods=['GET'])
@login_required
def list_maintenance():
    """Stanzy, ktorým práve platí údržba."""
    return jsonify(maintenance.active())


@bp.route('/api/maintenance', methods=['POST'])
@login_required
def start_maintenance():
    """Zapne/predĺži údržbu: {stanza, hours | until (ts), reason}."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "očakávam JSON objekt"}), 400
    stanza = str(data.get('stanza', '')).strip()
    if not is_valid_stanza(stanza):
        return bad_stanza()
    try:
        until = float(data['until']) if data.get('until') else time.time() + float(data.get('hours', 0)) * 3600
        entry = maintenance.start(stanza, until, str(data.get('reason', '')), session.get('user', ''))
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e) if isinstance(e, ValueError) else "neplatný čas"}), 400
    audit.note(until=datetime.fromtimestamp(entry['until']).strftime(UI_DATETIME_FMT), reason=entry['reason'] or None)
    return jsonify(entry)


@bp.route('/api/maintenance/<stanza>', methods=['DELETE'])
@login_required
def stop_maintenance(stanza):
    """Ukončí údržbu stanzy pred termínom."""
    if not is_valid_stanza(stanza):
        return bad_stanza()
    old = maintenance.stop(stanza)
    if old is None:
        return jsonify({"error": "stanza nie je v údržbe"}), 404
    audit.note(reason=old.get('reason') or None)
    return jsonify({"status": "stopped"})


@bp.route('/api/schedules/orphans', methods=['GET'])
@login_required
def list_orphan_schedules():
    """Sirotky pre banner v prehľade."""
    orphans = _find_orphan_schedules()
    if orphans is None:
        return jsonify({"orphans": [], "error": "pgBackRest info nedostupný"}), 503
    return jsonify({"orphans": orphans})


@bp.route('/api/schedules/orphans/cleanup', methods=['POST'])
@login_required
def cleanup_orphan_schedules():
    """Zmaže všetky sirotky (nie keď je pgbackrest info nedostupné)."""
    orphans = _find_orphan_schedules()
    if orphans is None:
        return jsonify({"error": "pgBackRest info nedostupný — nemažeme aby sme náhodou nezmazali platné plány"}), 503
    orphan_ids = [o['id'] for o in orphans]
    audit.note(removed=orphans)
    remove_schedules(orphan_ids)
    return jsonify({"removed": len(orphan_ids), "ids": orphan_ids})
