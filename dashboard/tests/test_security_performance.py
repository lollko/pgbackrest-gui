"""bezpečnostné a výkonové opravy — zjednotenie auto-plánov, DoS ochrana v login rate limiteri,
I/O cache pre _dir_size, CSRF validácia X-Forwarded-Host, detect_stanza_env v common.py.
"""
import os
import sys
import time

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'app'))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)


def test_detect_stanza_env_common_and_reexport():
    import common
    import scheduler_logic

    # Overenie v common.py
    assert common.NONPROD_ENVS == ('test', 'devl', 'qa', 'ta')
    assert common.detect_stanza_env('prod-pg01') == 'prod'
    assert common.detect_stanza_env('test-pg01') == 'test'
    assert common.detect_stanza_env('dev-pg01') == 'devl'
    assert common.detect_stanza_env('qa-pg01') == 'qa'
    assert common.detect_stanza_env('ta-pg01') == 'ta'
    assert common.detect_stanza_env('abc') == 'nonprod'
    assert common.detect_stanza_env('misc-pg01') == 'nonprod'

    assert common.detect_stanza_env('billing_test') == 'test'
    assert common.detect_stanza_env('latest-pg01') == 'nonprod'      # len celé slovo

    # Spätná kompatibilita re-exportu zo scheduler_logic.py
    assert scheduler_logic.detect_stanza_env is common.detect_stanza_env
    assert scheduler_logic.NONPROD_ENVS is common.NONPROD_ENVS


def test_detect_stanza_env_custom_regex(monkeypatch):
    import common
    monkeypatch.setenv('STANZA_ENV_REGEX', r'^srv([ptdqa])db')
    assert common.detect_stanza_env('srvpdb01') == 'prod'
    assert common.detect_stanza_env('srvtdb01') == 'test'
    assert common.detect_stanza_env('prod-pg01') == 'nonprod'
    for bad in ('^srv', '('):                                       # bez skupiny / neplatný
        monkeypatch.setenv('STANZA_ENV_REGEX', bad)
        assert common.detect_stanza_env('srvpdb01') == 'nonprod'


def test_unified_auto_plans_prod_vs_nonprod():
    from routes_schedules import _compute_default_plans

    # Nonprod stanzy nesmú dostať INCR plán (len full a diff)
    nonprod_plans = _compute_default_plans('test-pg01', [])
    nonprod_types = [p['type'] for p in nonprod_plans]
    assert 'full' in nonprod_types
    assert 'diff' in nonprod_types
    assert 'incr' not in nonprod_types
    assert len(nonprod_plans) == 2

    # Prod stanzy dostávajú full, diff aj incr (každé 2 h)
    prod_plans = _compute_default_plans('prod-pg01', [])
    prod_types = [p['type'] for p in prod_plans]
    assert 'full' in prod_types
    assert 'diff' in prod_types
    assert 'incr' in prod_types
    assert len(prod_plans) == 3

    incr_plan = next(p for p in prod_plans if p['type'] == 'incr')
    m, h = incr_plan['cron'].split()[:2]
    assert h in ('0-23/2', '1-23/2') and 0 <= int(m) <= 59


def test_auto_schedule_and_reconcile(monkeypatch, env):
    import routes_schedules
    from scheduler_logic import load_schedules, save_schedules

    save_schedules([])
    info = [
        {'name': 'prod-pg01'},  # prod
        {'name': 'test-pg01'},  # nonprod
    ]
    monkeypatch.setattr(routes_schedules, 'get_pgbr_info', lambda: info)

    routes_schedules.auto_reconcile_schedules()
    scheds = load_schedules()

    prod_types = {s['type'] for s in scheds if s['stanza'] == 'prod-pg01'}
    nonprod_types = {s['type'] for s in scheds if s['stanza'] == 'test-pg01'}

    assert prod_types == {'full', 'diff', 'incr'}
    assert nonprod_types == {'full', 'diff'}


