"""nezvyčajné zálohy, odhad obnovy (RTO), poznámka k záloze, náhľad expire."""
import subprocess

import pytest

H, GB = 3600, 1024 ** 3


def _bk(label, btype, stop, dur, delta, *, size=None, error=False, archive=None):  # noqa: PLR0913
    return {'label': label, 'type': btype, 'error': error, 'timestamp': {'start': stop - dur, 'stop': stop},
            'info': {'delta': delta, 'size': size if size is not None else delta}, 'archive': archive or {}}


# ---------- nezvyčajné zálohy ----------
def test_anomaly_big_incr_and_slow_full(app_module):
    import anomaly_logic
    t = 1_000_000
    bks = [_bk(f'i{i}', 'incr', t + i * H, 60, 200 * 1024 ** 2) for i in range(6)]
    bks.append(_bk('big', 'incr', t + 10 * H, 60, 5 * GB))                  # 25× väčší
    bks += [_bk(f'f{i}', 'full', t + i * 7 * 24 * H, 1800, 100 * GB) for i in range(4)]
    bks.append(_bk('slow', 'full', t + 40 * 24 * H, 3 * H, 100 * GB))      # 6× dlhší
    found = anomaly_logic.detect(bks)
    assert set(found) == {'big', 'slow'}
    assert '26×' in found['big']['reasons'][0] and 'trvala 3 h' in found['slow']['reasons'][0]
    assert anomaly_logic.latest(bks)['label'] == 'slow'


def test_anomaly_ignores_small_and_short_history(app_module):
    import anomaly_logic
    t = 1_000_000
    tiny = [_bk(f'i{i}', 'incr', t + i * H, 10, 1024 ** 2) for i in range(5)]
    tiny.append(_bk('x', 'incr', t + 9 * H, 10, 50 * 1024 ** 2))           # 50× ale len 50 MB
    assert anomaly_logic.detect(tiny) == {}
    assert anomaly_logic.detect([_bk('a', 'full', t, 60, GB), _bk('b', 'full', t + H, 60, 50 * GB)]) == {}


def test_anomaly_small_full(app_module):
    import anomaly_logic
    t = 1_000_000
    bks = [_bk(f'f{i}', 'full', t + i * H, 600, 10 * GB, size=100 * GB) for i in range(3)]
    bks.append(_bk('small', 'full', t + 9 * H, 600, 10 * GB, size=30 * GB))
    assert 'zmazané dáta' in anomaly_logic.detect(bks)['small']['reasons'][0]


def test_anomaly_in_zabbix_metrics(client, monkeypatch):
    import auth
    import monitoring_logic
    import routes_zabbix
    t = 1_000_000
    bks = [_bk(f'i{i}', 'incr', t + i * H, 60, 200 * 1024 ** 2) for i in range(6)]
    bks.append(_bk('big', 'incr', t + 10 * H, 60, 5 * GB))
    info = [{'name': 'prod-pg01', 'status': {'code': 0}, 'backup': bks, 'archive': [], 'repo': [], 'db': []}]
    monkeypatch.setattr(monitoring_logic, 'get_pgbr_info', lambda: info)
    monkeypatch.setattr(routes_zabbix, 'get_pgbr_info', lambda: info, raising=False)
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    st = client.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).json['stanzas']['prod-pg01']
    assert st['backup_anomaly'] == 1 and '26×' in st['backup_anomaly_text']


