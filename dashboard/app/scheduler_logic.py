"""Plánovanie záloh a verify: preklad cron výrazu, schedules.json, verify história,
úlohy, ktoré spúšťa plánovač (záloha, verify, opakovanie pri obsadenej stanze),
automatické plány a dobehnutie zmeškaných záloh po výpadku.

Kde plánovač beží (web alebo služba), rieši scheduler_runtime.py.
"""
import contextlib
import hashlib
import json
import logging
import os
import random
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from itertools import pairwise

from apscheduler.jobstores.base import JobLookupError
from apscheduler.triggers.cron import CronTrigger
from flask_apscheduler import APScheduler

from common import NONPROD_ENVS, SCHEDULE_TYPES, detect_stanza_env
from monitoring_logic import get_pgbr_info, list_pgbackrest_processes, read_conf_stanzas, stanza_blockers

# Rovnaký logger ako Flask app.logger (app.name == 'app') — level/handlery
# nastavuje app.py; print() predtym koncil len v stdout bez urovne a casu.
log = logging.getLogger('app')

scheduler = APScheduler()
# Defaulty = produkčné cesty (systemd). Na serveri ich aj tak nastavuje
# /etc/pgbrdashboard/environment; verify log nikdy nie do zdieľaného /tmp
# (predvídateľné meno = symlink útok iného lokálneho používateľa).
SCHEDULE_FILE = os.environ.get('SCHEDULE_FILE', '/opt/pgbrdashboard/data/schedules.json')
VERIFY_HISTORY_FILE = os.environ.get('VERIFY_HISTORY_FILE', '/opt/pgbrdashboard/data/verify_history.json')
VERIFY_DIR = os.environ.get('PBR_VERIFY_DIR', '/opt/pgbrdashboard/logs/verify')

# Jeden zamok pre schedules.json a jeden pre verify_history.json -- zapisuju
# do nich HTTP thready (gthread) aj APScheduler thready naraz.
_schedules_lock = threading.RLock()
_verify_history_lock = threading.Lock()


# ===== Cron vyraz -> APScheduler =====
# UI (a schedules.json) pouziva klasicky cron: den v tyzdni 0/7 = nedela,
# 1 = pondelok ... 6 = sobota. APScheduler CronTrigger ma ale 0 = pondelok,
# takze predtym sablona "kazdu nedelu" (0 2 * * 0) realne bezala v PONDELOK
# a "pracovny den" (1-5) v utorok-sobotu. Den v tyzdni preto prekladame na
# nazvy dni (sun, mon, ...), ktore APScheduler chape jednoznacne.
_DOW_NAMES = ('sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat')


def _dow_num(token):
    """Jeden deň v týždni (číslo 0–7 alebo mon/tue…) -> 0–7 (0 aj 7 = nedeľa)."""
    token = token.strip().lower()
    if token.isdigit():
        n = int(token)
        if 0 <= n <= 7:
            return n
    elif token[:3] in _DOW_NAMES:
        return _DOW_NAMES.index(token[:3])
    raise ValueError(f"neplatný deň v týždni: {token!r}")


def cron_dow_to_aps(expr):
    """Preklad pola 'den v tyzdni' z cron notacie do APScheduler (nazvy dni)."""
    expr = expr.strip().lower()
    if expr in ('*', '?'):
        return '*'
    days = set()
    for part in expr.split(','):
        item, _, step_s = part.partition('/')
        step = int(step_s) if step_s else 1
        if step < 1:
            raise ValueError("krok musí byť >= 1")
        if item == '*':
            lo, hi = 0, 6
        elif '-' in item:
            a, b = item.split('-', 1)
            lo, hi = _dow_num(a), _dow_num(b)
        else:
            lo = _dow_num(item)
            # "5/2" = od piatku po koniec tyzdna (7 = nedela), ako v cron
            hi = 7 if step > 1 else lo
        if lo > hi:
            raise ValueError(f"neplatný rozsah dní: {item!r}")
        days.update(d % 7 for d in range(lo, hi + 1, step))
    return ','.join(_DOW_NAMES[d] for d in sorted(days))


def cron_to_trigger_kwargs(cron):
    """'min hod den mesiac den_v_tyzdni' -> kwargs pre APScheduler cron trigger."""
    cp = (cron or '').split()
    if len(cp) != 5:
        raise ValueError("cron musí mať presne 5 častí")
    return {'minute': cp[0], 'hour': cp[1], 'day': cp[2], 'month': cp[3],
            'day_of_week': cron_dow_to_aps(cp[4])}


def _task_for(stanza, job_type):
    """(funkcia, argumenty) jobu pre typ plánu."""
    if job_type == 'verify':
        return run_verify_task, [stanza]
    return run_backup_task, [stanza, job_type]


def add_cron_job(job_id, stanza, job_type, cron):
    """Zaregistruje cron job v APScheduleri. Vyhodi ValueError pri zlom vstupe.
    misfire_grace_time: default APScheduleru je 1 s — keď job o chvíľu
    mešká (zaneprázdnený thread pool), beh sa potichu zahodil; coalesce:
    viac zmeškaných behov = jeden."""
    if job_type not in SCHEDULE_TYPES:
        raise ValueError(f"neplatný typ úlohy: {job_type}")
    func, args = _task_for(stanza, job_type)
    scheduler.add_job(id=job_id, func=func, args=args, trigger='cron',
                      misfire_grace_time=900, coalesce=True,
                      **cron_to_trigger_kwargs(cron))


