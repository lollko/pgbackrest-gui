"""Prihlásenie cez Microsoft bez siete: falošná Entra (oidc_client._http) vydáva
skutočne podpísané id_tokeny, AD je FakeAD z test_ldap."""
import base64
import hashlib
import json
import os
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from conftest import APP_DIR
from test_ldap import DN, ad  # noqa: F401 -- fixture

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


def test_state_goes_to_service_log(entra, caplog):
    import oidc_client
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
