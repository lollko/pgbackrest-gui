"""Web <-> plánovač: zámok, fronta požiadaviek a stav plánovača (súbory v data/).

Plánovač beží buď vo webe (gunicorn, ako doteraz), alebo ako samostatná
služba pgbrdashboard-scheduler (scheduler_service.py). O tom, kto plánuje,
rozhoduje zámok data/scheduler.lock (flock) — plánuje vždy len jeden proces,
takže sa žiadna záloha nespustí dvakrát ani počas prechodu:
  * web ho skúsi zobrať pri štarte (neblokujúco); keď ho drží služba,
    plánovanie vo webe nezapne,
  * služba naň čaká — keď ho má web, prevezme plánovanie pri jeho
    najbližšom reštarte (deploy).

Web, ktorý neplánuje, posiela manuálne zálohy/verify do fronty (data/queue/,
jeden JSON súbor na požiadavku) a čas ďalších behov číta zo stavového súboru,
ktorý plánovač obnovuje každých 15 s (zároveň heartbeat).
"""
import contextlib
import json
import logging
import os
import time
import uuid

log = logging.getLogger('app')

DATA_DIR = os.path.dirname(os.path.abspath(
    os.environ.get('SCHEDULE_FILE', '/opt/pgbrdashboard/data/schedules.json')))
LOCK_FILE = os.path.join(DATA_DIR, 'scheduler.lock')
# služba, ktorá čaká na zámok, ho obnovuje každé 2 s — web pri štarte zámok
# nezoberie, inak by ho po reštarte chytil skôr než čakajúca služba
WAITING_FILE = os.path.join(DATA_DIR, 'scheduler.waiting')
WAITING_FRESH_S = 30
STATE_FILE = os.path.join(DATA_DIR, 'scheduler_state.json')
QUEUE_DIR = os.path.join(DATA_DIR, 'queue')
HEARTBEAT_S = 15
STALE_AFTER_S = 120          # bez heartbeatu dlhšie = plánovač nebeží

_lock = {'fd': None}      # fd drží zámok po celý život procesu


@contextlib.contextmanager
def locked(path):
    """Výhradný zámok pre zápis do súboru v data/, ktorý menia web aj plánovač
    (dva procesy — threading.Lock nestačí): flock na <path>.lock. Bez fcntl
    (Windows, vývoj) bez zámku — tam beží len jeden proces."""
    try:
        import fcntl  # noqa: PLC0415 -- len POSIX
    except ImportError:
        yield
        return
    with open(path + '.lock', 'a', encoding='utf-8') as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


# ===== zámok =====
def try_lock():
    """Neblokujúco zoberie zámok plánovača. True = tento proces plánuje.
    Bez fcntl (Windows, vývoj) vždy True — tam beží len jeden proces."""
    if _lock['fd'] is not None:
        return True
    try:
        import fcntl  # noqa: PLC0415 -- len POSIX
    except ImportError:
        return True
    os.makedirs(DATA_DIR, exist_ok=True)
    fd = os.open(LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o640)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, f'{os.getpid()}\n'.encode())
    _lock['fd'] = fd
    return True


def wait_for_lock(poll_s=2, stop=None):
    """Blokuje, kým zámok nezíska (služba čaká na web s plánovačom)."""
    logged = False
    try:
        while not try_lock():
            if not logged:
                log.warning("[SCHEDULER] plánovanie zatiaľ drží iný proces (web) — čakám, "
                            "prevezmem ho pri jeho reštarte")
                logged = True
            _touch_waiting()
            if stop and stop():
                return False
            time.sleep(poll_s)
    finally:
        with contextlib.suppress(OSError):
            os.remove(WAITING_FILE)
    return True


def _touch_waiting():
    """Obnoví značku „služba čaká na zámok“ (web ho potom pri štarte neberie)."""
    try:
        with open(WAITING_FILE, 'w', encoding='utf-8') as f:
            f.write(f'{os.getpid()}\n')
    except OSError as e:
        log.error("[SCHEDULER] %s: %s", WAITING_FILE, e)


def service_waiting(now=None):
    """Samostatná služba práve čaká na zámok (web ho nemá brať)."""
    try:
        return (now or time.time()) - os.path.getmtime(WAITING_FILE) < WAITING_FRESH_S
    except OSError:
        return False


def holds_lock():
    return _lock['fd'] is not None


# ===== stav / heartbeat =====
def write_state(state):
    from scheduler_logic import _write_json_atomic  # noqa: PLC0415 -- cyklický import
    state = dict(state, heartbeat=int(time.time()), pid=os.getpid())
    try:
        _write_json_atomic(STATE_FILE, state)
    except OSError as e:
        log.error("[SCHEDULER] zápis stavu %s zlyhal: %s", STATE_FILE, e)


def read_state():
    """Stav plánovača zo scheduler_state.json ({} keď súbor nie je / je poškodený)."""
    try:
        with open(STATE_FILE, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def state_age_s(state=None, now=None):
    hb = (state if state is not None else read_state()).get('heartbeat')
    return int((now or time.time()) - hb) if hb else None


def scheduler_alive(state=None, now=None):
    age = state_age_s(state, now)
    return age is not None and age <= STALE_AFTER_S


# ===== fronta =====
def enqueue(action, **payload):
    """Požiadavka pre plánovač (atomicky: dočasný súbor + rename)."""
    os.makedirs(QUEUE_DIR, exist_ok=True)
    ts = time.time()
    name = f'{int(ts * 1000):013d}-{uuid.uuid4().hex[:8]}.json'
    tmp = os.path.join(QUEUE_DIR, f'.{name}.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(dict(payload, action=action, ts=ts), f)
    os.replace(tmp, os.path.join(QUEUE_DIR, name))
    return name


def pending(action=None, stanza=None):
    """Nevybavené požiadavky (voliteľne filtrované)."""
    return [it for it in _queue_items()
            if (action is None or it.get('action') == action) and (stanza is None or it.get('stanza') == stanza)]


def _queue_items():
    """Požiadavky vo fronte (najstaršie prvé) s menom súboru v '_file'.
    Poškodený JSON sa odloží ako .bad, aby neblokoval ďalšie.
    """
    try:
        names = sorted(n for n in os.listdir(QUEUE_DIR) if n.endswith('.json') and not n.startswith('.'))
    except OSError:
        return []
    items = []
    for n in names:
        try:
            with open(os.path.join(QUEUE_DIR, n), encoding='utf-8') as f:
                d = json.load(f)
        except ValueError:
            with contextlib.suppress(OSError):
                os.replace(os.path.join(QUEUE_DIR, n), os.path.join(QUEUE_DIR, n + '.bad'))
            log.error("[QUEUE] poškodená požiadavka %s odložená ako .bad", n)
            continue
        except OSError:
            continue
        if isinstance(d, dict):
            items.append(dict(d, _file=n))
    return items


def take_all():
    """Vyberie všetky požiadavky z fronty (najstaršie prvé) a zmaže ich."""
    items = []
    for it in _queue_items():
        try:
            os.remove(os.path.join(QUEUE_DIR, it['_file']))
        except OSError:
            continue          # už ju vybavil niekto iný / zmizla — nespúšťať dvakrát
        items.append(it)
    return items