# ===== JSON súbory s dátami (data/) =====
def _load_json(path, expected_type):
    """Načíta JSON; chýbajúci súbor = prázdna hodnota. Poškodený súbor sa
    odloží ako <path>.corrupt-<čas> — predtým sa ticho vrátilo [] a najbližší
    zápis tak natrvalo zmazal všetky manuálne plány."""
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
    except FileNotFoundError:
        return expected_type()
    except OSError as e:
        log.error("[DATA] %s sa nedá čítať: %s", path, e)
        return expected_type()
    except ValueError as e:
        backup = f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
        with contextlib.suppress(OSError):
            os.replace(path, backup)
        log.error("[DATA] %s je poškodený (%s) — odložený ako %s", path, e, backup)
        return expected_type()
    return d if isinstance(d, expected_type) else expected_type()


def _write_json_atomic(path, data, indent=None):
    """Zápis cez dočasný súbor + os.replace — pád procesu uprostred zápisu
    (reštart pri deployi, plný disk) nenechá napoly zapísaný JSON."""
    directory = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(directory, f".{os.path.basename(path)}.{os.getpid()}.tmp")

    def write_in_place():
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=indent)

    try:
        f = open(tmp, 'w', encoding='utf-8')  # noqa: SIM115 -- zatvára sa nižšie
    except OSError:
        # Adresár nie je zapisovateľný (zapisovateľný je len samotný súbor)
        write_in_place()
        return
    try:
        with f:
            json.dump(data, f, indent=indent)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        # napr. plný disk — pôvodný súbor ostáva nedotknutý
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    with contextlib.suppress(OSError):
        shutil.copymode(path, tmp)
    try:
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        # Súbor bind-mountnutý samostatne (napr. starý Docker) — os.replace
        # zlyhá (EBUSY); zostáva priamy zápis.
        write_in_place()


# ===== schedules.json =====
def load_schedules():
    """Načíta naplánované úlohy zo súboru."""
    return _load_json(SCHEDULE_FILE, list)


def save_schedules(schedules):
    """Uloží zoznam úloh do súboru."""
    with _schedules_lock:
        _write_json_atomic(SCHEDULE_FILE, schedules)


def add_schedule(stanza, job_type, cron, job_id=None):
    """Prida plan do APScheduleru aj schedules.json. Vracia novy zaznam,
    pri zlom vstupe vyhodi ValueError (alebo chybu z APScheduleru)."""
    # time_ns: dva plany pridane v tej istej sekunde (predtym int(time.time()))
    # dostali rovnake ID a druhy spadol na ConflictingIdError.
    job_id = job_id or f"job_{stanza}_{time.time_ns()}"
    with _schedules_lock:
        if scheduler.running:
            add_cron_job(job_id, stanza, job_type, cron)
        else:
            # plánuje samostatná služba — job pridá pri synchronizácii so
            # schedules.json (do 15 s); tu len overiť, že cron je platný
            if job_type not in SCHEDULE_TYPES:
                raise ValueError(f"neplatný typ úlohy: {job_type}")
            CronTrigger(**cron_to_trigger_kwargs(cron))
        entry = {"id": job_id, "stanza": stanza, "type": job_type, "cron": cron}
        schedules = load_schedules()
        schedules.append(entry)
        save_schedules(schedules)
    return entry


def remove_schedules(job_ids):
    """Odstrani plany zo schedules.json aj zo schedulera. Vracia pocet odstranenych."""
    job_ids = set(job_ids)
    with _schedules_lock:
        schedules = load_schedules()
        keep = [s for s in schedules if s.get('id') not in job_ids]
        save_schedules(keep)
    for job_id in job_ids if scheduler.running else ():
        # get_job + remove_job by mali okno pre suzbeh (2 taby, auto-reconcile)
        with contextlib.suppress(JobLookupError):
            scheduler.remove_job(job_id)
    return len(schedules) - len(keep)


# ===== Verify história + logy =====
def verify_logpath(stanza):
    os.makedirs(VERIFY_DIR, exist_ok=True)
    return os.path.join(VERIFY_DIR, f'pbr-verify-{stanza}.log')


def load_verify_history():
    return _load_json(VERIFY_HISTORY_FILE, dict)


def record_verify_result(stanza, returncode):
    """Zapíše výsledok verify do verify_history.json.
    Zapisuje OBA formaty kluciov — last_verify_* cita /api/metrics (UI),
    timestamp/status cita /api/zabbix — pre manualny aj plánovaný verify.
    Predtym mal plánovaný verify vlastnu kopiu tohto kodu s lokalnym
    threading.Lock() (novy pri kazdom volani = nic nechranil), takze sucasne
    dobehnutie dvoch verify mohlo prepisat zaznam toho druheho."""
    rc = int(returncode)
    ts = int(time.time())
    with _verify_history_lock:
        h = load_verify_history()
        h[stanza] = {
            "timestamp":      ts,
            "status":         "OK" if rc == 0 else "ERROR",
            "returncode":     rc,
            "last_verify_ts": ts,
            "last_verify_rc": rc,
            "last_verify_ok": rc == 0,
        }
        try:
            _write_json_atomic(VERIFY_HISTORY_FILE, h, indent=2)
        except OSError as e:
            log.error("[VERIFY] zapis verify history zlyhal: %s", e)


