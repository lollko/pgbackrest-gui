"""Prihlásenie cez Microsoft bez siete: falošná Entra (oidc_client._http) vydáva
skutočne podpísané id_tokeny, AD je FakeAD z test_ldap."""
import base64
import hashlib
import json
import os
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa

from conftest import APP_DIR
from test_ldap import DN, ad  # noqa: F401 -- fixture
from test_login_guard import limiter_on  # noqa: F401 -- fixture

TENANT = '11111111-2222-3333-4444-555555555555'
CLIENT = 'aaaaaaaa-0000-0000-0000-000000000001'
ISSUER = f'https://login.microsoftonline.com/{TENANT}/v2.0'
UPN = 'jan.novak@example.com'
KEY, OTHER_KEY = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


class FakeEntra:
    def __init__(self):
        self.claims, self.key, self.nonce, self.posts, self.error = {}, KEY, None, [], None

    def conf(self, **kv):
        """oidc.env podľa deploy/oidc.env.example."""
        kv = {'ENABLED': '1', 'TENANT_ID': TENANT, 'CLIENT_ID': CLIENT, 'CLIENT_SECRET': 'tajny-secret',
              'REDIRECT_URI': 'https://localhost/oidc/callback', **kv}
        self.file.write_text(''.join(f'OIDC_{k}={v}\n' for k, v in kv.items()), encoding='utf-8')

    def http(self, _method, url, data=None):
        if url.endswith('openid-configuration'):
            return 200, {'issuer': ISSUER, 'authorization_endpoint': 'https://ms.test/authorize',
                         'token_endpoint': 'https://ms.test/token', 'jwks_uri': 'https://ms.test/keys'}
        if url.endswith('/keys'):
            return 200, {'keys': [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())), 'kid': 'k1'}]}
        self.posts.append(data)
        if self.error:
            return 400, self.error
        now = int(time.time())
        claims = {'iss': ISSUER, 'aud': CLIENT, 'sub': 's', 'tid': TENANT, 'iat': now, 'exp': now + 600,
                  'nonce': self.nonce, 'preferred_username': UPN.title(), **self.claims}
        return 200, {'id_token': jwt.encode({k: v for k, v in claims.items() if v is not None},
                                            self.key, algorithm='RS256', headers={'kid': 'k1'})}


@pytest.fixture
def entra(ad, monkeypatch, tmp_path):  # noqa: F811
    import oidc_client
    fake = FakeEntra()
    fake.ad = ad
    fake.file = tmp_path / 'oidc.env'
    fake.conf()
    fake.real_http = oidc_client._http
    for name, value in {'OIDC_CONFIG_FILE': str(fake.file), '_http': fake.http, '_cache': {}}.items():
        monkeypatch.setattr(oidc_client, name, value)
    return fake


def sso(client, entra, next_url='', **override):
    """Celý tok start -> Microsoft -> callback; vráti Location."""
    r = client.get('/oidc/start', query_string={'next': next_url}, base_url='https://localhost')
    entra.q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers['Location']).query).items()}
    entra.nonce = entra.q['nonce']
    args = {'code': 'kod', 'state': entra.q['state'], **override}
    return client.get('/oidc/callback', query_string=args, base_url='https://localhost').headers['Location']


def logged(client):
    return client.get('/api/schedules', base_url='https://localhost').status_code == 200


def test_disabled_by_default(client):
    assert 'Microsoft' not in client.get('/login').get_data(as_text=True)
    for path in ('/oidc/start', '/oidc/callback?code=x&state=y'):
        assert client.get(path).headers['Location'] == '/login?sso=unavailable'


def test_config_errors(entra):
    import oidc_client
    assert oidc_client.config_errors() == []
    entra.conf(TENANT_ID='common', REDIRECT_URI='http://x/callback', CLIENT_SECRET='')   # common by pustil cudzie firmy
    assert len(oidc_client.config_errors()) == 3
    entra.conf(CLIENT_ID='')                       # zapnuté bez údajov = chyba v logu, nie tlačidlo
    assert oidc_client.config_errors() == ['OIDC_CLIENT_ID'] and not oidc_client.active(True)
    entra.conf(TENANT_ID=f'"{TENANT}"')            # úvodzovky ako v shelli
    assert oidc_client.active(True) and not oidc_client.active(False)      # bez AD nejde


