"""SK/EN rozhranie: úplnosť prekladov, prepínač jazyka, preklad odpovedí API."""
import ast
import json
import os
import re
from collections import Counter

import jinja2
import pytest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'app'))
TPL_DIR = os.path.join(APP_DIR, 'templates')
JS_DIR = os.path.join(APP_DIR, 'static', 'js')
SK = re.compile('[áäčďéíľĺňóôŕšťúýžÁÄČĎÉÍĽĹŇÓÔŔŠŤÚÝŽ]')
TEMPLATES = sorted(f for f in os.listdir(TPL_DIR) if not f.startswith('guide'))
SCRIPTS = sorted(f for f in os.listdir(JS_DIR) if f != 'i18n-en.js')
JS_CALL = re.compile(r"(?:pbr\.t|translate|\$t)\('((?:[^'\\]|\\.)*)'")
VUE = re.compile(r'\[\[.*?\]\](?!\])', re.S)


def read(*path):
    with open(os.path.join(*path), encoding='utf-8') as f:
        return f.read()


def js_dict():
    src = read(JS_DIR, 'i18n-en.js')
    return json.loads(src[src.index('{'):src.rindex('}') + 1])


def template_keys(name):
    env = jinja2.Environment(extensions=['jinja2.ext.i18n'])  # noqa: S701 -- len extrakcia textov, nič sa nevykresľuje
    env.policies['ext.i18n.trimmed'] = True
    return {k for _, _, k in env.extract_translations(read(TPL_DIR, name))}


@pytest.fixture(autouse=True)
def _app_path(monkeypatch):
    monkeypatch.syspath_prepend(APP_DIR)


@pytest.fixture
def client(app_module):
    app_module.app.config['TESTING'] = True
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        s.update(authenticated=True, auth='local', user='admin', name='admin')
    return c


# ---- úplnosť slovníkov ----

def test_template_texts_have_translation():
    from i18n_en import TEMPLATES as EN
    used = set().union(*(template_keys(f) for f in TEMPLATES))
    assert used - set(EN) == set(), 'chýba preklad v i18n_en.TEMPLATES'
    assert set(EN) - used == set(), 'nepoužité kľúče v i18n_en.TEMPLATES'


def test_js_texts_have_translation():
    used = set()
    for path in [(TPL_DIR, f) for f in TEMPLATES] + [(JS_DIR, f) for f in SCRIPTS]:
        used |= set(JS_CALL.findall(read(*path)))
    en = js_dict()
    assert used - set(en) == set(), 'chýba preklad v i18n-en.js'
    assert set(en) - used == set(), 'nepoužité kľúče v i18n-en.js'


@pytest.mark.parametrize('name', TEMPLATES)
def test_no_slovak_outside_translation(name):
    """Slovenský text v šablóne mimo {% trans %}, _() a $t() by ostal aj v angličtine."""
    src = re.sub(r'<style.*?</style>|<!--.*?-->|\{#.*?#\}|\{% trans %\}.*?\{% endtrans %\}', '', read(TPL_DIR, name), flags=re.S)
    src = re.sub(r"\$t\('[^']*'|_\('[^']*'\)", '', src)
    left = [ln.strip() for ln in src.splitlines() if SK.search(ln)]
    assert not left, left


@pytest.mark.parametrize('name', SCRIPTS)
def test_no_slovak_js_literal_outside_t(name):
    src = JS_CALL.sub('', read(JS_DIR, name))
    src = re.sub(r'/\*.*?\*/|(?<![:\w"\'])//[^\n]*', '', src, flags=re.S)
    left = [m for m in re.findall(r"'[^'\n]*'|\"[^\"\n]*\"|`[^`]*`", src) if SK.search(m)]
    assert not left, left


def test_translations_keep_vue_expressions_tags_and_params():
    from i18n_en import SERVER
    from i18n_en import TEMPLATES as EN
    for sk, en in EN.items():
        assert VUE.findall(sk) == VUE.findall(en), sk
        assert Counter(re.findall(r'<[^>]+>', VUE.sub('', sk))) == Counter(re.findall(r'<[^>]+>', VUE.sub('', en))), sk
    for d in (js_dict(), SERVER):
        for sk, en in d.items():
            assert set(re.findall(r'\{\w+\}', sk)) == set(re.findall(r'\{\w+\}', en)), sk
    for en in [*js_dict().values(), *SERVER.values()]:
        assert not SK.search(en), en


# ---- hlášky servera ----

# texty, ktoré sa v UI nezobrazujú (logy, výnimky pri štarte, interné)
NOT_UI = {
    'app.py': ('Chýba povinná premenná',), 'audit.py': ('…',),
    'auth.py': ('ZABBIX_API_TOKEN', 'neplatný alebo chýbajúci token'),
    'failures_logic.py': (' pgbackrest hlási:',),        # prekladá sa celá veta {cause} pgbackrest hlási: {msg}
    'ldap_auth.py': ('LDAP_URL', 'servisný účet LDAP_BIND_DN'),
    'scheduler_logic.py': ('nikdy nezbehol', 'beží {', ),
    'service_log.py': ('adresár',), 'version.py': ('neznáma',),
}