# ===== Úlohy spúšťané schedulerom =====
BACKUP_RETRIES = 3
BACKUP_RETRY_DELAY = timedelta(minutes=10)
# Náhodný posun opakovania (s): 10/15 min sú násobky 5-min intervalových jobov
# (version check) — bez posunu sa všetky pokusy trafia do tej istej fázy.
RETRY_JITTER_S = 120


def _retry_at(delay):
    """Čas opakovania: delay + náhodný posun 0–RETRY_JITTER_S s."""
    return datetime.now() + delay + timedelta(seconds=random.randint(0, RETRY_JITTER_S))  # noqa: S311 -- rozptyl času, nie kryptografia


# Najviac N plánovaných záloh naraz na celom backup serveri (fully a diffy
# rôznych stanz v tú istú noc inak bežali všetky súčasne). Nad limit čaká
# vo fronte po 10 min: full/diff najviac 3 h, incr 1 h 50 min (potom príde
# ďalší plánovaný). Manuálne zálohy z UI limit neobmedzuje.
BACKUP_MAX_PARALLEL = int(os.environ.get('PBR_BACKUP_PARALLEL', '3'))
BACKUP_QUEUE_RETRIES = 18
INCR_QUEUE_RETRIES = 10    # 10 × (10 min + 0–2 min) ≤ 2 h — nezrazí sa s ďalším plánovaným incr
_backup_start_lock = threading.Lock()
_spawned = {}          # stanza -> (Popen, typ) zálohy spustenej týmto procesom
LOCK_ERROR_RC = 50     # pgbackrest LockAcquireError — stanzu práve drží iný pgbackrest proces
# trigger v audite: plan = cron plán, catchup = zmeškaná po výpadku,
# retry = opakovanie (stanza bola obsadená), manual = z UI
TRIGGERS = ('plan', 'catchup', 'retry', 'manual')


def spawn_backup(stanza, backup_type, trigger='plan', user=None, note=None):
    """Spustí `pgbackrest backup` na pozadí a výsledok (kód, trvanie) zapíše
    do auditu, keď proces skončí. Predtým bol Popen „fire and forget“ —
    zlyhanú plánovanú zálohu (pgbackrest ju do info nezapíše) nebolo vidieť
    nikde okrem logu stanzy."""
    import audit  # noqa: PLC0415 -- audit importuje flask; plánovač ho potrebuje až tu
    started = time.time()
    args = ['pgbackrest', f'--stanza={stanza}', 'backup', f'--type={backup_type}']
    if note:
        # poznámka sa uloží k záloze v repozitári (pgbackrest info -> annotation)
        args += [f'--annotation=note={note}'] + ([f'--annotation=by={user}'] if user else [])
    proc = subprocess.Popen(args)

    def wait():
        """Vlákno: počká na koniec pgbackrest a zapíše výsledok do auditu a logu."""
        rc = proc.wait()
        audit.system('backup.finished', 'ok' if rc == 0 else 'error', stanza=stanza, type=backup_type,
                     trigger=trigger, by=user, rc=rc, started=int(started), note=note,
                     duration_s=int(time.time() - started))
        (log.info if rc == 0 else log.error)("[BACKUP] %s %s dokončená — rc=%s (%s)", stanza, backup_type, rc, trigger)
        # zámok stanzy držal iný pgbackrest (spustený mimo plánovača, z CLI…) —
        # plánovaný beh sa skúsi znova cez bežnú logiku (raz; retry už nie)
        if rc == LOCK_ERROR_RC and trigger in ('plan', 'catchup'):
            _schedule_backup_retry(stanza, backup_type, 0, 'stanzu držal iný pgbackrest proces [050]')
    _spawned[stanza] = (proc, backup_type)
    threading.Thread(target=wait, name=f'backup-wait-{stanza}', daemon=True).start()
    return proc


def running_backup_stanzas():
    """Stanzy, ktorým práve beží záloha: procesy z /proc + práve spustené
    týmto procesom (tie v /proc ešte nemusia byť — dva joby v tej istej minúte
    by inak obe videli voľný slot)."""
    return set(_own_running()) | {p['stanza'] for p in list_pgbackrest_processes(with_age=False)
                                  if p['command'] == 'backup' and p['stanza']}


def _own_running():
    """{stanza: typ} záloh spustených týmto procesom, ktoré ešte bežia
    (skončené sa zo _spawned zmažú)."""
    alive = {}
    for stanza, (proc, btype) in list(_spawned.items()):
        if proc.poll() is None:
            alive[stanza] = btype
        else:
            _spawned.pop(stanza, None)
    return alive


def _in_maintenance(stanza, what, backup_type, trigger):
    """Stanza v údržbe -> plánovaný beh sa preskočí (log + audit), True."""
    import audit  # noqa: PLC0415
    import maintenance  # noqa: PLC0415
    m = maintenance.get(stanza)
    if not m:
        return False
    until = datetime.fromtimestamp(m['until']).strftime('%d.%m. %H:%M')
    log.info("[%s] %s%s — v údržbe do %s, preskakujem", what, stanza, f' {backup_type}' if backup_type else '', until)
    audit.system(f'{what.lower()}.skipped', 'skipped', stanza=stanza, type=backup_type, trigger=trigger,
                 reason=f'údržba do {until}' + (f' ({m["reason"]})' if m.get('reason') else ''))
    return True