def test_login_rate_limit_per_user_and_ip(client, app_module):
    """DoS ochrana: prekročenie limitu pre používateľa 'alice' nezablokuje 'bob' z tej istej IP."""
    app_module.limiter.enabled = True
    app_module.limiter.reset()
    try:
        # 10 pokusov pre 'alice' prejde (200)
        alice_codes = [client.post('/login', data={'username': 'alice', 'password': 'wrong'}).status_code
                       for _ in range(10)]
        assert all(c == 200 for c in alice_codes)

        # 11. pokus pre 'alice' dostane 429
        assert client.post('/login', data={'username': 'alice', 'password': 'wrong'}).status_code == 429

        # Používateľ 'bob' z rovnakej IP NIE JE zablokovaný
        bob_resp = client.post('/login', data={'username': 'bob', 'password': 'wrong'})
        assert bob_resp.status_code == 200
    finally:
        app_module.limiter.enabled = False


def test_csrf_untrusted_x_forwarded_host_rejected(logged_in):
    """Podvrhnutá hlavička X-Forwarded-Host nesmie obísť CSRF validáciu."""
    # Útočník pošle Origin aj podvrhnutý X-Forwarded-Host
    r = logged_in.post('/api/check', json={'stanza': 'x'}, headers={
        'Origin': 'https://attacker.example.com',
        'X-Forwarded-Host': 'attacker.example.com',
    })
    assert r.status_code == 403

    # Dôveryhodný host cez HAProxy prejde CSRF kontrolu (a zastaví sa až na validácii stanzy)
    r_valid = logged_in.post('/api/check', json={'stanza': '../invalid'}, headers={
        'Origin': 'https://pgbackrest.example.com',
        'X-Forwarded-Host': 'pgbackrest.example.com',
    })
    assert r_valid.status_code == 400


def test_dir_size_cache(tmp_path):
    """_dir_size cachuje výsledky a neprechádza disk pri každom volaní."""
    import monitoring_logic

    # Vytvor testovací adresár so súbormi
    d = tmp_path / 'backup_active'
    d.mkdir()
    (d / 'file1.dat').write_bytes(b'x' * 100)
    (d / 'file2.dat').write_bytes(b'y' * 200)

    # Prvé volanie načíta skutočnú veľkosť
    size, count = monitoring_logic._dir_size(str(d))
    assert size == 300
    assert count == 2

    # Pridaj súbor — vďaka cache sa vráti stará hodnota
    (d / 'file3.dat').write_bytes(b'z' * 300)
    size_cached, count_cached = monitoring_logic._dir_size(str(d))
    assert size_cached == 300
    assert count_cached == 2

    # Po simulácii expirácie TTL sa načíta nová hodnota
    monitoring_logic._dir_size_cache[str(d)] = (time.time() - monitoring_logic.DIR_SIZE_CACHE_TTL - 1, (size, count))
    size_fresh, count_fresh = monitoring_logic._dir_size(str(d))
    assert size_fresh == 600
    assert count_fresh == 3


def test_calc_compression():
    """Výpočet pomeru kompresie a percentuálnej úspory miesta zálohy."""
    from routes_api import _calc_compression

    # Typická záloha: 100 GB databáza komprimovaná na 25 GB repo
    b = {
        "info": {
            "size": 100 * 1024**3,
            "delta": 100 * 1024**3,
            "repository": {
                "size": 25 * 1024**3,
                "delta": 25 * 1024**3,
            }
        }
    }
    ratio, saved_pct = _calc_compression(b)
    assert ratio == 4.0
    assert saved_pct == 75

    # Neplatné / nulové hodnoty vracajú (None, None) bez výnimky
    assert _calc_compression({}) == (None, None)
    assert _calc_compression({"info": {"size": 0}}) == (None, None)
    assert _calc_compression({"info": {"size": 100, "repository": {"size": 200}}}) == (None, None)


def test_loadavg_cpu_cores():
    """_read_loadavg vracia cores a korektné percentá zaťaženia vCPU."""
    import routes_server

    data = routes_server._read_loadavg()
    assert 'cores' in data
    assert isinstance(data['cores'], int) and data['cores'] >= 1
    assert 'pct_1m' in data
    assert 'pct_5m' in data
    assert 'pct_15m' in data
    if data['1m'] is not None:
        expected_pct = round((data['1m'] / data['cores']) * 100, 1)
        assert data['pct_1m'] == expected_pct