def test_example_file_is_off_and_complete(entra, monkeypatch):
    import oidc_client
    example = os.path.join(APP_DIR, '..', '..', 'deploy', 'oidc.env.example')
    monkeypatch.setattr(oidc_client, 'OIDC_CONFIG_FILE', example)
    assert not oidc_client.cfg().on and not oidc_client.active(True)
    with open(example, encoding='utf-8') as f:
        text = f.read()
    assert all(f'OIDC_{k.upper()}=' in text for k in oidc_client.Config._fields)


def test_config_change_without_restart(client, entra):
    def shown():
        return 'cez Microsoft' in client.get('/login').get_data(as_text=True)
    assert shown()
    for off in ('0', '', 'false'):                 # prepínač; ostatné hodnoty ostávajú vyplnené
        entra.conf(ENABLED=off)
        assert not shown()
        assert client.get('/oidc/start').headers['Location'] == '/login?sso=unavailable'
    entra.conf()
    assert shown()
    entra.file.unlink()
    assert not shown()


def test_state_goes_to_service_log(entra, caplog, monkeypatch):
    import oidc_client
    monkeypatch.setitem(oidc_client._state, 'logged', None)
    for conf, text in (({}, 'zapnuté'), ({'CLIENT_SECRET': ''}, 'OIDC_CLIENT_SECRET'), ({'ENABLED': '0'}, 'vypnuté')):
        caplog.clear()
        entra.conf(**conf)
        with caplog.at_level('INFO'):
            oidc_client.active(True)
            oidc_client.active(True)
        assert [r.name for r in caplog.records] == ['app'] and text in caplog.text       # raz a do app.log


def test_login_button_and_flow_cookie(client, entra):
    page = client.get('/login?next=/report').get_data(as_text=True)
    assert 'https://localhost/oidc/start?next=/report' in page.replace('%2F', '/')
    cookie = client.get('/oidc/start').headers['Set-Cookie']
    assert cookie.startswith('__Host-oidc_flow=') and 'Domain' not in cookie
    assert all(x in cookie for x in ('HttpOnly', 'Secure', 'SameSite=Lax', 'Path=/'))


def test_login_ok(client, entra):
    assert sso(client, entra, '/report') == '/report'
    assert logged(client)
    with client.session_transaction(base_url='https://localhost') as s:
        assert (s['auth'], s['user'], s['dn']) == ('ldap', UPN, DN)
    post = entra.posts[-1]
    digest = hashlib.sha256(post['code_verifier'].encode()).digest()
    assert base64.urlsafe_b64encode(digest).decode().rstrip('=') == entra.q['code_challenge']
    assert post['client_secret'] == 'tajny-secret'
    assert entra.ad.binds == []                    # heslo sa nikde neoveruje


def test_ad_recheck_applies_to_sso_session(client, entra, monkeypatch):
    import ldap_auth
    sso(client, entra)
    monkeypatch.setattr(ldap_auth, 'LDAP_RECHECK_S', 0)
    entra.ad.users[UPN]['disabled'] = True
    assert not logged(client)


def test_next_cannot_leave_app(client, entra):
    assert sso(client, entra, '//evil.example') == '/'


@pytest.mark.parametrize('claims', [
    {'aud': 'ina-appka'}, {'iss': 'https://evil.test'}, {'tid': '99999999-2222-3333-4444-555555555555'},
    {'nonce': 'iny'}, {'exp': 1000}, {'idp': 'live.com'},
    {'preferred_username': None, 'email': UPN},    # claim email nie je overený
    {'preferred_username': 'jan.novak'},      # bez '@' by sa doplnila firemná doména
])
def test_bad_token_rejected(client, entra, claims):
    entra.claims = claims
    assert sso(client, entra) == '/login?sso=token'
    assert not logged(client)