def _schedule_backup_retry(stanza, backup_type, attempt, why):
    """Plánovaný beh skúsi znova o BACKUP_RETRY_DELAY (retry_<typ>_<stanza>)."""
    run_at = _retry_at(BACKUP_RETRY_DELAY)
    try:
        scheduler.add_job(id=f'retry_{backup_type}_{stanza}', func=run_backup_task,
                          args=[stanza, backup_type, attempt + 1], kwargs={'trigger': 'retry'},
                          trigger='date', run_date=run_at, replace_existing=True)
        log.warning("[BACKUP] %s %s — %s, skúsim znova o %s", stanza, backup_type, why, run_at.strftime('%H:%M'))
    except Exception:  # chyba schedulera nesmie zhodiť job thread
        log.exception("[BACKUP] %s %s — nepodarilo sa naplánovať opakovanie", stanza, backup_type)


def run_backup_task(stanza, backup_type, attempt=0, trigger='plan'):
    """Spustí pgBackRest zálohu na pozadí (pgbackrest by súbežný proces aj tak
    odmietol na locku [050], takže kolíziu riešime skôr):
      - stanze beží záloha rovnakého alebo vyššieho typu → preskočí (bežiaca
        ju pokryje); incr sa vynechá bez záznamu v audite (je to bežné počas
        nočného full/diff), full/diff s auditom
      - stanze beží nižší typ (incr počas plánovaného full/diff) → full/diff
        počká 10 min, najviac 3x — predtým sa vynechal, kým dobiehal incr
      - beží verify/expire/… → rovnako ako vyššie, 10 min, najviac 3x
      - na serveri beží BACKUP_MAX_PARALLEL záloh → čaká vo fronte po 10 min:
        full/diff najviac 3 h, incr najviac do ďalšieho behu (potom ticho vynechaný)"""
    if trigger != 'manual' and _in_maintenance(stanza, 'BACKUP', backup_type, trigger):
        return
    # Celé rozhodnutie pod zámkom: APScheduler púšťa joby v tej istej minúte
    # paralelne (incr a diff stanzy o 05:45) a pgbackrest proces sa v /proc
    # objaví až o chvíľu — obidva videli voľnú stanzu a druhý padol na [050].
    with _backup_start_lock:
        _run_backup_locked(stanza, backup_type, attempt, trigger)


def _run_backup_locked(stanza, backup_type, attempt, trigger):
    """Telo run_backup_task (volá sa pod _backup_start_lock)."""
    import audit  # noqa: PLC0415
    rank = _TYPE_RANK.get(backup_type, 0)
    blockers = stanza_blockers(stanza)
    own = _own_running().get(stanza)
    if own and not any(p['command'] == 'backup' for p in blockers):
        blockers = [*blockers, {'command': 'backup', 'stanza': stanza, 'type': own}]
    running = [p for p in blockers if p['command'] == 'backup']
    if running:
        # bez --type je to incr (default pgbackrest)
        running_rank = min(_TYPE_RANK.get(p.get('type') or 'incr', 2) for p in running)
        if backup_type == 'incr':
            log.info("[BACKUP] %s incr — už beží iná záloha, vynechávam", stanza)
            return
        if running_rank <= rank:
            log.info("[BACKUP] %s %s — už beží iná záloha, preskakujem", stanza, backup_type)
            audit.system('backup.skipped', 'skipped', stanza=stanza, type=backup_type, trigger=trigger,
                         reason='už beží iná záloha')
            return
    if blockers:
        what = ', '.join(sorted({f"{p['command']} {p.get('type') or ''}".strip() for p in blockers}))
        if attempt >= BACKUP_RETRIES:
            log.error("[BACKUP] %s %s — stále beží %s, vzdávam po %d pokusoch",
                      stanza, backup_type, what, attempt + 1)
            audit.system('backup.skipped', 'error', stanza=stanza, type=backup_type, trigger=trigger,
                         reason=f'stále beží {what}, vzdané po {attempt + 1} pokusoch')
            return
        _schedule_backup_retry(stanza, backup_type, attempt, f'beží {what}')
        return
    if trigger == 'manual':
        log.info("[BACKUP] %s %s — spúšťam", stanza, backup_type)
        spawn_backup(stanza, backup_type, trigger)
        return
    busy = running_backup_stanzas() - {stanza}
    if len(busy) < BACKUP_MAX_PARALLEL:
        log.info("[BACKUP] %s %s — spúšťam", stanza, backup_type)
        spawn_backup(stanza, backup_type, trigger)
        return
    if backup_type == 'incr' and attempt >= INCR_QUEUE_RETRIES:
        log.info("[BACKUP] %s incr — stále beží %d záloh (limit %d), vynechávam do ďalšieho behu",
                 stanza, len(busy), BACKUP_MAX_PARALLEL)
        return
    if attempt >= BACKUP_QUEUE_RETRIES:
        log.error("[BACKUP] %s %s — limit súbežných záloh, vzdávam po %d pokusoch", stanza, backup_type, attempt + 1)
        audit.system('backup.skipped', 'error', stanza=stanza, type=backup_type, trigger=trigger,
                     reason=f'limit {BACKUP_MAX_PARALLEL} súbežných záloh, vzdané po {attempt + 1} pokusoch')
        return
    _schedule_backup_retry(stanza, backup_type, attempt,
                           f'beží {len(busy)} záloh (limit {BACKUP_MAX_PARALLEL}), čaká vo fronte')


