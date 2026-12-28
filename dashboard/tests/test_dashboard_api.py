"""/api/dashboard, systémové akcie v audite, kapacita, heatmapa, URL detailu."""
import json
import time
from datetime import datetime

import pytest

DAY = 86400


def _bk(label, btype, start, error=False, repo_delta=100):
    return {'label': label, 'type': btype, 'error': error, 'timestamp': {'start': start, 'stop': start + 60},
            'info': {'size': 1000, 'delta': 500, 'repository': {'size': 400, 'delta': repo_delta}}}


@pytest.fixture
def fresh_audit(app_module, tmp_path, monkeypatch):
    import audit
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    return audit


@pytest.fixture
def fresh_capacity(app_module, tmp_path, monkeypatch):
    import capacity
    monkeypatch.setattr(capacity, 'CAPACITY_FILE', str(tmp_path / 'capacity.jsonl'))
    return capacity


# ---------- /api/dashboard ----------
def test_dashboard_single_call(logged_in, monkeypatch):
    import routes_api
    monkeypatch.setattr(routes_api, 'get_pgbr_info', lambda: [{'name': 'prod-pg01', 'backup': []}])
    r = logged_in.get('/api/dashboard')
    assert r.status_code == 200
    d = r.get_json()
    assert {'info', 'metrics', 'storage', 'health', 'orphans', 'backup_status'} <= d.keys()
    assert d['info'] == [{'name': 'prod-pg01', 'status': None, 'repos': [], 'backup': []}]
    assert 'prod-pg01' in d['backup_status'] and 'checks' in d['health']


def test_dashboard_requires_login(client):
    assert client.get('/api/dashboard').status_code == 401


def test_dashboard_info_down(logged_in, monkeypatch):
    import routes_api
    monkeypatch.setattr(routes_api, 'get_pgbr_info', lambda: None)
    d = logged_in.get('/api/dashboard').get_json()
    assert d['info'] is None and d['orphans'] == []


# ---------- detail stanzy má vlastnú URL ----------
def test_stanza_page(logged_in):
    r = logged_in.get('/stanza/prod-pg01')
    assert r.status_code == 200 and b'data-stanza="prod-pg01"' in r.data
    assert logged_in.get('/stanza/..%2Fetc').status_code == 404
    assert b'data-stanza=""' in logged_in.get('/').data


def test_stanza_page_requires_login(client):
    assert client.get('/stanza/prod-pg01').status_code == 302


# ---------- audit: systémové akcie ----------
def test_system_record_and_actor_filter(fresh_audit, logged_in):
    audit = fresh_audit
    audit.system('backup.finished', 'error', stanza='a', type='incr', trigger='plan', rc=82)
    audit.record('backup.start', 'ok', user='jan', auth='ldap', stanza='a')
    sys_only, _ = audit.query(10, 0, {'actor': 'system'})
    users, _ = audit.query(10, 0, {'actor': 'user'})
    assert [e['action'] for e in sys_only] == ['backup.finished']
    assert sys_only[0]['user'] == 'system' and sys_only[0]['auth'] == 'system' and sys_only[0]['rc'] == 82
    assert [e['action'] for e in users] == ['backup.start', 'auth.login']     # login z fixture logged_in
    d = logged_in.get('/api/audit?actor=system').get_json()
    assert [e['action'] for e in d['entries']] == ['backup.finished']


def test_spawn_backup_records_result(fresh_audit, monkeypatch, fake_popen):
    import scheduler_logic
    fake_popen.rc = 82
    threads = []
    real_thread = scheduler_logic.threading.Thread

    def thread(**kw):
        t = real_thread(**kw)
        threads.append(t)
        return t
    monkeypatch.setattr(scheduler_logic.threading, 'Thread', thread)
    scheduler_logic.spawn_backup('a', 'full', 'manual', user='jan')
    for t in threads:
        t.join(5)
    e = fresh_audit.query(10, 0, {'action': 'backup.finished'})[0][0]
    assert (e['result'], e['rc'], e['trigger'], e['by'], e['type']) == ('error', 82, 'manual', 'jan', 'full')
    assert 'duration_s' in e and 'started' in e


def test_backup_task_skip_is_audited(fresh_audit, monkeypatch):
    import scheduler_logic
    monkeypatch.setattr(scheduler_logic, 'stanza_blockers',
                        lambda _s: [{'command': 'backup', 'stanza': 'a', 'type': 'full'}])
    scheduler_logic.run_backup_task('a', 'diff')
    e = fresh_audit.query(10, 0, {})[0][0]
    assert (e['action'], e['result'], e['stanza']) == ('backup.skipped', 'skipped', 'a')


def test_verify_task_records_result(fresh_audit, monkeypatch, env):
    import scheduler_logic
    monkeypatch.setattr(scheduler_logic, 'stanza_blockers', lambda _s: [])
    monkeypatch.setattr(scheduler_logic, 'record_verify_result', lambda *_a: None)
    monkeypatch.setattr(scheduler_logic.subprocess, 'run',
                        lambda *a, **k: type('R', (), {'returncode': 0})())
    scheduler_logic.run_verify_task('prod-pg01', trigger='catchup')
    e = fresh_audit.query(10, 0, {'action': 'verify.'})[0][0]
    assert (e['action'], e['result'], e['trigger']) == ('verify.finished', 'ok', 'catchup')


# ---------- kapacita ----------
def _write_samples(cap, now, *, days=10, per_day=5e9):
    used0, total = 1e12, 2e12
    with open(cap.CAPACITY_FILE, 'w', encoding='utf-8') as f:
        for h in range(days * 24, -1, -1):
            ts = now - h * 3600
            used = used0 + per_day * (days * 24 - h) / 24
            s = {'ts': ts, 'total': total, 'used': used, 'free': total - used}
            if h % 24 == 0:
                s['stanzas'] = {'a': int(1e9 + (days * 24 - h) * 1e7), 'b': int(5e8)}
            f.write(json.dumps(s) + '\n')