def server_texts(name):
    """Slovenské literály modulu bez docstringov a volaní loggera; f-string s {x} za každú premennú."""
    tree = ast.parse(read(APP_DIR, name))
    skip = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant):
            skip.add(n.value)
        elif isinstance(n, ast.Call) and re.search(r'log(ger)?\.\w+$|^re\.compile$', ast.unparse(n.func), re.I):
            skip.update(ast.walk(n))
        elif isinstance(n, ast.JoinedStr):
            skip.update(n.values)
    for n in ast.walk(tree):
        if n in skip:
            continue
        text = None
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            text = n.value
        elif isinstance(n, ast.JoinedStr):
            text = ''.join(v.value if isinstance(v, ast.Constant) else '{x}' for v in n.values)
        if text and SK.search(text):
            yield text


@pytest.mark.parametrize('name', sorted(f for f in os.listdir(APP_DIR) if f.endswith('.py') and not f.startswith('i18n')))
def test_server_messages_have_translation(name):
    from i18n import to_english
    ignored = NOT_UI.get(name, ())
    left = [t for t in server_texts(name) if not t.startswith(ignored or ('\0',)) and SK.search(to_english(t.replace('{x}', '7')))]
    assert not left, left


@pytest.mark.parametrize(('sk', 'en'), [
    ('stále beží check, vzdané po 11 pokusoch', 'check is still running, gave up after 11 attempts'),
    ('Záloha sa nespustila: beží iný pgbackrest proces, vzdané po 3 pokusoch.',
     'Backup was not started: another pgbackrest process is running, gave up after 3 attempts.'),
    ('pgbackrest skončil chybou (kód 82). pgbackrest hlási: unable to find a valid repository',
     'pgbackrest ended with an error (code 82). pgbackrest reports: unable to find a valid repository'),
    ('unable to acquire lock', 'unable to acquire lock'),
    ('', ''),
])
def test_to_english(sk, en):
    from i18n import to_english
    assert to_english(sk) == en


# ---- prepínač a odpovede ----

@pytest.mark.parametrize('value', [None, '', 'en', 'de'])
def test_default_is_english(client, monkeypatch, value):
    if value is None:
        monkeypatch.delenv('UI_LANG')
    else:
        monkeypatch.setenv('UI_LANG', value)
    html = client.get('/').get_data(as_text=True)
    assert '<html lang="en">' in html and 'Scheduler' in html
    assert client.get('/api/recovery?stanza=../x').get_json()['error'] == 'invalid stanza name'
    client.set_cookie('pbr_lang', 'sk')          # voľba používateľa má prednosť
    assert '<html lang="sk">' in client.get('/').get_data(as_text=True)


def test_ui_lang_slovak(client):
    html = client.get('/', headers={'Accept-Language': 'en-US'}).get_data(as_text=True)
    assert re.search(r'data-lang="en"[^>]*>ENG</a>', html), 'chýba prepínač'
    assert '<html lang="sk">' in html and 'Plánovač' in html and 'i18n-en.js' not in html


@pytest.mark.parametrize('auto', ['0', '1'])
@pytest.mark.parametrize('path', ['/', '/stanza/x', '/scheduler', '/server', '/report', '/audit', '/guide', '/login'])
def test_english_pages_have_no_slovak(client, monkeypatch, path, auto):
    monkeypatch.setenv('AUTO_PLANS', auto)
    client.set_cookie('pbr_lang', 'en')
    html = client.get(path).get_data(as_text=True)
    assert '<html lang="en">' in html
    assert ('i18n-en.js' in html) == (path != '/login')
    body = re.sub(r"<style.*?</style>|<!--.*?-->|\$t\('[^']*'", '', html, flags=re.S)
    left = [ln.strip() for ln in body.splitlines() if SK.search(ln)]
    assert not left, left


def test_switch_sets_cookie_and_returns(client):
    r = client.get('/lang/en?next=/stanza/abc%3Ff%3Derror')
    assert r.status_code == 302 and r.headers['Location'] == '/stanza/abc?f=error'
    cookie = r.headers['Set-Cookie']
    assert cookie.startswith('pbr_lang=en;') and 'SameSite=Lax' in cookie and 'HttpOnly' in cookie
    assert client.get('/lang/de').status_code == 404


@pytest.mark.parametrize('target', ['//evil.example', 'https://evil.example/', '/\\evil.example', ''])
def test_switch_does_not_redirect_outside(client, target):
    r = client.get('/lang/sk', query_string={'next': target})
    assert r.headers['Location'] == '/'


def test_switch_works_without_login(app_module):
    c = app_module.app.test_client()
    assert c.get('/lang/en?next=/login').status_code == 302
    assert 'Sign in' in c.get('/login').get_data(as_text=True)