# Verify číta celý repozitár — viac naraz zahltí disk (pri 100 stanzách by
# v nedeľu v jednej hodine štartovalo ~17). Nad limit / pri obsadenej stanze
# sa beh presunie o 15 min (najviac 8x = 2 h), nie zahodí.
VERIFY_MAX_PARALLEL = int(os.environ.get('PBR_VERIFY_PARALLEL', '2'))
VERIFY_RETRY_DELAY = timedelta(minutes=15)
VERIFY_RETRIES = 8
_verify_slots = threading.BoundedSemaphore(max(1, VERIFY_MAX_PARALLEL))


def _retry_verify(stanza, attempt, reason):
    """Presunie plánovaný verify o 15 min; po VERIFY_RETRIES pokusoch to vzdá (audit)."""
    if attempt >= VERIFY_RETRIES:
        import audit  # noqa: PLC0415
        log.error("[VERIFY] %s — %s, vzdávam po %d pokusoch", stanza, reason, attempt + 1)
        audit.system('verify.skipped', 'error', stanza=stanza, reason=f'{reason}, vzdané po {attempt + 1} pokusoch')
        return
    run_at = _retry_at(VERIFY_RETRY_DELAY)
    try:
        scheduler.add_job(id=f'retry_verify_{stanza}', func=run_verify_task, args=[stanza, attempt + 1],
                          kwargs={'trigger': 'retry'}, trigger='date', run_date=run_at, replace_existing=True)
        log.warning("[VERIFY] %s — %s, skúsim znova o %s", stanza, reason, run_at.strftime('%H:%M'))
    except Exception:  # chyba schedulera nesmie zhodiť job thread
        log.exception("[VERIFY] %s — nepodarilo sa naplánovať opakovanie", stanza)


def run_verify_task(stanza, attempt=0, manual=False, trigger=None, user=None):
    """Spusti pgBackRest verify a POCKAJ na dokoncenie (bezi v APScheduler
    threade, nie hlavnom Flask threade, takze blokovanie je OK). Vystup ide
    do PBR_VERIFY_DIR/pbr-verify-<stanza>.log a vysledok sa zapise priamo do
    verify_history.json — nikto nepolluje status endpoint za scheduler.

    Ak pre stanzu uz bezi iny pgbackrest proces (manualny verify z UI,
    plánovaná záloha, catch-up beh), NESPUSTA SA — dva verify naraz sa
    navzajom extremne spomalia alebo zablokuju na pgbackrest locku."""
    import audit  # noqa: PLC0415
    trigger = trigger or ('manual' if manual else 'plan')
    if not manual and _in_maintenance(stanza, 'VERIFY', None, trigger):
        return
    if stanza_blockers(stanza):
        if manual:
            log.warning("[VERIFY] %s — manuálny verify zrušený, beží iný pgbackrest proces", stanza)
            audit.system('verify.skipped', 'skipped', stanza=stanza, trigger=trigger, by=user,
                         reason='beží iný pgbackrest proces')
        else:
            _retry_verify(stanza, attempt, "beží iný pgbackrest proces")
        return
    # manuálny (z UI cez frontu) čaká na voľný slot, plánovaný sa presunie
    if not _verify_slots.acquire(blocking=manual, timeout=7200 if manual else None):
        if manual:
            log.error("[VERIFY] %s — manuálny verify: 2 h bez voľného slotu, vzdávam", stanza)
            audit.system('verify.skipped', 'error', stanza=stanza, trigger=trigger, by=user,
                         reason='2 h bez voľného slotu')
        else:
            _retry_verify(stanza, attempt, f"už beží {VERIFY_MAX_PARALLEL} verify naraz")
        return
    started = time.time()
    try:
        with open(verify_logpath(stanza), 'w', encoding='utf-8') as f:
            proc = subprocess.run(
                ['pgbackrest', '--log-level-console=detail', f'--stanza={stanza}', 'verify'],
                stdout=f, stderr=subprocess.STDOUT, timeout=1800, check=False
            )
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        rc = -1
        log.error("[VERIFY] %s — timeout po 30 min", stanza)
    except OSError as e:
        log.error("[VERIFY] %s — nepodarilo sa spustiť: %s", stanza, e)
        audit.system('verify.finished', 'error', stanza=stanza, trigger=trigger, by=user,
                     reason=f'nepodarilo sa spustiť: {e}')
        return
    finally:
        _verify_slots.release()
    record_verify_result(stanza, rc)
    audit.system('verify.finished', 'ok' if rc == 0 else 'error', stanza=stanza, trigger=trigger, by=user,
                 rc=rc, started=int(started), duration_s=int(time.time() - started),
                 reason='timeout po 30 min' if rc == -1 else None)
    log.info("[VERIFY] %s dokončený — rc=%s", stanza, rc)