# ---------- RTO ----------
def test_rto_estimate(app_module):
    import recovery_logic
    per_log = 256
    seg = lambda n: f'00000001{n // per_log:08X}{n % per_log:08X}'  # noqa: E731
    keys = [(1, n // per_log, n % per_log) for n in range(100, 140)]
    raw = [_bk('f1', 'full', 10_000, 1000, 100 * GB, archive={'stop': seg(105)}),
           _bk('i1', 'incr', 20_000, 60, GB, size=100 * GB, archive={'stop': seg(120)})]

    def seg_index(s):
        m = recovery_logic._SEG.match((s or '') + '-')
        if not m:
            return None
        tli, log, n = (int(g, 16) for g in m.groups())
        return tli, log * per_log + n

    rto = recovery_logic.estimate_rto(raw, keys, per_log, seg_index)
    assert rto['copy_bps'] == int(100 * GB / 1000) and rto['copy_s'] == 1000
    assert rto['wal_bytes'] == 19 * 16 * 1024 ** 2                         # segmenty 121–139
    assert rto['total_s'] == rto['copy_s'] + rto['wal_s'] and rto['label'] == 'i1'
    assert recovery_logic.estimate_rto([_bk('i', 'incr', 1, 1, 1)], keys, per_log, seg_index) is None


# ---------- poznámka k záloze ----------
@pytest.mark.parametrize(('raw', 'out'), [(None, ''), ('  pred upgradom  ', 'pred upgradom'),
                                          ('x' * 121, False), ('a\nb', False), (5, False)])
def test_clean_note(app_module, raw, out):
    from common import clean_note
    assert clean_note(raw) == out


def test_backup_with_note_passes_annotation(sl_popen):
    sl, calls = sl_popen
    sl.spawn_backup('a', 'full', 'manual', user='jan', note='pred upgradom PG')
    assert calls[-1][-2:] == ['--annotation=note=pred upgradom PG', '--annotation=by=jan']
    sl.spawn_backup('a', 'incr', 'plan')
    assert not any(a.startswith('--annotation') for a in calls[-1])


@pytest.fixture
def sl_popen(app_module, fake_popen, monkeypatch, tmp_path):
    import audit
    import scheduler_logic
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    monkeypatch.setattr(scheduler_logic.threading, 'Thread', lambda target, **_k: type('T', (), {'start': lambda _s: None})())
    return scheduler_logic, fake_popen.calls


def test_backup_api_rejects_bad_note(logged_in):
    r = logged_in.post('/api/backup', json={'stanza': 'prod-pg01', 'type': 'incr', 'note': 'a\nb'})
    assert r.status_code == 400 and 'poznámka' in r.json['error']


# ---------- náhľad expire ----------
DRY = """2026-10-05 10:00:00.000 P00   INFO: expire command begin 2.59.1: --dry-run --stanza=a
2026-10-05 10:00:00.100 P00   INFO: [DRY-RUN] repo1: expire full backup set 20260901-010000F, 20260901-010000F_20260902-020000D
2026-10-05 10:00:00.200 P00   INFO: [DRY-RUN] repo1: 17-1 remove archive, start = 000000010000000100000001, stop = 0000000100000002000000FF
2026-10-05 10:00:00.300 P00   INFO: expire command end: completed successfully
"""


def test_expire_preview_parses_dry_run(app_module, monkeypatch):
    import expire_logic
    seen = {}

    def run(cmd, **_k):
        seen['cmd'] = cmd
        return subprocess.CompletedProcess(cmd, 0, DRY, '')
    monkeypatch.setattr(expire_logic.subprocess, 'run', run)
    out = expire_logic.preview('a', 1)
    assert '--dry-run' in seen['cmd'] and '--repo1-retention-full=1' in seen['cmd']
    assert out['ok'] and out['expired'] == [{'type': 'full', 'labels': ['20260901-010000F',
                                                                         '20260901-010000F_20260902-020000D']}]
    assert out['archive'][0]['archive_id'] == '17-1' and len(out['lines']) == 2


def test_expire_preview_api(logged_in, monkeypatch):
    import routes_api
    app = logged_in.application
    app.extensions.get('limiter') and setattr(routes_api.limiter, 'enabled', False)
    assert logged_in.get('/api/expire-preview?stanza=prod-pg01&retention_full=0').status_code == 400
    monkeypatch.setattr(routes_api, 'is_stanza_busy', lambda _s: True)
    assert logged_in.get('/api/expire-preview?stanza=prod-pg01').status_code == 409
    monkeypatch.setattr(routes_api, 'is_stanza_busy', lambda _s: False)
    monkeypatch.setattr(routes_api.expire_logic, 'preview', lambda s, n: {'ok': True, 'stanza': s, 'n': n})
    assert logged_in.get('/api/expire-preview?stanza=prod-pg01&retention_full=3').json == {
        'ok': True, 'stanza': 'prod-pg01', 'n': 3}


def test_last_expire_ignores_dry_run(env):
    """Náhľad z dashboardu (--dry-run) v tom istom logu nie je posledný expire."""
    from log_logic import get_last_expire
    lines = [
        '2026-10-05 02:00:01.000 P00   INFO: expire command begin 2.59.1: --stanza=dry',
        '2026-10-05 02:00:01.412 P00   INFO: expire command end: completed successfully (412ms)',
        '2026-10-05 23:02:00.000 P00   INFO: expire command begin 2.59.1: --dry-run --repo1-retention-full=1 --stanza=dry',
        '2026-10-05 23:02:00.100 P00   INFO: [DRY-RUN] repo1: expire full backup set 20260928-020000F',
        '2026-10-05 23:02:00.200 P00   INFO: expire command end: completed successfully (200ms)',
    ]
    (env / 'logs' / 'dry-backup.log').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    e = get_last_expire('dry')
    assert e['started'].startswith('2026-10-05 02:00:01') and e['expired'] == []
