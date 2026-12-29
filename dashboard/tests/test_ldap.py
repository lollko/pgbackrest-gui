"""AD prihlásenie (ldap_auth + auth) bez skutočného AD — _service_search a
_user_bind sú nahradené falošným adresárom."""
import re
import time
from datetime import UTC, datetime, timedelta

import pytest

from conftest import PASSWORD

GROUP = 'CN=admins,OU=Groups,DC=corp,DC=example'
DN = 'CN=Jan Novak,OU=Users,DC=corp,DC=example'


NEVER = 2**63 - 1


def filetime(**delta):
    """Teraz + delta v tvare accountExpires (100 ns od 1601-01-01 UTC)."""
    since = datetime.now(UTC) + timedelta(**delta) - datetime(1601, 1, 1, tzinfo=UTC)
    return since // timedelta(microseconds=1) * 10


def not_expired(flt, expires):
    """Vyhodnotí podmienku accountExpires z filtra ako AD; filter bez nej prejde každý."""
    m = re.search(r'\(\|\(!\(accountExpires=\*\)\)\(accountExpires=0\)\(accountExpires>=(\d+)\)\)', flt)
    return not m or expires is None or expires == 0 or expires >= int(m[1])


class FakeAD:
    def __init__(self):
        self.users = {'jan.novak@example.com': {'dn': DN, 'pw': 'ad-heslo', 'admin': True,
                                                   'disabled': False, 'computed': 0, 'expires': None}}
        self.down = False
        self.searches = []
        self.binds = []

    def search(self, base, flt, scope, attributes):
        if self.down:
            import ldap_auth
            raise ldap_auth.LdapUnavailable('server down')
        self.searches.append((base, flt, scope))
        out = []
        for upn, u in self.users.items():
            if scope == 'base' and base != u['dn']:
                continue
            if scope == 'subtree' and f'(userPrincipalName={upn})' not in flt:
                continue
            if not u['admin'] or u['disabled'] or GROUP not in flt:
                continue
            if not not_expired(flt, u['expires']):
                continue
            out.append({'dn': u['dn'], 'attributes': {'displayName': 'Ján Novák',
                                                      'msDS-User-Account-Control-Computed': u['computed']}})
        return out

    def bind(self, dn, pw):
        self.binds.append(dn)
        return any(u['dn'] == dn and u['pw'] == pw for u in self.users.values())


@pytest.fixture
def ad(app_module, monkeypatch):
    import auth
    import ldap_auth
    fake = FakeAD()
    monkeypatch.setattr(ldap_auth, '_service_search', fake.search)
    monkeypatch.setattr(ldap_auth, '_user_bind', fake.bind)
    monkeypatch.setattr(ldap_auth, 'LDAP_ADMIN_GROUP_DN', GROUP)
    monkeypatch.setattr(ldap_auth, 'LDAP_BASE_DN', 'DC=corp,DC=example')
    monkeypatch.setattr(ldap_auth, 'LDAP_UPN_SUFFIX', 'example.com')
    monkeypatch.setattr(auth, 'LDAP_ON', True)
    monkeypatch.setattr(auth, 'AUTH_CONFIGURED', True)
    return fake


def test_escape_and_normalize(app_module):
    import ldap_auth
    assert ldap_auth.escape_filter('a*)(uid=*)\\') == 'a\\2a\\29\\28uid=\\2a\\29\\5c'
    assert ldap_auth.normalize_username('  Jan.Novak@Example.COM ') == 'jan.novak@example.com'
    assert ldap_auth.normalize_username('x\ny') is None and ldap_auth.normalize_username('') is None


def test_config_errors(monkeypatch, app_module):
    import ldap_auth
    monkeypatch.setattr(ldap_auth, 'ENABLED', True)
    monkeypatch.setattr(ldap_auth, 'LDAP_URLS', ['ldap://dc:389'])
    monkeypatch.setattr(ldap_auth, 'LDAP_BIND_PASSWORD', '')
    errs = ' '.join(ldap_auth.config_errors())
    assert 'ldaps://' in errs and 'LDAP_BIND_PASSWORD' in errs


def test_ad_login_ok_with_short_name(client, ad):
    r = client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'})
    assert r.status_code == 302
    assert client.get('/api/schedules').status_code == 200
    page = client.get('/').get_data(as_text=True)
    assert 'Ján Novák' in page


@pytest.mark.parametrize('user,pw', [
    ('jan.novak@example.com', ''),            # prázdne heslo = AD "unauthenticated bind" úspech!
    ('jan.novak@example.com', 'zle'),
    ('nikto@example.com', 'ad-heslo'),
    ('*', 'ad-heslo'),                           # injection: * nesmie nájsť ľubovoľného používateľa
])
def test_ad_login_rejected(client, ad, user, pw):
    r = client.post('/login', data={'username': user, 'password': pw})
    assert r.status_code == 200 and 'nemá prístup' in r.get_data(as_text=True)
    assert client.get('/api/schedules').status_code == 401
    if not pw:
        assert ad.binds == [] and ad.searches == []   # prázdne heslo sa do AD vôbec nepošle