# ===== Prostredie stanzy =====
# detect_stanza_env a NONPROD_ENVS sú definované v common.py a re-exportované
# vyššie pre spätnú kompatibilitu.


def _detect_stanza_type(stanza):
    """'nonprod' len pre rozpoznané neprodukčné prostredie, inak 'prod'.

    Stanza s neštandardným menom dostane prod plán — omylom častejšie zálohovaný
    test je lacnejší ako omylom zriedka zálohovaný prod."""
    return 'nonprod' if detect_stanza_env(stanza) in NONPROD_ENVS else 'prod'


# ===== Automatické plány =====
def auto_plans_enabled():
    """AUTO_PLANS=1: stanza bez vlastného plánu dostane automatické zálohy a každá týždenný verify."""
    return os.environ.get('AUTO_PLANS', '0').strip().lower() in ('1', 'true', 'yes')


def _maybe_catchup_verify(stanza, index):
    """Ak posledny zaznamenany verify pre stanzu je starsi ako 7 dni alebo
    neexistuje, naplanuje jednorazovy catch-up beh o niekolko minut neskor
    (rozlozeny podla indexu stanzy, aby nebezali vsetky naraz).
    Toto zaruci ze verify prebehne aj pri castych restartoch kontajnera,
    aj ked pravidelny tyzdenny cron job "preskoci" svoj cas."""
    last_ts = (load_verify_history().get(stanza) or {}).get('timestamp')
    age_days = (time.time() - last_ts) / 86400 if last_ts else None
    if age_days is not None and age_days <= 7:
        return

    catchup_job_id = f'catchup_verify_{stanza}'
    if scheduler.get_job(catchup_job_id):
        return  # uz naplanovany z predosleho restartu, nezdvojuj

    # Rozloz starty po 3 minutach pre kazdu dalsiu stanzu, aby nebezali
    # vsetky verify naraz hned po starte kontajnera
    run_at = datetime.now() + timedelta(minutes=2 + index * 3)
    try:
        scheduler.add_job(id=catchup_job_id, func=run_verify_task, args=[stanza],
                          kwargs={'trigger': 'catchup'}, trigger='date', run_date=run_at)
        reason = "nikdy nezbehol" if age_days is None else f"posledny pred {age_days:.1f} dnami"
        log.info("[AUTO] CATCH-UP VERIFY %s (%s) — naplánovaný na %s", stanza, reason, run_at.strftime('%H:%M:%S'))
    except Exception as e:  # noqa: BLE001 -- APScheduler chyby nesmu zhodit start
        log.warning("[AUTO] CATCH-UP VERIFY %s chyba: %s", stanza, e)


# Záloha, ktorej čas pripadol na výpadok služby (deploy, reboot, pád), sa
# inak nespustí vôbec: APScheduler s pamäťovým jobstore po štarte prepočíta
# next_run_time do budúcnosti a o zmeškanom behu nevie.
CATCHUP_WINDOW = timedelta(hours=12)
CATCHUP_MIN_GAP = timedelta(minutes=30)   # ďalší riadny beh je blízko → netreba
_COVERED_BY = {'full': ('full',), 'diff': ('full', 'diff'), 'incr': ('full', 'diff', 'incr')}
_TYPE_RANK = {'full': 0, 'diff': 1, 'incr': 2}


def _fire_times_around(cron, now, window):
    """(posledný plánovaný čas v (now - window, now] alebo None, nasledujúci)."""
    trigger = CronTrigger(**cron_to_trigger_kwargs(cron), timezone=now.tzinfo)
    last, t = None, trigger.get_next_fire_time(None, now - window)
    while t and t <= now:
        last = t
        t = trigger.get_next_fire_time(t, t + timedelta(seconds=1))
    return last, t


def missed_backups(schedules, info, now=None):
    """{stanza: typ} zmeškaných záloh — plánovaný čas v posledných 12 h, po
    ktorom nevznikla záloha toho typu ani vyššieho (full pokryje diff/incr).
    Na stanzu najviac jedna, najvyšší typ; nič, ak ďalší riadny beh toho
    typu príde do 30 min."""
    now = now or datetime.now().astimezone()
    started = {}
    for st in info or []:
        for b in st.get('backup', []):
            ts = (b.get('timestamp') or {}).get('start')
            if ts:
                key = (st.get('name'), b.get('type'))
                started[key] = max(started.get(key, 0), ts)
    out = {}
    for s in schedules:
        stanza, btype = s.get('stanza'), s.get('type')
        if btype not in _TYPE_RANK:
            continue
        try:
            last, nxt = _fire_times_around(s.get('cron', ''), now, CATCHUP_WINDOW)
        except ValueError:
            continue
        if last is None or (nxt and nxt - now < CATCHUP_MIN_GAP):
            continue
        newest = max(started.get((stanza, t), 0) for t in _COVERED_BY[btype])
        if newest >= last.timestamp() - 300:   # 5 min tolerancia na hodiny
            continue
        if stanza not in out or _TYPE_RANK[btype] < _TYPE_RANK[out[stanza]]:
            out[stanza] = btype
    return out


