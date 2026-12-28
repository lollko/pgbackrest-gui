"""Spoločné fixtures: testovacie prostredie (dočasné cesty, heslo), appka, klient."""
import importlib
import os
import sys

import pytest
from werkzeug.security import generate_password_hash

APP_DIR = os.path.join(os.path.dirname(__file__), '..', 'app')
PASSWORD = 'tajne-heslo'


@pytest.fixture(scope='session')
def env(tmp_path_factory):
    d = tmp_path_factory.mktemp('pbr')
    (d / 'logs').mkdir()
    (d / 'verify').mkdir()
    (d / 'svclog').mkdir()
    (d / 'schedules.json').write_text('[]', encoding='utf-8')
    (d / 'pgbackrest.conf').write_text(
        '[global]\nrepo1-cipher-pass=a%b\n\n[prod-pg01]\npg1-host=10.0.0.1\n\n'
        '[prod-pg01:archive-push]\nprocess-max=2\n', encoding='utf-8')
    os.environ.update({
        'SECRET_KEY': 'test-secret',
        # Lacný hash len pre testy: predvolený scrypt trvá ~0,26 s na overenie
        # a testy limitov robia desiatky prihlásení. Produkčný hash vyrába admin
        # (README, deploy/environment.example) predvoleným scrypt; check v
        # app/auth.py sa nemení — formát stráži test_default_password_hash_is_scrypt.
        'DASHBOARD_PASSWORD_HASH': generate_password_hash(PASSWORD, method='pbkdf2:sha256:1000'),
        'SCHEDULE_FILE': str(d / 'schedules.json'),
        'VERIFY_HISTORY_FILE': str(d / 'verify_history.json'),
        'PBR_LOG_PATH': str(d / 'logs'),
        'PBR_VERIFY_DIR': str(d / 'verify'),
        'PBR_SERVICE_LOG_DIR': str(d / 'svclog'),
        'PBR_REPO_PATH': str(d / 'repo'),
        'PGBACKREST_CONF': str(d / 'pgbackrest.conf'),
        'SESSION_COOKIE_SECURE': '0',
        'AUTO_PLANS': '1',
        'UI_LANG': 'sk',        # testy porovnávajú zdrojové (slovenské) hlášky
        'ALLOWED_HOSTS': 'pgbackrest.example.com,localhost,127.0.0.1',
    })
    sys.path.insert(0, os.path.abspath(APP_DIR))
    return d


@pytest.fixture(scope='session')
def app_module(env):
    return importlib.import_module('app')


@pytest.fixture
def client(app_module):
    app_module.app.config['TESTING'] = True
    app_module.limiter.enabled = False
    return app_module.app.test_client()


@pytest.fixture
def fake_popen(app_module, monkeypatch):
    """Nahradí subprocess.Popen v scheduler_logic (spawn_backup): nič sa
    nespúšťa, argumenty sa zapisujú do .calls, proces 'skončí' s kódom .rc."""
    import scheduler_logic

    class Fake:
        rc = 0

        def __init__(self, args, **_kw):
            Fake.calls.append(args)

        def wait(self):
            return Fake.rc

        def poll(self):
            return Fake.rc          # proces už „skončil“ — neblokuje limit súbežných záloh

    Fake.calls = []          # nový zoznam pre každý test (nie mutable default triedy)
    monkeypatch.setattr(scheduler_logic.subprocess, 'Popen', Fake)
    return Fake


@pytest.fixture
def logged_in(client):
    r = client.post('/login', data={'username': 'admin', 'password': PASSWORD})
    assert r.status_code == 302
    return client