def test_unknown_cookie_uses_default(client):
    client.set_cookie('pbr_lang', '../../etc')
    assert '<html lang="sk">' in client.get('/').get_data(as_text=True)


def test_api_error_follows_language(client):
    url = '/api/recovery?stanza=../x'
    assert client.get(url).get_json()['error'] == 'neplatný názov stanzy'
    client.set_cookie('pbr_lang', 'en')
    r = client.get(url)
    assert r.status_code == 400 and r.get_json()['error'] == 'invalid stanza name'


def test_user_text_is_not_translated():
    from i18n import _walk
    data = {'maintenance': {'reason': 'chyba'}, 'reason': 'chyba', 'stanza': 'chyba', 'lines': ['chyba', 'chyba'],
            'checks': {'scheduler': 'nebeží'}, 'reasons': ['nebeží']}
    assert _walk({'lines': ['Súbor neexistuje: /x.log']}) == {'lines': ['The file does not exist: /x.log']}
    assert _walk(data) == {'maintenance': {'reason': 'chyba'}, 'reason': 'error', 'stanza': 'chyba', 'lines': ['chyba', 'chyba'],
                           'checks': {'scheduler': 'not running'}, 'reasons': ['not running']}


# ---- príručka má dve šablóny ----

def test_guides_have_same_structure_and_commands():
    sk, en = read(TPL_DIR, 'guide.html'), read(TPL_DIR, 'guide_en.html')

    def tags(s):
        s = re.sub(r'<!--.*?-->|\{#.*?#\}', '', s, flags=re.S)
        s = re.sub(r"'✓ [^']*' : '[^']*'|aria-label=\"[^\"]*\"", '', s)
        return Counter(re.findall(r'<[a-z][^>]*>', s))

    def commands(s):
        out = []
        for block in re.findall(r'<pre[^>]*><code>(.*?)</code></pre>', s, re.S):
            code = re.sub(r'(:\?)[^}]*\}|(echo ")[^"]*"', r'\1\2', block)     # hlášky pre človeka
            out.append([re.sub(r'\s+#.*|^#(?! SELECT).*', '', ln) for ln in code.splitlines()])
        return out

    assert tags(sk) == tags(en)
    assert commands(sk) == commands(en) and commands(sk)
    # ostatné <code> (cesty, parametre) — poradie sa v preklade môže líšiť
    assert Counter(re.findall(r'<code>([^<]*)</code>', re.sub(r'<pre.*?</pre>', '', sk, flags=re.S))) \
        == Counter(re.findall(r'<code>([^<]*)</code>', re.sub(r'<pre.*?</pre>', '', en, flags=re.S)))


# ---- Zabbix ----

def test_zabbix_template_is_english():
    src = read(APP_DIR, '..', '..', 'zabbix', 'pgbackrest_dashboard_template.yaml')
    assert [ln for ln in src.splitlines() if SK.search(ln)] == []


def test_zabbix_template_null_is_discarded():
    # JAVASCRIPT nepodporuje error_handler: Zabbix ho pri importe zahodí a položka je „Not supported“
    src = read(APP_DIR, '..', '..', 'zabbix', 'pgbackrest_dashboard_template.yaml')
    steps = re.split(r'\n\s*- type: ', src)
    assert not [s for s in steps if s.startswith('JAVASCRIPT') and 'error_handler' in s.split('master_item')[0]]
    assert 'NOT_MATCHES_REGEX' in src


def test_zabbix_messages_follow_ui_lang(client, monkeypatch):
    import auth
    import routes_zabbix as rz
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    monkeypatch.setattr(rz.ldap_health, 'status', lambda: {
        'ok': False, 'checked_age_s': 5,
        'error': 'ldaps://dc01: timeout; servisný účet sa nevie prihlásiť (heslo? zamknutý/vypnutý? expirované heslo?)'})
    monkeypatch.setattr(rz, 'get_zabbix_metrics', lambda: {'overall_status': 'OK', 'stanzas': {'prod-pg01': {'anomaly': {
        'reasons': ['trvala 2 h 0 min, bežne 10 min (12×) — pomalý disk, sieť alebo záťaž DB?']}}}})
    monkeypatch.setattr(rz, 'load_version_health', lambda: {'prod-pg01': {
        'ok': False, 'error': 'pgbackrest check trval viac ako 30s', 'error_kind': 'timeout', 'checked_at': 1}})

    def texts():
        d = client.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).get_json()
        s = d['stanzas']['prod-pg01']
        return [d['ldap_error'], s['backup_anomaly_text'], s['version_error']]
    assert all(SK.search(t) for t in texts()[:2]) and 'trval' in texts()[2]
    monkeypatch.setenv('UI_LANG', 'en')
    en = texts()
    assert not any(SK.search(t) or 'trval' in t for t in en), en
    assert en[0].startswith('ldaps://dc01: timeout; ')