def _fire_times(cron, now, until, limit=2000):
    """Časy behu cron plánu v (now, until], najviac limit."""
    trigger = CronTrigger(**cron_to_trigger_kwargs(cron), timezone=now.tzinfo)
    out, t = [], trigger.get_next_fire_time(None, now)
    while t and t <= until and len(out) < limit:
        out.append(t)
        t = trigger.get_next_fire_time(t, t + timedelta(seconds=1))
    return out


def backup_interval_s(schedules, stanza, now=None):
    """Najdlhšia očakávaná medzera medzi zálohami stanzy (s), None bez plánu.

    Plány stanzy sa zlúčia — full v deň, keď diff nebeží, medzeru vyplní
    (predtým sa bral najkratší z plánov samostatne, takže diff „každý deň
    okrem pondelka“ vyzeral ako 48 h). Pozerá sa 8 dní dopredu; plán
    zriedkavejší ako to (mesačný) sa vyhodnotí z prvých dvoch behov."""
    now = now or datetime.now().astimezone()
    until = now + timedelta(days=8)
    times, rare = set(), []
    for s in schedules:
        if s.get('stanza') != stanza or s.get('type') not in _TYPE_RANK:
            continue
        try:
            fires = _fire_times(s.get('cron', ''), now, until)
            if len(fires) < 2:
                two = _fire_times(s.get('cron', ''), now, now + timedelta(days=400), limit=2)
                if len(two) == 2:
                    rare.append((two[1] - two[0]).total_seconds())
        except ValueError:
            continue
        times.update(fires)
    times = sorted(times)
    if len(times) >= 2:
        return int(max((b - a).total_seconds() for a, b in pairwise(times)))
    return int(min(rare)) if rare else None


def is_backup_stale(last_success_ts, interval_s, now_ts=None):
    """Zastaraná = od poslednej úspešnej zálohy ubehli viac ako 2 intervaly
    plánu (+30 min rezerva na dĺžku zálohy). Bez plánu/zálohy nevieme → False."""
    if not interval_s or not last_success_ts:
        return False
    return (now_ts or time.time()) - last_success_ts > 2 * interval_s + 1800


def _catchup_backups():
    """Jednorazovo po štarte: spustí zmeškané zálohy (rozložené po 5 min)."""
    info = get_pgbr_info()
    if info is None:
        log.warning("[CATCH-UP] pgbackrest info nedostupné — zmeškané zálohy nekontrolujem")
        return
    for i, (stanza, btype) in enumerate(sorted(missed_backups(load_schedules(), info).items())):
        run_at = datetime.now() + timedelta(minutes=5 * i)
        scheduler.add_job(id=f'catchup_{btype}_{stanza}', func=run_backup_task,
                          args=[stanza, btype], kwargs={'trigger': 'catchup'}, trigger='date',
                          run_date=run_at, replace_existing=True)
        log.warning("[CATCH-UP] %s — zmeškaná %s záloha, spúšťam o %s",
                    stanza, btype, run_at.strftime('%H:%M'))


def _stanza_rng(stanza, salt):
    """Generátor s pevným seedom z mena stanzy — auto plány majú po reštarte rovnaké časy."""
    # MD5 len ako deterministicky seed (rovnake casy po restarte), nie kryptografia
    seed = int(hashlib.md5(f'{stanza}{salt}'.encode(), usedforsecurity=False).hexdigest(), 16) % 10000
    return random.Random(seed)  # noqa: S311 -- planovanie casov, nie kryptografia


def _full_dow(stanza, previous_cron=None):
    """Deň full zálohy 1 = Po … 6 = So (nedeľa patrí verify).

    Raz pridelený deň sa drží — prečíta sa z doterajšieho auto plánu. Nová
    stanza dostane deň podľa mena. Predtým ho určovalo poradie stanzy
    v pgbackrest.conf, takže nová stanza v strede zoznamu posunula full
    všetkým za ňou (medzera medzi fullmi až 13 dní)."""
    with contextlib.suppress(AttributeError, IndexError, ValueError):
        dow = int(previous_cron.split()[4])
        if 1 <= dow <= 6:
            return dow
    return 1 + _stanza_rng(stanza, 'full_dow').randrange(6)


def _default_crons(stanza, stype, full_dow):
    """Default cron výrazy (klasická cron notácia) pre auto plány stanzy.

    Prod:    FULL 1× týždenne, DIFF každý deň okrem dňa full, INCR každé 2 h
    Nonprod: FULL 1× týždenne, DIFF každý deň okrem dňa full, bez INCR
    RPO (koľko dát sa dá stratiť) určuje priebežná archivácia WAL, nie INCR —
    INCR len skracuje obnovu (menej WAL na prehratie) a každý znamená
    checkpoint na DB, manifest a expire. Predtým prod INCR každých 30 min
    (48 záloh denne) a nonprod každú hodinu.
    """
    r_full, r_diff, r_incr = (_stanza_rng(stanza, s) for s in ('full', 'diff', 'incr'))
    full_hour, full_min = r_full.randint(1, 5), r_full.choice([0, 15, 30, 45])
    diff_hour, diff_min = r_diff.randint(2, 6), r_diff.choice([0, 15, 30, 45])
    # v deň full sa diff nespúšťa — full ho pokryje (predtým diff o 2:00 a full
    # o 5:00, alebo diff vynechaný, lebo bežal full)
    diff_days = ','.join(str(d) for d in range(7) if d != full_dow)
    crons = {'full': f"{full_min} {full_hour} * * {full_dow}",
             'diff': f"{diff_min} {diff_hour} * * {diff_days}"}
    if stype == 'prod':
        # párne alebo nepárne hodiny podľa stanzy — rozloží záťaž. Minúta nikdy
        # nie :00/:15/:30/:45 (tam štartujú full/diff) — incr a diff tej istej
        # stanzy inak padli na tú istú sekundu a jeden skončil na zámku [050].
        incr_min = r_incr.choice([m for m in range(60) if m % 15])
        crons['incr'] = f"{incr_min} {r_incr.randint(0, 1)}-23/2 * * *"
    return crons


