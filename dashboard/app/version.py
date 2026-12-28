"""Nasadená verzia dashboardu (načíta sa raz pri štarte — deploy reštartuje službu).

Server: deploy.sh zapisuje /opt/pgbrdashboard/deploy/VERSION a PACKAGE (názov
balíčka z CI, obsahuje SHA commitu) vedľa app/. Checkout repa / testy:
dashboard/VERSION. PBR_VERSION_FILE prebije oboje.
"""
import os
from datetime import datetime

_APP_DIR = os.path.dirname(os.path.abspath(__file__))
_BASE = os.path.dirname(_APP_DIR)


def _read(path):
    """Prvý riadok súboru bez bielych znakov; None keď súbor nie je."""
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().strip() or None
    except OSError:
        return None


def _load():
    """Nasadená verzia: deploy/VERSION na serveri, VERSION v checkoute repa;
    k tomu názov balíčka (PACKAGE) a čas nasadenia.
    """
    candidates = [os.environ.get('PBR_VERSION_FILE'),
                  os.path.join(_BASE, 'deploy', 'VERSION'),   # server
                  os.path.join(_BASE, 'VERSION')]             # repo checkout
    for path in filter(None, candidates):
        ver = _read(path)
        if ver:
            try:
                deployed = datetime.fromtimestamp(os.path.getmtime(path)).strftime('%d. %m. %Y %H:%M')
            except OSError:
                deployed = None
            package = _read(os.path.join(os.path.dirname(path), 'PACKAGE'))
            return {'version': ver, 'package': package, 'deployed': deployed}
    return {'version': None, 'package': None, 'deployed': None}


VERSION_INFO = _load()
APP_VERSION = VERSION_INFO['version'] or 'neznáma'
