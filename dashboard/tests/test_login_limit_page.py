"""limit prihlásenia (429) vráti prihlasovaciu stránku s chybou, nie surový JSON."""
from test_login_guard import guard, limiter_on  # noqa: F401 — pytest fixtures

BAD = {'username': 'alice', 'password': 'zle'}
MSG = 'Príliš veľa neúspešných pokusov o prihlásenie — skús to znova o minútu.'


def test_login_429_renders_login_page(client, guard, limiter_on):  # noqa: F811
    gd, _clock = guard
    codes = [client.post('/login', data=BAD).status_code for _ in range(10)]
    assert codes == [200] * 10
    r = client.post('/login', data=BAD)
    html = r.get_data(as_text=True)
    assert r.status_code == 429 and r.mimetype == 'text/html'
    assert r.headers['Retry-After'] == '60'
    assert '<form' in html and 'name="password"' in html and MSG in html
    assert '"status"' not in html and '"output"' not in html
    # bezpečnostné hlavičky (after_request) platia aj pre odpoveď z errorhandlera
    assert r.headers['X-Frame-Options'] == 'DENY'
    assert "frame-ancestors 'none'" in r.headers['Content-Security-Policy']
    # audit + Zabbix počítadlo: presne 1 zablokovaný pokus
    assert gd.counts() == {'login_failed_5m': 10, 'login_blocked_5m': 1}


def test_login_429_keeps_next(client, guard, limiter_on):  # noqa: F811
    for _ in range(10):
        client.post('/login?next=/stanza/x', data=BAD)
    r = client.post('/login?next=/stanza/x', data=BAD)
    assert r.status_code == 429
    html = r.get_data(as_text=True)
    assert 'action="/login?next=/stanza/x"' in html


def test_login_get_429_generic_message(client, guard, limiter_on):  # noqa: F811
    gd, _clock = guard
    codes = [client.get('/login').status_code for _ in range(201)]
    assert codes[:200] == [200] * 200 and codes[200] == 429
    html = client.get('/login').get_data(as_text=True)
    assert 'Príliš veľa požiadaviek — skús to znova o minútu.' in html and MSG not in html
    assert gd.counts() == {'login_failed_5m': 0, 'login_blocked_5m': 0}


def test_api_429_stays_json(client, guard, limiter_on):  # noqa: F811
    anon = [client.post('/api/check', json={'stanza': 'prod-pg01'}) for _ in range(61)]
    r = anon[60]
    assert r.status_code == 429 and r.mimetype == 'application/json'
    assert r.get_json() == {'status': 'ERROR', 'output': 'Príliš veľa požiadaviek — počkaj chvíľu'}


def test_login_error_escaped(app_module):
    import auth
    with app_module.app.test_request_context('/login'):
        html = auth.render_login('<script>x</script>')
    assert '<script>x</script>' not in html and '&lt;script&gt;x&lt;/script&gt;' in html