def _auto_verify_jobs(stanzas):
    """Automaticky vytvori FULL/DIFF/INCR/VERIFY joby pre kazdu stanzu.

    Rozvrh záloh pozri _default_crons, VERIFY v nedeľu. S AUTO_PLANS=0
    len odstráni automatické plány z predošlého behu.
    """
    # RESET — zmaz vsetky existujuce auto_ joby a auto_ zaznamy zo schedules.json
    # aby sa pri kazdom starte pregenerovali podla aktualnej detekcie prostredia
    # (deň full sa z nich predtým prečíta — _full_dow)
    for job in list(scheduler.get_jobs()):
        if job.id.startswith('auto_'):
            scheduler.remove_job(job.id)
    with _schedules_lock:
        current = load_schedules()
        previous_full = {s['stanza']: s.get('cron') for s in current if s.get('id') == f"auto_full_{s.get('stanza')}"}
        save_schedules([s for s in current if not s.get('id', '').startswith('auto_')])

    if not auto_plans_enabled():
        log.info("[AUTO] AUTO_PLANS=0 — zálohy len podľa vlastných plánov, verify len ručne")
        return

    for i, stanza in enumerate(stanzas):
        # VERIFY job -- nedeľa 08:00-19:40 po 20 min (36 slotov) podľa mena
        # stanzy (nie poradia — nová stanza neposúva ostatné); súbežnosť
        # strážia _verify_slots.
        slot = _stanza_rng(stanza, 'verify_slot').randrange(36)
        verify_hour, verify_min = 8 + slot // 3, (slot % 3) * 20
        try:
            add_cron_job(f'auto_verify_{stanza}', stanza, 'verify', f"{verify_min} {verify_hour} * * 0")
            log.info("[AUTO] VERIFY %s — nedeľa %02d:%02d", stanza, verify_hour, verify_min)
        except Exception as e:  # noqa: BLE001
            log.warning("[AUTO] VERIFY chyba %s: %s", stanza, e)

        # CATCH-UP — ak posledny verify pre tuto stanzu je starsi ako 7 dni
        # (alebo nikdy nezbehol), spusti ho o chvilu. Riesi situaciu kedy
        # sluzba bola restartovana prave v nedelu 10-16h a APScheduler pri
        # kazdom starte prepocita next_run_time na DALSIU nedelu.
        _maybe_catchup_verify(stanza, i)

        # Manualne nastavene typy auto-generator nepreváži
        have = {s['type'] for s in load_schedules() if s.get('stanza') == stanza}
        if {'full', 'diff', 'incr'} <= have:
            log.info("[AUTO] %s — manuálne nastavené joby, preskakujem", stanza)
            continue

        stype = _detect_stanza_type(stanza)
        if stype == 'prod' and detect_stanza_env(stanza) != 'prod':
            log.warning("[AUTO] %s — prostredie z mena nerozpoznané, plán ako pre prod", stanza)
        crons = _default_crons(stanza, stype, _full_dow(stanza, previous_full.get(stanza)))
        for btype, cron in crons.items():
            if btype in have:
                continue
            try:
                add_schedule(stanza, btype, cron, job_id=f'auto_{btype}_{stanza}')
                log.info("[AUTO] %s %s (%s) — %s", btype.upper(), stanza, stype, cron)
            except Exception as e:  # noqa: BLE001
                log.warning("[AUTO] %s chyba %s: %s", btype, stanza, e)


def init_scheduler(app):
    """Inicializuje plánovač a načíta uložené úlohy pri štarte."""
    if app.debug and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return
    scheduler.init_app(app)
    scheduler.start()
    for s in load_schedules():
        # auto_ plany sa aj tak hned zmazu a pregeneruju v _auto_verify_jobs
        if s.get('id', '').startswith('auto_'):
            continue
        try:
            add_cron_job(s['id'], s['stanza'], s.get('type'), s['cron'])
        except Exception as e:  # noqa: BLE001 -- jeden zly plan nesmie zhodit start
            log.warning("Chyba pri načítaní úlohy %s: %s", s.get('id', 'neznáma'), e)
    try:
        _auto_verify_jobs(list(read_conf_stanzas()))
    except Exception as e:  # noqa: BLE001
        log.warning("Chyba pri vytváraní auto verify jobov: %s", e)
    # O 2 min — štart služby (a health check pri deployi) nečaká na
    # pgbackrest info.
    scheduler.add_job(id='_catchup_backups', func=_catchup_backups, trigger='date',
                      run_date=datetime.now() + timedelta(minutes=2), replace_existing=True)
