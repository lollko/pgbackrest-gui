"""Koniec session: odhlásenie, vypršanie, zmena lokálneho hesla."""
import importlib
import json
import time

import pytest

from conftest import PASSWORD

URL = '/api/schedules'


@pytest.fixture
def auth(app_module):
    return importlib.import_module('auth')


@pytest.fixture
def rs(app_module, monkeypatch, tmp_path):
    mod = importlib.import_module('revoked_sessions')
    monkeypatch.setattr(mod, 'REVOKED_FILE', str(tmp_path / 'revoked.json'))
    monkeypatch.setitem(mod._state, 'revoked', None)
    return mod


@pytest.fixture
def stolen(app_module, rs, logged_in):
    """Funkcia: stav požiadavky so skopírovanou cookie prihláseného."""
    cookie = logged_in.get_cookie('session').value

    def status():
        c = app_module.app.test_client()
        c.set_cookie('session', cookie)
        return c.get(URL).status_code
    assert status() == 200
    return status


def test_logout_invalidates_copied_cookie(stolen, rs, logged_in, monkeypatch):
    logged_in.get('/logout')
    assert stolen() == 401
    monkeypatch.setitem(rs._state, 'revoked', None)       # reštart webu
    assert stolen() == 401
    logged_in.post('/login', data={'username': 'admin', 'password': PASSWORD})
    assert logged_in.get(URL).status_code == 200                  # nové prihlásenie funguje


def test_lifetime_counts_from_login(auth, logged_in, monkeypatch):
    real = time.time
    for h, code in ((6, 200), (11.9, 200), (12.1, 401)):          # používanie ju nepredĺži
        monkeypatch.setattr(auth.time, 'time', lambda h=h: real() + h * 3600)
        assert logged_in.get(URL).status_code == code


def test_expired_page_has_no_ad_message(auth, logged_in, monkeypatch):
    real = time.time
    monkeypatch.setattr(auth.time, 'time', lambda: real() + 13 * 3600)
    r = logged_in.get('/server')
    assert r.status_code == 302 and 'expired' not in r.headers['Location']


def test_password_change_ends_local_sessions(auth, stolen, monkeypatch):
    monkeypatch.setattr(auth, 'DASHBOARD_PASSWORD_HASH', 'scrypt:iny')
    assert stolen() == 401


def test_revoked_list_forgets_expired(rs):
    rs._state['revoked'] = {'stara': 1}
    rs.revoke('nova', time.time() + 60)
    assert rs.is_revoked('nova') and not rs.is_revoked('stara')


def test_failed_write_still_revokes(rs, monkeypatch, tmp_path):
    monkeypatch.setattr(rs, 'REVOKED_FILE', str(tmp_path / 'niet' / 'r.json'))
    rs.revoke('x', time.time() + 60)
    assert rs.is_revoked('x')


def test_logout_with_dead_cookie_is_not_audited(app_module, logged_in, rs, monkeypatch, tmp_path):
    audit = importlib.import_module('audit')
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    cookie = logged_in.get_cookie('session').value
    logged_in.get('/logout')
    for _ in range(3):
        c = app_module.app.test_client()
        c.set_cookie('session', cookie)
        assert c.get('/logout').headers['Location'] == '/login'
    entries = [json.loads(x) for x in (tmp_path / 'audit.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [x['action'] for x in entries] == ['auth.logout']


def test_bad_values_in_file_do_not_break_logout(rs, stolen, logged_in, monkeypatch, tmp_path):
    until = int(time.time()) + 600
    (tmp_path / 'revoked.json').write_text(json.dumps({'a': 'x', 'b': None, 'c': [1], 'ok': until}), encoding='utf-8')
    monkeypatch.setitem(rs._state, 'revoked', None)
    assert logged_in.get('/logout').status_code == 302
    assert stolen() == 401 and rs.is_revoked('ok')
    saved = json.loads((tmp_path / 'revoked.json').read_text(encoding='utf-8'))
    assert len(saved) == 2 and saved['ok'] == until
