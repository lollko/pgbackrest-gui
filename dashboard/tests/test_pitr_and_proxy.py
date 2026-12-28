"""interaktívny prepočet obnovy na cieľový čas (PITR) a generátor bezpečného príkazu."""
import os
import sys
import time

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'app'))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

DAY, H = 86400, 3600


def seg(log, s, tli=1):
    return f'{tli:08X}{log:08X}{s:08X}'


def _wal(root, stanza, aid, names, mtime0):
    for i, n in enumerate(names):
        d = root / 'archive' / stanza / aid / n[:16]
        d.mkdir(parents=True, exist_ok=True)
        f = d / f'{n}-{"a" * 40}.zst'
        f.write_bytes(b'')
        os.utime(f, (mtime0 + i * 60, mtime0 + i * 60))


def _bk(label, btype, stop, *, start_seg=None, error=False, size=1000):  # noqa: PLR0913
    return {'label': label, 'type': btype, 'error': error,
            'timestamp': {'start': stop - 60, 'stop': stop},
            'info': {'size': size, 'delta': size // 2, 'repository': {'delta': size // 3}},
            'archive': {'start': start_seg, 'stop': start_seg}}


def test_evaluate_target_valid(tmp_path):
    import recovery_logic
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1), seg(1, 2), seg(1, 3)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {
        'name': 'st',
        'archive': [{'id': '17-1', 'min': names[0], 'max': names[-1]}],
        'backup': [
            _bk('f1', 'full', t0 + 60, start_seg=names[0], size=10_000_000),
            _bk('i1', 'incr', t0 + 120, start_seg=names[2], size=2_000_000),
        ]
    }
    # Cieľový čas je t0 + 150 (po i1, pred koncom archívu t0 + 180)
    target = t0 + 150
    res = recovery_logic.evaluate_target(raw, target, repo_path=str(tmp_path))
    assert res['valid'] is True
    assert res['base_backup']['label'] == 'i1'
    assert res['base_backup']['type'] == 'incr'
    assert res['target_action'] == 'pause'
    assert res['delta'] is True
    assert 'sudo -u postgres pgbackrest --stanza=st --type=time --target=' in res['command']
    assert '--target-action=pause --delta restore' in res['command']
    assert res['rto']['total_s'] >= 0


def test_evaluate_target_before_earliest(tmp_path):
    import recovery_logic
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {
        'name': 'st',
        'archive': [{'id': '17-1'}],
        'backup': [_bk('f1', 'full', t0 + 60, start_seg=names[0])]
    }
    res = recovery_logic.evaluate_target(raw, t0 + 10, repo_path=str(tmp_path))
    assert res['valid'] is False
    assert res['code'] == 'BEFORE_EARLIEST'
    assert 'pred najstarším' in res['reason']


def test_evaluate_target_after_latest(tmp_path):
    import recovery_logic
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {
        'name': 'st',
        'archive': [{'id': '17-1'}],
        'backup': [_bk('f1', 'full', t0 + 60, start_seg=names[0])]
    }
    res = recovery_logic.evaluate_target(raw, t0 + 500, repo_path=str(tmp_path))
    assert res['valid'] is False
    assert res['code'] == 'AFTER_LATEST'
    assert 'novší ako posledný' in res['reason']