def test_trend_and_forecast(fresh_capacity):
    cap, now = fresh_capacity, time.time()
    _write_samples(cap, now)
    samples = cap.load(now=now)
    assert cap.trend(samples, now) == pytest.approx(5e9, rel=0.01)
    f = cap.forecast(samples, free=5e11, now=now)
    assert f['method'] == 'trend' and f['days_left'] == pytest.approx(100, rel=0.02)
    assert f['full_date'] == datetime.fromtimestamp(now + f['days_left'] * DAY).strftime('%Y-%m-%d')


def test_forecast_flat_and_too_short(fresh_capacity):
    cap, now = fresh_capacity, time.time()
    _write_samples(cap, now, per_day=0)
    assert cap.forecast(cap.load(now=now), free=5e11, now=now)['days_left'] is None
    short = [{'ts': now - i * 600, 'used': 1e12 + i} for i in range(10, 0, -1)]      # < 1 deň histórie
    assert cap.trend(short, now) is None


def test_growth_uses_daily_stanza_sizes(fresh_capacity):
    cap, now = fresh_capacity, time.time()
    _write_samples(cap, now)
    g = cap.growth(cap.load(now=now), 7, now)
    assert g['a'] == pytest.approx(7 * 24 * 1e7, rel=0.01) and g['b'] == 0


def test_sample_writes_stanzas_once_a_day(fresh_capacity, monkeypatch, env):
    import monitoring_logic as ml
    cap = fresh_capacity
    (env / 'repo').mkdir(exist_ok=True)
    monkeypatch.setattr(ml, 'get_pgbr_info', lambda: [{'name': 'a', 'backup': [_bk('x', 'full', 1, repo_delta=300)]}])
    now = time.time()
    first = cap.sample(now - 7200)
    second = cap.sample(now - 3600)
    assert first['stanzas'] == {'a': 300} and 'stanzas' not in second
    assert len(cap.load(now=now)) == 2


def test_trim_drops_old_samples(fresh_capacity, monkeypatch):
    cap, now = fresh_capacity, time.time()
    monkeypatch.setattr(cap, 'CAPACITY_KEEP_DAYS', 5)
    _write_samples(cap, now, days=10)
    cap._trim(now)
    samples = cap.load(now=now)
    assert samples and min(s['ts'] for s in samples) >= now - 5 * DAY


def test_capacity_endpoint(logged_in, fresh_capacity, env, monkeypatch):
    import monitoring_logic as ml
    (env / 'repo').mkdir(exist_ok=True)
    monkeypatch.setattr(ml, 'get_pgbr_info', lambda: [{'name': 'a', 'backup': [_bk('x', 'full', 1, repo_delta=300)]},
                                                      {'name': 'b', 'backup': []}])
    _write_samples(fresh_capacity, time.time())
    d = logged_in.get('/api/capacity?days=7').get_json()
    assert {'disk', 'samples', 'forecast', 'stanzas', 'history_days'} <= d.keys()
    assert [s['name'] for s in d['stanzas']] == ['a', 'b'] and d['stanzas'][0]['size'] == 300
    assert len(d['samples']) <= fresh_capacity.MAX_POINTS
    assert d['samples'][0][0] >= time.time() - 7 * DAY - 5


def test_zabbix_has_days_left(client, monkeypatch, env):
    import auth
    import routes_zabbix
    (env / 'repo').mkdir(exist_ok=True)
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    monkeypatch.setattr(routes_zabbix.capacity, 'days_left', lambda now=None: 42.25)
    d = client.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).get_json()
    assert d['repo_disk_days_left'] == 42.2 or d['repo_disk_days_left'] == 42.3


# ---------- heatmapa ----------
def test_build_timeline(fresh_audit):
    import timeline_logic
    now = datetime(2026, 9, 30, 12, 0).timestamp()
    d1 = datetime(2026, 9, 29, 3, 0).timestamp()
    d3 = datetime(2026, 9, 27, 3, 0).timestamp()
    info = [{'name': 'a', 'backup': [_bk('f', 'full', d3), _bk('i1', 'incr', d1), _bk('i2', 'incr', d1 + 3600, error=True)]}]
    with open(fresh_audit.AUDIT_FILE, 'w', encoding='utf-8') as f:
        f.write(json.dumps({'ts': now - 100, 'action': 'backup.finished', 'result': 'error', 'user': 'system',
                            'auth': 'system', 'stanza': 'a', 'started': d1 + 7200}) + '\n')
    t = timeline_logic.build(info, 7, now)
    assert t['days'][-1] == '2026-09-30' and len(t['days']) == 7
    cells = dict(zip(t['days'], t['stanzas']['a'], strict=True))
    assert cells['2026-09-27'] == [1, 0, 0, 0, 0]
    assert cells['2026-09-29'] == [0, 0, 2, 1, 1]
    assert cells['2026-09-30'] == [0, 0, 0, 0, 0]
    assert t['oldest']['a'] == d3


def test_timeline_endpoint(fresh_audit, logged_in, monkeypatch):
    import timeline_logic
    monkeypatch.setattr(timeline_logic, 'get_pgbr_info', lambda: [{'name': 'a', 'backup': []}])
    monkeypatch.setitem(timeline_logic._cache, 'key', None)
    d = logged_in.get('/api/timeline?days=14').get_json()
    assert len(d['days']) == 14 and d['stanzas']['a'] == [[0, 0, 0, 0, 0]] * 14