def test_foreign_signature_rejected(client, entra):
    entra.key = OTHER_KEY
    assert sso(client, entra) == '/login?sso=token' and not logged(client)


def test_state_bound_to_browser(client, app_module, entra):
    assert sso(client, entra, state='zly') == '/login?sso=state'
    sso(client, entra)
    victim = app_module.app.test_client()          # odkaz s kódom útočníka v inom prehliadači
    r = victim.get('/oidc/callback', query_string={'code': 'kod', 'state': entra.q['state']}, base_url='https://localhost')
    assert r.headers['Location'] == '/login?sso=state' and not logged(victim)


def test_entra_errors(client, entra, caplog):
    assert sso(client, entra, error='access_denied') == '/login?sso=entra'
    entra.error = {'error': 'invalid_client', 'error_description': 'AADSTS7000222: x'}
    assert sso(client, entra) == '/login?sso=token'
    assert 'secret expiroval' in caplog.text and 'tajny-secret' not in caplog.text


def test_ad_decides_access(client, entra):
    user = entra.ad.users[UPN]
    user['admin'] = False
    assert sso(client, entra) == '/login?sso=denied'
    user.update(admin=True, computed=0x10)         # zamknutý v AD
    assert sso(client, entra) == '/login?sso=denied'
    entra.ad.down = True
    assert sso(client, entra) == '/login?sso=ad'
    assert not logged(client)


def test_error_text_is_ours(client):
    html = client.get('/login?sso=<b>x</b>').get_data(as_text=True)
    assert '<b>x</b>' not in html and 'nepodarilo overiť' in html
    client.set_cookie('pbr_lang', 'en')
    assert 'has no access' in client.get('/login?sso=denied').get_data(as_text=True)


@pytest.fixture
def wire(entra, monkeypatch):
    """Skutočný oidc_client._http nad falošnou knižnicou requests; down = výpadok Microsoftu."""
    import oidc_client
    net = SimpleNamespace(down=False, release=threading.Event(), timeouts=[])

    def request(method, url, data=None, timeout=None, **_kw):
        net.timeouts.append(timeout)
        if net.down:
            net.release.wait(5)
            raise requests.ConnectTimeout('timeout')
        status, body = entra.http(method, url, data)
        return SimpleNamespace(status_code=status, json=lambda: body)
    monkeypatch.setattr(oidc_client, '_http', entra.real_http)
    monkeypatch.setattr(oidc_client.requests, 'request', request)
    yield net
    net.release.set()


