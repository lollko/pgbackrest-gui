"""zablokované prihlásenia v audite (bez zaplavenia), Zabbix počítadlá, štítok IP klienta."""
import json
import logging
import os
import types

import pytest

from conftest import PASSWORD

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


@pytest.fixture
def guard(app_module, tmp_path, monkeypatch):
    """login_guard s čistým stavom, posúvateľnými hodinami a vlastným audit.jsonl."""
    import audit
    import login_guard
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    clock = [1_000_000.0]
    # len hodiny login_guard (monotonic) — limiter má vlastné hodiny (fixture limiter_on)
    monkeypatch.setattr(login_guard, 'time', types.SimpleNamespace(monotonic=lambda: clock[0]))
    login_guard.reset()
    yield login_guard, clock
    login_guard.reset()


@pytest.fixture
def limiter_on(app_module, monkeypatch):
    """Zapnutý limiter s prázdnym úložiskom a zastavenými hodinami — okno limitu
    neskončí uprostred testu, nech test beží akokoľvek dlho."""
    import limits.storage.memory as mem
    now = mem.time.time()
    monkeypatch.setattr(mem, 'time', types.SimpleNamespace(time=lambda: now))
    app_module.limiter.reset()
    app_module.limiter.enabled = True
    yield app_module.limiter
    app_module.limiter.enabled = False
    app_module.limiter.reset()


def _entries(path):
    try:
        with open(path, encoding='utf-8') as f:
            return [json.loads(x) for x in f]
    except FileNotFoundError:
        return []


def _blocked_in_file(audit_file):
    return [e for e in _entries(audit_file) if e['action'] == 'auth.login' and e['result'] == 'rate_limited']


def test_rate_limited_login_audited_once_per_window(client, guard, limiter_on):
    import audit
    gd, clock = guard
    bad = {'username': 'alice', 'password': 'zle'}
    codes = [client.post('/login', data=bad).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429
    e = _entries(audit.AUDIT_FILE)
    assert [x['result'] for x in e if x['action'] == 'auth.login'].count('denied') == 10
    blocked = _blocked_in_file(audit.AUDIT_FILE)
    assert len(blocked) == 1
    assert blocked[0]['client'] and blocked[0]['user'] == 'alice' and blocked[0]['status'] == 429
    assert 'suppressed' not in blocked[0]
    # prihlasovacia stránka s chybou (HTML 429), nie JSON — test_login_limit_page.py
    r = client.post('/login', data=bad)
    assert r.status_code == 429 and r.mimetype == 'text/html'
    for _ in range(49):
        assert client.post('/login', data=bad).status_code == 429
    assert len(_blocked_in_file(audit.AUDIT_FILE)) == 1          # 50 ďalších: len journal
    clock[0] += gd.FILE_EVERY_S + 1
    assert client.post('/login', data=bad).status_code == 429
    blocked = _blocked_in_file(audit.AUDIT_FILE)
    assert len(blocked) == 2 and blocked[1]['suppressed'] == 50


def _hit(app_module, gd, ip, user='x'):
    with app_module.app.test_request_context('/login', method='POST', environ_base={'REMOTE_ADDR': ip}):
        gd.blocked(user)


def test_rate_limited_global_cap(app_module, guard):
    import audit
    gd, clock = guard
    for i in range(gd.FILE_CAP_PER_H + 20):                         # útočník s mnohými IP
        _hit(app_module, gd, f'10.1.{i // 250}.{i % 250 + 1}', 'x' * 100)
        clock[0] += 1
    blocked = _blocked_in_file(audit.AUDIT_FILE)
    normal = [x for x in blocked if 'message' not in x]
    marks = [x for x in blocked if 'message' in x]
    assert len(normal) == gd.FILE_CAP_PER_H and len(normal[0]['user']) == 64
    # strop dosiahnutý: jedna značka v súbore, ďalšie klienty už nie
    assert len(marks) == 1 and marks[0]['message'] == gd.CAP_MESSAGE and marks[0] == blocked[-1]
    assert len(gd._clients) <= gd.FILE_CAP_PER_H                    # pamäť ohraničená
    clock[0] += 3600
    _hit(app_module, gd, '10.9.9.9')
    assert len(_blocked_in_file(audit.AUDIT_FILE)) == gd.FILE_CAP_PER_H + 2
    assert len(gd._clients) == 1                                    # staré klienty zmazané


def test_rate_limited_journal_throttled(app_module, guard, caplog):
    """Brute force nezahltí journal: najviac 1 riadok 429 za sekundu, počítadlo ráta všetky."""
    gd, clock = guard
    log = logging.getLogger('audit')
    log.addHandler(caplog.handler)
    try:
        for _ in range(200):                                         # v jednej (mockovanej) sekunde
            _hit(app_module, gd, '10.2.0.1')
        lines = [r.getMessage() for r in caplog.records if 'rate_limited' in r.getMessage()]
        assert 1 <= len(lines) <= 2
        assert gd.counts()['login_blocked_5m'] == 200
        clock[0] += gd.JOURNAL_EVERY_S
        _hit(app_module, gd, '10.2.0.2')
        lines = [r.getMessage() for r in caplog.records if 'rate_limited' in r.getMessage()]
        assert '"journal_suppressed": 199' in lines[-1]
    finally:
        log.removeHandler(caplog.handler)


def test_login_counters_for_zabbix(client, guard, limiter_on):
    gd, clock = guard
    limiter_on.enabled = False
    client.post('/login', data={'username': 'admin', 'password': PASSWORD})          # úspech sa nepočíta
    client.get('/logout')
    assert gd.counts() == {'login_failed_5m': 0, 'login_blocked_5m': 0}
    for _ in range(3):
        client.post('/login', data={'username': 'admin', 'password': 'zle'})
    limiter_on.enabled = True
    codes = [client.post('/login', data={'username': 'bob', 'password': 'zle'}).status_code for _ in range(12)]
    assert codes.count(429) == 2
    assert gd.counts() == {'login_failed_5m': 13, 'login_blocked_5m': 2}
    clock[0] += gd.WINDOW_S + 1
    assert gd.counts() == {'login_failed_5m': 0, 'login_blocked_5m': 0}


def test_api_429_not_counted_as_login(client, guard, limiter_on):
    import audit
    gd, _clock = guard
    anon = [client.post('/api/check', json={'stanza': 'prod-pg01'}).status_code for _ in range(61)]
    assert anon[60] == 429
    assert gd.counts()['login_blocked_5m'] == 0
    assert not _blocked_in_file(audit.AUDIT_FILE)


def test_audit_column_label(logged_in):
    html = logged_in.get('/audit').get_data(as_text=True)
    assert 'IP klienta' in html and 'Odkiaľ' not in html


def test_environment_example_trusted_proxies():
    with open(os.path.join(ROOT, 'deploy', 'environment.example'), encoding='utf-8') as f:
        text = f.read()
    assert '#TRUSTED_PROXIES=192.0.2.40' in text and '192.0.2.X' not in text
