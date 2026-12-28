"""Denná záloha priečinka data/ (plány, história verify, audit, stav).

Cieľ je DATA_BACKUP_DIR — default na disku repozitára (/var/lib/pgbackrest),
teda na inom disku ako /opt/pgbrdashboard: pri strate disku s appkou ostanú
manuálne plány, história verify aj audit. Súbory 600, adresár 700 (data/
obsahuje hash hesla a heslo servisného účtu LDAP).

Plánuje sa každý deň o 00:45 a 5 min po štarte, ak posledná záloha je
staršia ako 24 h. Ponechá sa DATA_BACKUP_KEEP (30) najnovších.
"""
import contextlib
import logging
import os
import tarfile
import time
from datetime import datetime, timedelta

import audit
import scheduler_ipc as ipc

log = logging.getLogger('app')

DATA_BACKUP_DIR = os.environ.get('DATA_BACKUP_DIR', '/var/lib/pgbackrest/pgbrdashboard-data')
DATA_BACKUP_KEEP = int(os.environ.get('DATA_BACKUP_KEEP', '30'))
PREFIX = 'pgbrdashboard-data-'
# fronta, zámok a dočasné súbory nemá zmysel obnovovať
_SKIP_DIRS = {'queue'}
_SKIP_SUFFIX = ('.lock', '.tmp')

_last = {'ok': None, 'ts': None, 'file': None, 'error': None, 'size': None}


def _skip(name):
    return name.endswith(_SKIP_SUFFIX) or '.corrupt-' in name or name.startswith('.')


def backups():
    """[(cesta, mtime)] najnovšie prvé."""
    try:
        names = [n for n in os.listdir(DATA_BACKUP_DIR) if n.startswith(PREFIX) and n.endswith('.tar.gz')]
    except OSError:
        return []
    out = []
    for n in names:
        p = os.path.join(DATA_BACKUP_DIR, n)
        with contextlib.suppress(OSError):
            out.append((p, os.path.getmtime(p)))
    return sorted(out, key=lambda x: x[1], reverse=True)


def run():
    """Vytvorí zálohu data/ a zmaže staré. -> dict s výsledkom."""
    started = time.time()
    target = os.path.join(DATA_BACKUP_DIR, f"{PREFIX}{datetime.now().strftime('%Y%m%d-%H%M%S')}.tar.gz")
    tmp = target + '.part'
    old_umask = os.umask(0o077)
    try:
        os.makedirs(DATA_BACKUP_DIR, mode=0o700, exist_ok=True)
        with tarfile.open(tmp, 'w:gz') as tar:
            for root, dirs, files in os.walk(ipc.DATA_DIR):
                dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
                for fn in sorted(files):
                    if _skip(fn):
                        continue
                    path = os.path.join(root, fn)
                    with contextlib.suppress(FileNotFoundError):   # rotácia audit logu počas zálohy
                        tar.add(path, arcname=os.path.join('data', os.path.relpath(path, ipc.DATA_DIR)))
        os.replace(tmp, target)
    except OSError as e:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        _last.update(ok=False, ts=int(started), file=None, error=str(e), size=None)
        log.error("[DATA-BACKUP] záloha %s zlyhala: %s", ipc.DATA_DIR, e)
        audit.system('data_backup.run', 'error', reason=str(e)[:200])
        return dict(_last)
    finally:
        os.umask(old_umask)
    for path, _ in backups()[DATA_BACKUP_KEEP:]:
        with contextlib.suppress(OSError):
            os.remove(path)
    size = os.path.getsize(target)
    _last.update(ok=True, ts=int(started), file=target, error=None, size=size)
    log.info("[DATA-BACKUP] %s (%d kB, %.1f s)", target, size // 1024, time.time() - started)
    audit.system('data_backup.run', file=os.path.basename(target), size=size,
                 duration_s=round(time.time() - started, 1))
    return dict(_last)


def last_run():
    """Posledný beh v tomto procese; po reštarte najnovší súbor v cieľovom adresári."""
    if _last['ts'] is None:
        newest = backups()[:1]
        if newest:
            return {'ok': True, 'ts': int(newest[0][1]), 'file': newest[0][0], 'error': None,
                    'size': None}
    return dict(_last)


def age_h(state=None, now=None):
    """Vek poslednej úspešnej zálohy v hodinách. Keď ešte žiadna nie je, vek
    od štartu plánovača (Zabbix trigger tak vystrelí aj vtedy, keď sa záloha
    nikdy nevytvorí). None = nevieme (plánovač nebeží / nemá stav)."""
    now = now or time.time()
    state = state if state is not None else ipc.read_state()
    db = state.get('data_backup') or {}
    ts = db.get('ts') if db.get('ok') else None
    if ts is None:
        newest = backups()[:1]
        ts = newest[0][1] if newest else state.get('started')
    return round((now - ts) / 3600, 1) if ts else None


def _run_if_old():
    """Po štarte: záloha hneď, ak posledná je staršia ako 24 h (alebo žiadna nie je)."""
    newest = backups()[:1]
    if not newest or time.time() - newest[0][1] > 24 * 3600:
        run()


def register_job():
    """Denne 00:45 + kontrola 5 min po štarte plánovača."""
    from scheduler_logic import scheduler  # noqa: PLC0415
    scheduler.add_job(id='_data_backup', func=run, trigger='cron', hour=0, minute=45,
                      misfire_grace_time=3600, coalesce=True, replace_existing=True)
    scheduler.add_job(id='_data_backup_start', func=_run_if_old, trigger='date',
                      run_date=datetime.now() + timedelta(minutes=5), replace_existing=True)
