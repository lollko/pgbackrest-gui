"""Minimálny lokálny náhľad dashboardu bez pgbackrest (prostredie ako v testoch).

    python tools/devserver.py            # http://127.0.0.1:5055, prihlásenie admin / dev
    PORT=5056 python tools/devserver.py

Len na localhost a len na kontrolu UI (šablóny, Vue, CSS) — stanzy sú prázdne,
pgbackrest info nič nevráti. Heslo `dev` je testovacie, nikde inde sa nepoužíva.
"""
import os
import sys
import tempfile

from werkzeug.security import generate_password_hash

HERE = os.path.dirname(os.path.abspath(__file__))
D = tempfile.mkdtemp(prefix='pbrdev-')
for sub in ('logs', 'verify', 'repo'):
    os.makedirs(os.path.join(D, sub), exist_ok=True)
with open(os.path.join(D, 'schedules.json'), 'w', encoding='utf-8') as f:
    f.write('[]')
with open(os.path.join(D, 'pgbackrest.conf'), 'w', encoding='utf-8') as f:
    f.write('[global]\nrepo1-path=/var/lib/pgbackrest\n\n[prod-orders]\npg1-host=192.0.2.11\n')
os.environ.update({
    'SECRET_KEY': 'dev', 'DASHBOARD_PASSWORD_HASH': generate_password_hash('dev'),
    'SCHEDULE_FILE': os.path.join(D, 'schedules.json'),
    'VERIFY_HISTORY_FILE': os.path.join(D, 'verify_history.json'),
    'PBR_LOG_PATH': os.path.join(D, 'logs'), 'PBR_VERIFY_DIR': os.path.join(D, 'verify'),
    'PBR_REPO_PATH': os.path.join(D, 'repo'), 'PGBACKREST_CONF': os.path.join(D, 'pgbackrest.conf'),
    'SESSION_COOKIE_SECURE': '0', 'PBR_SCHEDULER': 'external',
})
sys.path.insert(0, os.path.join(HERE, '..', 'dashboard', 'app'))
import app as appmod  # noqa: E402

appmod.app.run(host='127.0.0.1', port=int(os.environ.get('PORT', '5055')), debug=False)