def test_ad_login_not_in_group_or_disabled(client, ad):
    ad.users['jan.novak@example.com']['admin'] = False
    assert client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'}).status_code == 200
    ad.users['jan.novak@example.com'].update(admin=True, disabled=True)
    assert client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'}).status_code == 200
    assert ad.binds == []                       # heslo sa neoveruje, kým účet nie je aktívny admin


@pytest.mark.parametrize('expires,ok', [
    (lambda: filetime(minutes=-1), False), (lambda: filetime(days=-400), False),
    (lambda: filetime(minutes=1), True), (lambda: 0, True), (lambda: NEVER, True), (lambda: None, True)],
    ids=['minuta-po', 'rok-po', 'minuta-pred', 'nula', 'nikdy', 'chyba'])
def test_account_expiry(ad, expires, ok):
    import ldap_auth
    ad.users['jan.novak@example.com']['expires'] = expires()
    assert bool(ldap_auth.authenticate('jan.novak', 'ad-heslo')) is ok
    assert bool(ldap_auth.authenticate_sso('jan.novak@example.com')) is ok
    assert ldap_auth.still_allowed(DN) is ok


def test_account_expiring_during_session_logs_out(client, ad, monkeypatch):
    """Čas vo filtri sa počíta pri každej kontrole, nie pri štarte webu."""
    import ldap_auth
    ad.users['jan.novak@example.com']['expires'] = filetime(minutes=30)
    client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'})
    assert client.get('/api/schedules').status_code == 200
    real = time.time
    monkeypatch.setattr(ldap_auth.time, 'time', lambda: real() + 3600)
    assert client.get('/api/schedules').status_code == 401


def test_ad_revocation_logs_out(client, ad, monkeypatch):
    import ldap_auth
    client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'})
    assert client.get('/api/schedules').status_code == 200
    monkeypatch.setattr(ldap_auth, 'LDAP_RECHECK_S', 0)
    ad.users['jan.novak@example.com']['computed'] = 0x10          # zamknutý v AD
    assert client.get('/api/schedules').status_code == 401
    r = client.get('/scheduler')
    assert r.status_code == 302 and 'expired' not in r.headers['Location']  # session už je preč


def test_ad_revocation_redirects_with_reason(client, ad, monkeypatch):
    import ldap_auth
    client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'})
    monkeypatch.setattr(ldap_auth, 'LDAP_RECHECK_S', 0)
    ad.users['jan.novak@example.com']['disabled'] = True
    r = client.get('/scheduler')
    assert r.status_code == 302 and 'expired=1' in r.headers['Location']
    assert 'ukončený' in client.get(r.headers['Location']).get_data(as_text=True)


def test_ad_down_keeps_session_and_breakglass_works(client, ad, monkeypatch):
    import ldap_auth
    client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'})
    monkeypatch.setattr(ldap_auth, 'LDAP_RECHECK_S', 0)
    ad.down = True
    assert client.get('/api/schedules').status_code == 200     # AD výpadok neodhlási
    client.get('/logout')
    r = client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'})
    assert 'nedostupné' in r.get_data(as_text=True)
    r = client.post('/login', data={'username': 'admin', 'password': PASSWORD})   # break-glass
    assert r.status_code == 302 and client.get('/api/schedules').status_code == 200


def test_breakglass_flag_on_every_audit_entry(client, ad, tmp_path, monkeypatch):
    import json

    import audit
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'a.jsonl'))
    client.post('/login', data={'username': 'admin', 'password': PASSWORD})
    client.post('/api/backup', json={'stanza': 'prod-pg01', 'type': 'bogus'})
    client.get('/logout')
    client.post('/login', data={'username': 'jan.novak', 'password': 'ad-heslo'})
    with open(audit.AUDIT_FILE, encoding='utf-8') as f:
        e = [json.loads(x) for x in f]
    assert [(x['action'], x.get('break_glass')) for x in e] == [
        ('auth.login', True), ('backup.start', True), ('auth.logout', True), ('auth.login', None)]
    assert e[-1]['auth'] == 'ldap'
    # jedna session = jedno sid pri prihlásení, akcii aj odhlásení; nová session iné
    assert e[0]['sid'] == e[1]['sid'] == e[2]['sid'] != e[3]['sid']


def test_recheck_due():
    import ldap_auth
    now = time.time()
    assert ldap_auth.recheck_due(now - ldap_auth.LDAP_RECHECK_S - 1, now)
    assert not ldap_auth.recheck_due(now - 5, now)


def test_real_ldap3_unreachable_is_unavailable(app_module, monkeypatch):
    """Skutočná ldap3 cesta (TLS, ServerPool) — zatvorený port nesmie spadnúť
    inou výnimkou ako LdapUnavailable (tá sa v UI ukáže ako „AD nedostupné“)."""
    import ldap_auth
    monkeypatch.setattr(ldap_auth, 'LDAP_URLS', ['ldaps://127.0.0.1:1'])
    monkeypatch.setattr(ldap_auth, 'LDAP_TIMEOUT', 1)
    with pytest.raises(ldap_auth.LdapUnavailable):
        ldap_auth._service_search('DC=x', '(objectClass=user)', 'subtree', ['cn'])
    with pytest.raises(ldap_auth.LdapUnavailable):
        ldap_auth._user_bind('CN=x,DC=x', 'heslo')
    assert ldap_auth.still_allowed('CN=x,DC=x') is None