def test_evaluate_target_in_gap(tmp_path):
    import recovery_logic
    t0 = int(time.time()) - DAY
    # 0, 1 ... diera 2-4 ... 5, 6
    names = [seg(1, 0), seg(1, 1), seg(1, 5), seg(1, 6)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {
        'name': 'st',
        'archive': [{'id': '17-1'}],
        'backup': [
            _bk('f1', 'full', t0 + 30, start_seg=names[0]),
            _bk('i1', 'incr', t0 + 130, start_seg=names[2]),
        ]
    }
    # Diera je medzi t0 + 60 a t0 + 120
    res = recovery_logic.evaluate_target(raw, t0 + 90, repo_path=str(tmp_path))
    assert res['valid'] is False
    assert res['code'] in ('IN_GAP', 'BEFORE_EARLIEST')


def test_evaluate_target_options_and_command(tmp_path):
    import recovery_logic
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {
        'name': 'st',
        'archive': [{'id': '17-1'}],
        'backup': [_bk('f1', 'full', t0 + 30, start_seg=names[0])]
    }
    res = recovery_logic.evaluate_target(raw, t0 + 45, target_action='promote', delta=False, repo_path=str(tmp_path))
    assert res['valid'] is True
    assert res['target_action'] == 'promote'
    assert res['delta'] is False
    assert '--target-action=promote' in res['command']
    assert '--delta' not in res['command']


def test_recovery_evaluate_endpoint(logged_in, monkeypatch, tmp_path):
    import recovery_logic
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {
        'name': 'st',
        'archive': [{'id': '17-1'}],
        'backup': [_bk('f1', 'full', t0 + 30, start_seg=names[0])]
    }
    monkeypatch.setattr(recovery_logic, 'get_pgbr_info', lambda: [raw])
    monkeypatch.setattr(recovery_logic, 'REPO_PATH', str(tmp_path))

    # Neplatná stanza
    assert logged_in.get('/api/recovery/evaluate?stanza=a;b&target=100').status_code == 400
    # Chýbajúci target
    assert logged_in.get('/api/recovery/evaluate?stanza=st').status_code == 400
    # Neexistujúca stanza
    assert logged_in.get('/api/recovery/evaluate?stanza=other&target=100').status_code == 404

    # Platné volanie
    res = logged_in.get(f'/api/recovery/evaluate?stanza=st&target={t0 + 45}')
    assert res.status_code == 200
    data = res.get_json()
    assert data['valid'] is True
    assert data['base_backup']['label'] == 'f1'
    assert 'pgbackrest --stanza=st' in data['command']


def test_recovery_evaluate_target_nan(logged_in, monkeypatch, tmp_path):
    import recovery_logic
    names = [seg(1, 0), seg(1, 1)]
    _wal(tmp_path, 'st', '17-1', names, int(time.time()) - DAY)
    raw = {'name': 'st', 'archive': [{'id': '17-1'}], 'backup': [_bk('f1', 'full', int(time.time()) - DAY + 30, start_seg=names[0])]}
    monkeypatch.setattr(recovery_logic, 'get_pgbr_info', lambda: [raw])
    monkeypatch.setattr(recovery_logic, 'REPO_PATH', str(tmp_path))

    # target=nan aj target=inf vracajú 400
    res = logged_in.get('/api/recovery/evaluate?stanza=st&target=nan')
    assert res.status_code == 400
    assert res.get_json()['code'] == 'INVALID_TIMESTAMP'

    res_inf = logged_in.get('/api/recovery/evaluate?stanza=st&target=inf')
    assert res_inf.status_code == 400


def test_evaluate_target_command_has_timezone(tmp_path):
    import re
    import recovery_logic
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {'name': 'st', 'archive': [{'id': '17-1'}], 'backup': [_bk('f1', 'full', t0 + 30, start_seg=names[0])]}
    res = recovery_logic.evaluate_target(raw, t0 + 45, repo_path=str(tmp_path))
    assert res['valid'] is True
    # --target="YYYY-MM-DD HH:MM:SS+HH:MM"
    m = re.search(r'--target="(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2})"', res['command'])
    assert m is not None, f"Chýba timezone offset v príkaze: {res['command']}"


def test_evaluate_target_uses_get_cache(monkeypatch, tmp_path):
    import recovery_logic
    recovery_logic._cache.clear()
    calls = []
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {'name': 'st', 'archive': [{'id': '17-1'}], 'backup': [_bk('f1', 'full', t0 + 30, start_seg=names[0])]}
    monkeypatch.setattr(recovery_logic, 'get_pgbr_info', lambda: [raw])
    monkeypatch.setattr(recovery_logic, 'REPO_PATH', str(tmp_path))

    orig_build = recovery_logic.build

    def tracking_build(*args, **kwargs):
        calls.append(1)
        return orig_build(*args, **kwargs)
    monkeypatch.setattr(recovery_logic, 'build', tracking_build)

    # Prvé volanie zavolá build()
    res1 = recovery_logic.evaluate_target_for_stanza('st', t0 + 45)
    assert res1['valid'] is True
    assert len(calls) == 1

    # Druhé volanie použije cache get() a nezavolá build() znova
    res2 = recovery_logic.evaluate_target_for_stanza('st', t0 + 45)
    assert res2['valid'] is True
    assert len(calls) == 1



def test_recovery_endpoint_with_real_wal_files(logged_in, monkeypatch, tmp_path):
    """/api/recovery so skutočnými WAL súbormi — build() drží v cache interné
    polia (_segs má tuple kľúče) a jsonify na nich padal s 500."""
    import recovery_logic
    recovery_logic._cache.clear()
    t0 = int(time.time()) - DAY
    names = [seg(1, 0), seg(1, 1), seg(1, 2)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {'name': 'st', 'archive': [{'id': '17-1'}],
           'backup': [_bk('f1', 'full', t0 + 30, start_seg=names[0])]}
    monkeypatch.setattr(recovery_logic, 'get_pgbr_info', lambda: [raw])
    monkeypatch.setattr(recovery_logic, 'REPO_PATH', str(tmp_path))
    res = logged_in.get('/api/recovery?stanza=st')
    assert res.status_code == 200
    data = res.get_json()
    assert data['available'] is True and data['segments'] == 3
    assert not [k for k in data if k.startswith('_')]
    # interné polia ostali v cache pre /api/recovery/evaluate
    assert '_segs' in recovery_logic.get('st')
    assert logged_in.get(f'/api/recovery/evaluate?stanza=st&target={t0 + 45}').status_code == 200
    recovery_logic._cache.clear()


# ---------- rate limit za HAProxy ----------
def _limiter_on(app_module):
    app_module.limiter.enabled = True
    app_module.limiter.reset()


def test_trusted_proxy_client_ip(app_module, monkeypatch):
    import extensions
    monkeypatch.setattr(extensions, 'TRUSTED_PROXIES', frozenset({'10.0.0.5'}))
    app = app_module.app
    with app.test_request_context('/', environ_base={'REMOTE_ADDR': '10.0.0.5'},
                                  headers={'X-Forwarded-For': '6.6.6.6, 192.168.1.20'}):
        assert extensions.client_ip() == '192.168.1.20'          # poslednú pripísala HAProxy
    with app.test_request_context('/', environ_base={'REMOTE_ADDR': '10.9.9.9'},
                                  headers={'X-Forwarded-For': '1.2.3.4'}):
        assert extensions.client_ip() == '10.9.9.9'              # priamo na :8080 — hlavičke neverí


def test_login_limit_per_real_client_and_only_failures(client, app_module, monkeypatch):
    import extensions
    from conftest import PASSWORD
    monkeypatch.setattr(extensions, 'TRUSTED_PROXIES', frozenset({'127.0.0.1'}))
    _limiter_on(app_module)
    try:
        bad = {'X-Forwarded-For': '192.168.66.6'}
        codes = [client.post('/login', data={'username': f'u{i}', 'password': 'x'}, headers=bad).status_code
                 for i in range(31)]
        assert codes[-1] == 429                                  # útočník narazil
        ok = client.post('/login', data={'username': 'admin', 'password': PASSWORD},
                         headers={'X-Forwarded-For': '192.168.1.20'})
        assert ok.status_code == 302                             # iný klient za tou istou HAProxy nie
    finally:
        app_module.limiter.enabled = False


def test_unauth_requests_dont_spend_action_limit(client, app_module, monkeypatch):
    import extensions
    from conftest import PASSWORD
    monkeypatch.setattr(extensions, 'TRUSTED_PROXIES', frozenset())
    _limiter_on(app_module)
    try:
        for _ in range(6):
            assert client.post('/api/check', json={'stanza': 'prod-pg01'}).status_code == 401
        client.post('/login', data={'username': 'admin', 'password': PASSWORD})
        monkeypatch.setattr('routes_api.subprocess.run', lambda *a, **k: type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})())
        assert client.post('/api/check', json={'stanza': 'prod-pg01'}).status_code != 429
        assert all(client.get('/healthz').status_code == 200 for _ in range(205))   # /healthz bez limitu
    finally:
        app_module.limiter.enabled = False


def test_action_limit_blocks_logged_in_user_and_caps_anonymous(client, app_module, monkeypatch):
    """deduct_when nesmie vypnúť blokovanie: prihlásený narazí na 5/min, anonym na strop 60/min."""
    import extensions
    from conftest import PASSWORD
    monkeypatch.setattr(extensions, 'TRUSTED_PROXIES', frozenset())
    monkeypatch.setattr('routes_api.subprocess.run',
                        lambda *a, **k: type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})())
    _limiter_on(app_module)
    try:
        anon = [client.post('/api/check', json={'stanza': 'prod-pg01'}).status_code for _ in range(61)]
        assert anon[:60] == [401] * 60 and anon[60] == 429
        app_module.limiter.reset()
        client.post('/login', data={'username': 'admin', 'password': PASSWORD})
        codes = [client.post('/api/check', json={'stanza': 'prod-pg01'}).status_code for _ in range(6)]
        assert codes[:5] == [200] * 5 and codes[5] == 429
    finally:
        app_module.limiter.enabled = False