def test_outage_does_not_take_all_threads(client, app_module, entra, wire):
    def start():
        r = app_module.app.test_client().get('/oidc/start', base_url='https://localhost')
        results.append(r.headers['Location'])
    results, wire.down = [], True
    threads = [threading.Thread(target=start) for _ in range(3)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 5
    while len(wire.timeouts) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    for _ in range(5):                             # ďalší nečakajú a k Microsoftu nejdú
        assert client.get('/oidc/start').headers['Location'] == '/login?sso=unavailable'
    assert wire.timeouts == [(3, 10)] * 3 and results == []
    wire.release.set()
    for t in threads:
        t.join()
    assert results == ['/login?sso=unavailable'] * 3
    wire.down = False                              # miesta sa uvoľnili aj po výnimke
    assert sso(client, entra) == '/' and logged(client)


def test_slot_released_after_every_failure(client, entra, wire):
    wire.down = True
    wire.release.set()
    for _ in range(5):
        client.get('/oidc/start')
    assert len(wire.timeouts) == 5                 # každý pokus dostal miesto
    wire.down = False
    assert sso(client, entra) == '/'


@pytest.mark.usefixtures('entra')
@pytest.mark.parametrize('path', ['/oidc/start', '/oidc/callback'])
def test_rate_limit_shows_login_page(client, limiter_on, monkeypatch, tmp_path, path):  # noqa: F811
    import audit
    import login_guard
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    login_guard.reset()
    codes = [client.get(path).status_code for _ in range(21)]
    assert codes == [302] * 20 + [429]
    r = client.get(path)
    assert r.mimetype == 'text/html' and r.headers['Retry-After'] == '60'
    page = r.get_data(as_text=True)
    assert 'Príliš veľa požiadaviek' in page and 'name="password"' in page
    assert client.get(path, environ_overrides={'REMOTE_ADDR': '10.9.9.9'}).status_code == 302    # iný klient
    assert not (tmp_path / 'audit.jsonl').exists()
    assert login_guard.counts() == {'login_failed_5m': 0, 'login_blocked_5m': 0}


def test_unverified_failure_only_in_journal(client, entra, monkeypatch, tmp_path):
    import audit
    import login_guard
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    lines = []
    monkeypatch.setattr(audit.log, 'info', lambda _fmt, line: lines.append(json.loads(line)))
    login_guard.reset()
    sso(client, entra, error='access_denied')
    assert [(x['action'], x['result']) for x in lines] == [('auth.login', 'denied')]
    assert not (tmp_path / 'audit.jsonl').exists() and login_guard.counts()['login_failed_5m'] == 0
    entra.ad.users[UPN]['admin'] = False           # totožnosť overená, bez prístupu -> aj do súboru
    sso(client, entra)
    assert json.loads((tmp_path / 'audit.jsonl').read_text(encoding='utf-8'))['user'] == UPN


def flow_cookie(**kv):
    flow = {'state': 's', 'nonce': 'n', 'verifier': 'v', 'next': '/', **kv}
    return base64.urlsafe_b64encode(json.dumps(flow).encode()).decode()


@pytest.mark.parametrize('cookie,state', [
    (flow_cookie(state='\ud800'), 's'), (flow_cookie(nonce='\ud800'), 's'), (flow_cookie(verifier='\ud800'), 's'),
    (flow_cookie(state='š'), 'š'),
    (base64.urlsafe_b64encode(b'[' * 6000).decode(), 's'),
    (flow_cookie(), 'š'), (flow_cookie(), '\x00\x85'), (flow_cookie(), b'\xed\xa0\x80\xff'),
], ids=['state', 'nonce', 'verifier', 'diakritika', 'vnoreny-json', 'url-s', 'url-riadiace', 'url-bajty'])
def test_odd_input_is_state_error(client, entra, cookie, state):
    client.set_cookie('__Host-oidc_flow', cookie, secure=True)
    r = client.get('/oidc/callback', query_string={'code': 'k', 'state': state}, base_url='https://localhost')
    assert r.status_code == 302 and r.headers['Location'] == '/login?sso=state'
    assert entra.posts == []


@pytest.mark.parametrize('target', ['/a\nb', '/a\r\nX: y', '/\t/evil.example', '/a\x00', '/a\x7f', '/a\x85'])
def test_next_with_control_chars(client, entra, target):
    assert sso(client, entra, target) == '/'


def test_error_detail_has_no_control_chars():
    import oidc_client
    assert str(oidc_client.OidcError('token', 'a\x1b[31m\x7f\x85\x9b31mb\nc')) == 'a [31m 31mb c'


def test_unreadable_config_logged_once(client, entra, caplog, monkeypatch):
    import oidc_client
    monkeypatch.setitem(oidc_client._state, 'unreadable', None)

    def warnings():
        caplog.clear()
        for _ in range(3):
            assert client.get('/login').status_code == 200
        return caplog.text.count('nepodarilo sa načítať')
    entra.file.write_bytes(b'OIDC_CLIENT_ID=\xff\n')
    assert (warnings(), warnings()) == (1, 0)
    entra.conf()
    assert warnings() == 0 and oidc_client.active(True)
    entra.file.write_bytes(b'OIDC_CLIENT_ID=\xff\n')
    assert (warnings(), warnings()) == (1, 0)
