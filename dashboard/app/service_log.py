"""Logy služieb do súborov v /var/log/pgbrdashboard.

Web píše `app.log`, plánovač `scheduler.log` — popri journale, nie namiesto
neho. Adresár vytvára systemd (`LogsDirectory=pgbrdashboard`, drop-in z
deploy/install-logging.sh), rotuje logrotate (deploy/pgbrdashboard.logrotate).
WatchedFileHandler po rotácii (premenovanie súboru) sám otvorí nový súbor —
služby netreba signalizovať.

Fail open: chýbajúci / nezapisovateľný adresár (root krok ešte neprebehol)
= bez súboru, jedno varovanie do journalu; služba štartuje normálne.
"""
import logging
import logging.handlers
import os

DEFAULT_DIR = '/var/log/pgbrdashboard'
FORMAT = '%(asctime)s %(levelname)s %(message)s'

_handlers = {}      # cesta -> handler (zdieľaný medzi loggermi, napr. app + audit)
_warned = set()     # cesty, pre ktoré už varovanie odišlo


def log_dir():
    """Adresár logov služieb (PBR_SERVICE_LOG_DIR, inak /var/log/pgbrdashboard)."""
    return os.environ.get('PBR_SERVICE_LOG_DIR') or DEFAULT_DIR


def attach(logger, name, directory=None):
    """Pridá loggeru zápis do `<adresár>/<name>`. Opakované volanie handler
    nezdvojí; ten istý súbor pre viac loggerov = jeden handler. Pri chybe
    vráti None a zapíše jedno varovanie cez existujúce handlery loggera —
    nikdy nevyhodí výnimku."""
    d = directory or log_dir()
    path = os.path.join(d, name)
    h = _handlers.get(path)
    if h is None:
        try:
            if not os.path.isdir(d):
                raise FileNotFoundError(f"adresár {d} neexistuje")
            h = logging.handlers.WatchedFileHandler(path, encoding='utf-8')
        except Exception as e:  # noqa: BLE001 — fail open, služba musí naštartovať
            if path not in _warned:
                _warned.add(path)
                logger.warning("log do súboru %s vypnutý (%s) — logy len v journale; "
                               "nastavenie: deploy/install-logging.sh", path, e)
            return None
        h.setFormatter(logging.Formatter(FORMAT))
        _handlers[path] = h
    if h not in logger.handlers:
        logger.addHandler(h)
    return h
