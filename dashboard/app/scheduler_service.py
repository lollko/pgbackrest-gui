"""pgbrdashboard-scheduler.service — plánovač záloh oddelený od webu.

    /opt/pgbrdashboard/venv/bin/python /opt/pgbrdashboard/app/scheduler_service.py

Zálohy, verify, version check, záloha data/ a kontrola AD bežia v cgroup
tejto služby, takže reštart webu (deploy, pád UI) ich nepreruší. Kým web drží
zámok plánovača (verzia spred oddelenia alebo služba ešte nebola spustená),
služba čaká a plánovanie prevezme pri najbližšom reštarte webu.

Po nasadení novej verzie sa služba ukončí sama, keď nebeží žiadna jej
pgbackrest úloha — systemd (Restart=always) ju spustí s novým kódom.
"""
import logging
import signal
import sys
import threading

from flask import Flask

import audit
import scheduler_ipc as ipc
import scheduler_runtime
import service_log
from scheduler_logic import scheduler

log = logging.getLogger('app')
_stop = threading.Event()


def _setup_logging():
    """Logy služby na stderr -> journal (journalctl -u pgbrdashboard-scheduler)
    a aj do /var/log/pgbrdashboard/scheduler.log (ak adresár existuje)."""
    h = logging.StreamHandler(sys.stderr)          # -> journal
    h.setFormatter(logging.Formatter('%(levelname)s %(message)s'))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
    service_log.attach(log, 'scheduler.log')
    service_log.attach(audit.log, 'scheduler.log')   # AUDIT riadky aj do súboru


def _on_signal(signum, _frame):
    log.info("[SCHEDULER] signál %s — končím", signal.Signals(signum).name)
    _stop.set()


def main():
    """Vstup služby: počká na zámok plánovača, rozbehne plánovanie a beží do
    SIGTERM/SIGINT. Návratový kód 0 = korektné ukončenie.
    """
    _setup_logging()
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    if not ipc.wait_for_lock(stop=_stop.is_set):
        return 0
    app = Flask('pgbrdashboard-scheduler')
    if not scheduler_runtime.start(app, 'service'):
        log.error("[SCHEDULER] plánovač sa nepodarilo spustiť")
        return 1
    _stop.wait()
    # bežiace pgbackrest procesy systemd pri stope ukončí (sú v cgroup služby);
    # sami ich nezabíjame — pri reštarte na novú verziu už žiadne nebežia
    scheduler.shutdown(wait=False)
    return 0


if __name__ == '__main__':
    sys.exit(main())
