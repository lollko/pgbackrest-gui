"""Testy backendu -- bez pgbackrest binarky a bez /proc (bezi aj mimo servera).

Spustenie:  cd dashboard && python -m pytest tests
"""
import json
import os
from datetime import datetime, timedelta, UTC

import pytest

from conftest import APP_DIR, PASSWORD


# ---------- cron / day of week ----------
@pytest.mark.parametrize(('expr', 'expected'), [
    ('*', '*'),
    ('0', 'sun'),
    ('7', 'sun'),
    ('1', 'mon'),
    ('1-5', 'mon,tue,wed,thu,fri'),
    ('3,6', 'wed,sat'),
    ('5-7', 'sun,fri,sat'),
    ('*/2', 'sun,tue,thu,sat'),
    ('mon-fri', 'mon,tue,wed,thu,fri'),
])
def test_cron_dow_to_aps(env, expr, expected):
    from scheduler_logic import cron_dow_to_aps
    assert cron_dow_to_aps(expr) == expected


@pytest.mark.parametrize('bad', ['8', '5-2', 'xyz', '*/0'])
def test_cron_dow_rejects_invalid(env, bad):
    from scheduler_logic import cron_dow_to_aps
    with pytest.raises(ValueError):
        cron_dow_to_aps(bad)


@pytest.mark.parametrize(('cron', 'weekdays'), [
    ('0 2 * * 0', {6}),                 # nedela (Python weekday 6)
    ('0 2 * * 1-5', {0, 1, 2, 3, 4}),   # pondelok-piatok
])
def test_cron_fires_on_expected_weekdays(env, cron, weekdays):
    from apscheduler.triggers.cron import CronTrigger

    from scheduler_logic import cron_to_trigger_kwargs
    trigger = CronTrigger(**cron_to_trigger_kwargs(cron))
    t, seen = datetime(2026, 9, 21), set()   # pondelok
    for _ in range(10):
        t = trigger.get_next_fire_time(None, t)
        seen.add(t.weekday())
        t = t.replace(minute=1)
    assert seen == weekdays


def test_cron_preview_shows_sunday(logged_in):
    r = logged_in.post('/api/cron-preview', json={'cron': '0 2 * * 0'})
    d = r.get_json()
    assert d['status'] == 'OK' and len(d['next_runs']) == 5
    for s in d['next_runs']:
        assert datetime.strptime(s, '%d. %m. %Y %H:%M:%S').weekday() == 6


# ---------- plany ----------
def test_add_schedule_unique_ids_same_second(logged_in, env):
    ids = set()
    for _ in range(3):
        r = logged_in.post('/api/schedules', json={'stanza': 'teststanza', 'type': 'incr', 'cron': '5 * * * *'})
        assert r.status_code == 200, r.get_json()
        ids.add(r.get_json()['id'])
    assert len(ids) == 3
    saved = json.loads((env / 'schedules.json').read_text(encoding='utf-8'))
    assert {s['id'] for s in saved} >= ids
    for job_id in ids:
        assert logged_in.delete(f'/api/schedules/{job_id}').status_code == 200


def test_add_schedule_rejects_bad_cron(logged_in):
    r = logged_in.post('/api/schedules', json={'stanza': 'teststanza', 'type': 'incr', 'cron': '1 2 3'})
    assert r.status_code == 400


def test_default_crons_are_standard_cron(env):
    from scheduler_logic import _default_crons, cron_to_trigger_kwargs
    crons = _default_crons('test-pg01', 'nonprod', 1)
    assert crons['full'].split()[4] == '1'              # pondelok
    assert crons['diff'].split()[4] == '0,2,3,4,5,6'    # každý deň okrem dňa full
    assert 'incr' not in crons                          # nonprod bez incr
    for c in crons.values():
        cron_to_trigger_kwargs(c)


# ---------- verify history ----------
def test_record_verify_result_both_key_formats(env):
    from scheduler_logic import load_verify_history, record_verify_result
    record_verify_result('s1', 0)
    record_verify_result('s2', 3)
    h = load_verify_history()
    assert h['s1']['status'] == 'OK' and h['s1']['last_verify_ok'] is True
    assert h['s2']['status'] == 'ERROR' and h['s2']['last_verify_rc'] == 3


# ---------- pgbackrest.conf ----------
def test_conf_parsing_skips_command_sections_and_percent(env):
    from monitoring_logic import get_stanza_ips, read_conf_stanzas
    assert list(read_conf_stanzas()) == ['prod-pg01']
    assert get_stanza_ips() == {'prod-pg01': '10.0.0.1'}


# ---------- logy ----------
def _log_line(ts, msg):
    return f"{ts} P00 {msg}\n"


def test_backup_status_speed_uses_cumulative_size(env):

    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=1)

    def ts(sec):
        return (t0 + timedelta(seconds=sec)).strftime('%Y-%m-%d %H:%M:%S.000')
    lines = [
        _log_line('2020-01-01 10:00:00.000', '  INFO: backup command end: completed successfully'),
        _log_line(ts(0), '  INFO: backup command begin 2.59.0: --stanza=spd'),
        _log_line(ts(10), 'DETAIL: backup file /pg/base/1 (100MB, 10.00%) checksum x'),
        _log_line(ts(20), 'DETAIL: backup file /pg/log/error.log (1MB, 10.10%) checksum x'),
        _log_line(ts(30), 'DETAIL: backup file /pg/base/2 (100MB, 20.10%) checksum x'),
    ]
    (env / 'logs' / 'spd-backup.log').write_text(''.join(lines), encoding='utf-8')
    st = get_backup_status('spd')
    # 101 MB spracovanych za 20 s = 5.05 MB/s (predtym sa pocitalo z velkosti posledneho suboru)
    assert st['speed_mb_s'] == pytest.approx(5.0, abs=0.1)
    assert st['percent'] == pytest.approx(20.1)
    assert st['running'] is True and st['stalled'] is False
    # "error.log" v ceste suboru nie je chyba behu
    assert st['error'] is None


def test_backup_status_detects_real_error(env):
    from log_logic import get_backup_status
    lines = [
        _log_line('2020-01-02 10:00:00.000', '  INFO: backup command begin 2.59.0: --stanza=err'),
        _log_line('2020-01-02 10:00:01.000', 'ERROR: [050]: unable to acquire lock'),
    ]
    (env / 'logs' / 'err-backup.log').write_text(''.join(lines), encoding='utf-8')
    st = get_backup_status('err')
    assert st['running'] is False and st['error'].startswith('2020-01-02')


def test_tail_logs(env):
    from log_logic import get_latest_logs
    (env / 'logs' / 'tail-backup.log').write_text(''.join(f'riadok {i}\n' for i in range(1000)), encoding='utf-8')
    lines, total = get_latest_logs('tail', 3)
    assert total == 1000 and lines == ['riadok 997', 'riadok 998', 'riadok 999']


# ---------- auth / security ----------
@pytest.mark.parametrize(('nxt', 'expected'), [
    ('/scheduler', '/scheduler'),
    ('//evil.example/x', '/'),
    ('/\\evil.example', '/'),
    ('https://evil.example', '/'),
    ('', '/'),
])
def test_login_redirect_is_local(client, nxt, expected):
    r = client.post(f'/login?next={nxt}', data={'username': 'admin', 'password': PASSWORD})
    assert r.status_code == 302
    assert r.headers['Location'] == expected


def test_login_wrong_password_and_non_ascii_user(client):
    r = client.post('/login', data={'username': 'ádmin', 'password': 'x'})
    assert r.status_code == 200 and 'Nesprávne' in r.get_data(as_text=True)


def test_default_password_hash_is_scrypt():
    # conftest používa lacný pbkdf2; produkčný hash (README) je predvolený scrypt
    from werkzeug.security import check_password_hash, generate_password_hash
    h = generate_password_hash('x')
    assert h.startswith('scrypt:')
    assert check_password_hash(h, 'x') and not check_password_hash(h, 'y')


def test_api_requires_login(client):
    assert client.get('/api/metrics').status_code == 401


def test_csrf_foreign_origin_rejected(logged_in):
    r = logged_in.post('/api/check', json={'stanza': 'x'}, headers={'Origin': 'https://evil.example'})
    assert r.status_code == 403
    r = logged_in.post('/api/check', json={'stanza': '../x'}, headers={'Origin': 'http://localhost'})
    assert r.status_code == 400   # presiel CSRF, zastavila ho validacia stanzy


def test_invalid_stanza_rejected(logged_in):
    for url in ('/api/logs?stanza=../../etc/passwd', '/api/backup-status?stanza=a/b',
                '/api/export/csv?stanza=%2e%2e'):
        assert logged_in.get(url).status_code == 400
    assert logged_in.post('/api/backup', json={'stanza': 'a;b', 'type': 'full'}).status_code == 400
    assert logged_in.post('/api/backup', json=['not', 'a', 'dict']).status_code == 400


def test_security_headers(client):
    r = client.get('/login')
    assert "frame-ancestors 'none'" in r.headers['Content-Security-Policy']
    assert r.headers['X-Frame-Options'] == 'DENY'


def test_zabbix_token(client, monkeypatch):
    import auth
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    assert client.get('/api/zabbix').status_code == 401
    assert client.get('/api/zabbix', headers={'X-Auth-Token': 'zlý'}).status_code == 401
    assert client.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).status_code == 200


def test_removed_verify_history_endpoint(logged_in):
    assert logged_in.get('/api/verify-history').status_code == 404


def test_login_rate_limit(client, app_module):
    app_module.limiter.enabled = True
    app_module.limiter.reset()
    try:
        codes = [client.post('/login', data={'username': 'x', 'password': 'y'}).status_code for _ in range(11)]
    finally:
        app_module.limiter.enabled = False
    assert codes[:10] == [200] * 10 and codes[10] == 429


@pytest.mark.parametrize('chunk', [1, 7, 16, 19, 20, 21, 33, 64, 1024 * 1024])
def test_read_last_run_any_chunk_boundary(env, monkeypatch, chunk):
    import log_logic
    text = ('2024-01-01 10:00:00.000 P00   INFO: backup command begin 2.59: --stanza=a\n'
            + 'x' * 50 + '\n'
            + '2024-01-02 10:00:00.000 P00   INFO: backup command begin 2.59: --stanza=a\n'
            + '2024-01-02 10:00:01.000 P00 DETAIL: backup file /f (1MB, 50.00%)\n')
    p = env / 'logs' / 'chunk-backup.log'
    p.write_bytes(text.encode())
    monkeypatch.setattr(log_logic, '_TAIL_CHUNK', chunk)
    assert log_logic._read_last_run(str(p)) == text.splitlines()[2:]


def test_read_last_run_without_marker(env):
    import log_logic
    p = env / 'logs' / 'nomarker-backup.log'
    p.write_bytes(b'nic\n')
    assert log_logic._read_last_run(str(p)) is None


def test_cron_dow_step_from_value(env):
    from scheduler_logic import cron_dow_to_aps
    assert cron_dow_to_aps('5/2') == 'sun,fri'   # piatok, nedela -- ako v cron


def test_delete_schedule_twice_is_ok(logged_in):
    r = logged_in.post('/api/schedules', json={'stanza': 'teststanza', 'type': 'full', 'cron': '0 1 * * 0'})
    job_id = r.get_json()['id']
    assert logged_in.delete(f'/api/schedules/{job_id}').status_code == 200
    assert logged_in.delete(f'/api/schedules/{job_id}').status_code == 200


def test_corrupt_schedules_file_is_kept_aside(env):
    import scheduler_logic
    p = env / 'schedules.json'
    original = p.read_text(encoding='utf-8')
    try:
        p.write_text('[{"id": "job_x", "stan', encoding='utf-8')   # napoly zapísaný JSON
        assert scheduler_logic.load_schedules() == []
        kept = list(env.glob('schedules.json.corrupt-*'))
        assert len(kept) == 1 and kept[0].read_text(encoding='utf-8').startswith('[{"id": "job_x"')
    finally:
        for k in env.glob('schedules.json.corrupt-*'):
            k.unlink()
        p.write_text(original, encoding='utf-8')


def test_write_json_atomic_leaves_no_temp(env):
    import scheduler_logic
    p = env / 'atomic.json'
    scheduler_logic._write_json_atomic(str(p), {'a': 1})
    scheduler_logic._write_json_atomic(str(p), {'a': 2})
    assert json.loads(p.read_text(encoding='utf-8')) == {'a': 2}
    assert not list(env.glob('.atomic.json.*.tmp'))


def test_write_json_atomic_disk_full_keeps_original(env, monkeypatch):
    import scheduler_logic
    p = env / 'full.json'
    p.write_text('{"a": 1}', encoding='utf-8')

    def boom(*_a, **_k):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(scheduler_logic.os, 'fsync', boom)
    with pytest.raises(OSError):
        scheduler_logic._write_json_atomic(str(p), {'a': 2})
    assert json.loads(p.read_text(encoding='utf-8')) == {'a': 1}
    assert not list(env.glob('.full.json.*.tmp'))


# ---------- plánovač: kolízie a zmeškané zálohy ----------
def _proc(stanza, command):
    return {'pid': 1, 'stanza': stanza, 'command': command, 'type': None, 'age_s': None, 'cmd': ''}


def test_archive_push_does_not_block_stanza(env, monkeypatch):
    import monitoring_logic
    monkeypatch.setattr(monitoring_logic, 'list_pgbackrest_processes', lambda **_k: [
        _proc('a', 'archive-push'), _proc('a', 'archive-get'), _proc('b', 'verify')])
    assert not monitoring_logic.is_stanza_busy('a')
    assert monitoring_logic.is_stanza_busy('b')


@pytest.fixture
def backup_task(app_module, monkeypatch, fake_popen):
    """run_backup_task so zachytenim Popen a add_job (nic sa nespusta)."""
    import scheduler_logic
    calls = {'popen': fake_popen.calls, 'jobs': []}
    monkeypatch.setattr(scheduler_logic.scheduler, 'add_job', lambda **kw: calls['jobs'].append(kw))

    def run(blockers, attempt=0):
        monkeypatch.setattr(scheduler_logic, 'stanza_blockers', lambda _s: blockers)
        scheduler_logic.run_backup_task('a', 'incr', attempt)
        return calls
    return run


def test_backup_task_starts_when_free(backup_task):
    calls = backup_task([])
    assert calls['popen'] == [['pgbackrest', '--stanza=a', 'backup', '--type=incr']]
    assert calls['jobs'] == []


def test_backup_task_skips_when_backup_running(backup_task):
    calls = backup_task([_proc('a', 'backup')])
    assert calls['popen'] == [] and calls['jobs'] == []


def test_backup_task_retries_after_verify(backup_task):
    calls = backup_task([_proc('a', 'verify')])
    assert calls['popen'] == []
    assert len(calls['jobs']) == 1 and calls['jobs'][0]['args'] == ['a', 'incr', 1]


def test_backup_task_gives_up_after_retries(backup_task):
    import scheduler_logic
    calls = backup_task([_proc('a', 'verify')], attempt=scheduler_logic.BACKUP_RETRIES)
    assert calls['popen'] == [] and calls['jobs'] == []


def test_missed_backups(env):
    from scheduler_logic import missed_backups
    now = datetime(2026, 9, 23, 3, 0, tzinfo=UTC)
    at = lambda h, m: datetime(2026, 9, 23, h, m, tzinfo=UTC).timestamp()  # noqa: E731
    sched = [{'stanza': 'a', 'type': 'full', 'cron': '0 2 * * *'},
             {'stanza': 'a', 'type': 'incr', 'cron': '15 * * * *'},
             {'stanza': 'b', 'type': 'diff', 'cron': '0 1 * * *'},
             {'stanza': 'c', 'type': 'incr', 'cron': '20 * * * *'},
             {'stanza': 'd', 'type': 'full', 'cron': '0 2 * * *'},
             {'stanza': 'e', 'type': 'verify', 'cron': '0 2 * * *'}]
    info = [{'name': 'b', 'backup': [{'type': 'full', 'timestamp': {'start': at(1, 30)}}]},
            {'name': 'd', 'backup': [{'type': 'full', 'timestamp': {'start': at(2, 0)}}]}]
    # a: full aj incr zmeškané -> full (vyšší typ); b: diff pokrytý neskorším
    # full; c: ďalší incr o 20 min -> netreba; d: full prebehol; e: verify nie
    assert missed_backups(sched, info, now) == {'a': 'full'}
    # o 13 h: full/diff mimo 12 h okna, najbližší incr do 30 min -> nič
    assert missed_backups(sched, info, now + timedelta(hours=13)) == {}


def test_static_js_served_and_referenced(logged_in):
    page = logged_in.get('/').get_data(as_text=True)
    assert '/static/js/index.js' in page and '/static/js/common.js' in page
    assert '<script>' not in page
    r = logged_in.get('/static/js/index.js')
    assert r.status_code == 200 and 'createApp' in r.get_data(as_text=True)


# ---------- zastaraná záloha, vek WAL z repa ----------
def test_backup_interval_and_stale(env):
    from scheduler_logic import backup_interval_s, is_backup_stale
    now = datetime(2026, 9, 23, 3, 0, tzinfo=UTC)
    sched = [{'stanza': 'a', 'type': 'full', 'cron': '0 2 * * 0'},
             {'stanza': 'a', 'type': 'incr', 'cron': '15 * * * *'},
             {'stanza': 'a', 'type': 'verify', 'cron': '0 * * * *'},     # verify sa nepočíta
             {'stanza': 'b', 'type': 'diff', 'cron': '0 1 * * 3,6'}]     # St+So: medzery 3/4 dni
    assert backup_interval_s(sched, 'a', now) == 3600
    assert backup_interval_s(sched, 'b', now) == 4 * 86400
    assert backup_interval_s(sched, 'c', now) is None
    t = now.timestamp()
    # limit = 2 × interval + 30 min = 2,5 h
    assert is_backup_stale(t - 3 * 3600, 3600, t)
    assert not is_backup_stale(t - 2 * 3600, 3600, t)
    assert not is_backup_stale(t - 99 * 3600, None, t)     # bez plánu nevieme
    assert not is_backup_stale(None, 3600, t)              # nikdy nezálohovaná = iný stav


def test_last_archived_wal_ts(env, monkeypatch):
    import monitoring_logic
    seg = '00000001000001910000005D'
    d = env / 'repo' / 'archive' / 'st' / '17-1' / seg[:16]
    d.mkdir(parents=True)
    f = d / f'{seg}-0123456789abcdef0123456789abcdef01234567.zst'
    f.write_bytes(b'x')
    os.utime(f, (1_700_000_000, 1_700_000_000))
    (d / '00000001000001910000005C-aa.zst').write_bytes(b'x')   # starší segment sa neberie
    monkeypatch.setattr(monitoring_logic, 'REPO_PATH', str(env / 'repo'))
    info = {'name': 'st', 'archive': [{'id': '17-1', 'max': seg}]}
    assert monitoring_logic.last_archived_wal_ts(info) == 1_700_000_000
    assert monitoring_logic.last_archived_wal_ts({'name': 'x', 'archive': [{'id': '17-1', 'max': seg}]}) is None
    assert monitoring_logic.last_archived_wal_ts({'name': 'st', 'archive': [{'id': '../..', 'max': 'bad'}]}) is None


def test_backup_status_bundle_block_and_delta_lines(env):
    """Produkčný formát (repo1-bundle, repo1-block, --delta) — predtým žiadny
    riadok nesedel a progress bar stál bez percent, MB/s aj ETA."""
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=1)

    def ts(sec):
        return (t0 + timedelta(seconds=sec)).strftime('%Y-%m-%d %H:%M:%S.000')
    lines = [
        _log_line(ts(0), '  INFO: backup command begin 2.59.1: --stanza=bnd --type=full'),
        _log_line(ts(10), 'P02 DETAIL: backup file 192.0.2.11:/var/lib/postgresql/17/main/base/1/2 '
                          '(bundle 5/2537791, 50MB, 10.00%) checksum aee8672c9595cc2b98f2a8d1520cac06aa10eb0f'),
        _log_line(ts(20), 'P03 DETAIL: match file from prior backup 192.0.2.11:/var/lib/postgresql/17/main/base/1/3 '
                          '(25MB, 15.00%) checksum 0123'),
        _log_line(ts(30), 'P01 DETAIL: backup file 192.0.2.11:/var/lib/postgresql/17/main/base/1/4 '
                          '(bundle 1/0, 25MB->5MB, 20.00%) checksum 4567'),
    ]
    (env / 'logs' / 'bnd-backup.log').write_text(''.join(lines), encoding='utf-8')
    st = get_backup_status('bnd')
    assert st['percent'] == pytest.approx(20.0)
    assert st['speed_mb_s'] == pytest.approx(2.5, abs=0.1)     # 50 MB za 20 s
    assert st['eta_s'] is not None and st['running'] is True


def test_backup_status_done_mb_and_speed_window(env):
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=5)

    def ts(sec):
        return (t0 + timedelta(seconds=sec)).strftime('%Y-%m-%d %H:%M:%S.000')
    lines = [_log_line(ts(0), '  INFO: backup command begin 2.59.1: --stanza=win')]
    # 200 s po 10 MB každé 2 s (5 MB/s); posledných 12 riadkov v tej istej sekunde
    lines += [_log_line(ts(2 * i), f'P01 DETAIL: backup file /f{i} (bundle 1/{i}, 10MB, {i * 0.4:.2f}%) checksum x')
              for i in range(1, 101)]
    lines += [_log_line(ts(200), f'P02 DETAIL: backup file /g{i} (bundle 2/{i}, 8KB, 40.00%) checksum x')
              for i in range(12)]
    (env / 'logs' / 'win-backup.log').write_text(''.join(lines), encoding='utf-8')
    st = get_backup_status('win')
    assert st['done_mb'] == pytest.approx(1000.1, abs=0.1)
    assert st['speed_mb_s'] == pytest.approx(5.0, abs=0.3)


def test_version_shown(client, logged_in):
    with open(os.path.join(APP_DIR, '..', 'VERSION'), encoding='utf-8') as f:
        ver = f.read().strip()
    assert logged_in.get('/api/health').get_json()['version'] == ver
    assert f'v{ver}' in logged_in.get('/').get_data(as_text=True)
    assert f'v{ver}' in client.get('/login').get_data(as_text=True)
    # statické súbory s verziou v URL — po deployi nie starý JS z cache
    assert f'/static/js/index.js?v={ver}' in logged_in.get('/').get_data(as_text=True)


def test_manual_plan_replaces_auto(logged_in):
    ids = {s['id'] for s in logged_in.get('/api/schedules').get_json()}
    assert 'auto_full_prod-pg01' in ids            # z pgbackrest.conf v env fixture
    r = logged_in.post('/api/schedules', json={'stanza': 'prod-pg01', 'type': 'full', 'cron': '0 4 * * 0'})
    assert r.status_code == 200 and r.get_json()['replaced_auto'] is True
    ids = {s['id'] for s in logged_in.get('/api/schedules').get_json()}
    assert 'auto_full_prod-pg01' not in ids and 'auto_incr_prod-pg01' in ids
    logged_in.delete(f"/api/schedules/{r.get_json()['id']}")


# ---------- version check (pgbackrest check každých 5 min) ----------
@pytest.mark.parametrize(('out', 'kind'), [
    ("P00  ERROR: [124]: ProtocolError: expected value '2.59.1' for greeting key 'version' but got '2.58'", 'version_mismatch'),
    ("ERROR: [056]: unable to find primary cluster\nremote-0 process on '192.0.2.11' terminated unexpectedly [255]: "
     "hostkeys_find_by_key_hostfile: Permission denied\nHost key verification failed.", 'connection'),
    ("ERROR: [082]: WAL segment 000000010000000000000001 was not archived before the 60000ms timeout", 'other'),
])
def test_version_check_classify(env, out, kind):
    from version_check import classify_error
    assert classify_error(out) == kind


def test_version_check_run_and_zabbix(app_module, logged_in, monkeypatch):
    import subprocess as sp

    import auth
    import version_check

    def fake_run(args, **_k):
        if args[-1] != 'check':          # monkeypatch je na globálnom subprocess
            raise OSError('pgbackrest nie je v testoch')
        stanza = args[1].split('=', 1)[1]
        if stanza == 'prod-pg01':
            return sp.CompletedProcess(args, 0, '', '')
        raise sp.TimeoutExpired(args, 30)
    monkeypatch.setattr(version_check.subprocess, 'run', fake_run)
    monkeypatch.setattr(version_check, 'read_conf_stanzas', lambda: {'prod-pg01': {}, 'zla': {}})
    version_check.run_version_health_checks()
    data = version_check.load_version_health()
    assert data['prod-pg01']['ok'] is True
    assert data['zla'] == {**data['zla'], 'ok': False, 'error_kind': 'timeout'}
    f = version_check.zabbix_fields(data['zla'], data['zla']['checked_at'] + 7)
    assert f == {'version_ok': 0, 'version_error': data['zla']['error'],
                 'version_error_kind': 'timeout', 'version_checked_age_s': 7}
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    z = logged_in.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).get_json()
    for st in z['stanzas'].values():
        assert {'version_ok', 'version_error', 'version_error_kind', 'version_checked_age_s'} <= st.keys()


def test_verify_not_schedulable(logged_in):
    r = logged_in.post('/api/schedules', json={'stanza': 'prod-pg01', 'type': 'verify', 'cron': '0 3 * * 6'})
    assert r.status_code == 400


def test_verify_task_retries_when_slots_full(app_module, monkeypatch):
    import scheduler_logic
    jobs = []
    monkeypatch.setattr(scheduler_logic, 'stanza_blockers', lambda _s: [])
    monkeypatch.setattr(scheduler_logic.scheduler, 'add_job', lambda **kw: jobs.append(kw))
    monkeypatch.setattr(scheduler_logic, '_verify_slots', scheduler_logic.threading.BoundedSemaphore(1))
    scheduler_logic._verify_slots.acquire()          # slot obsadený iným verify
    scheduler_logic.run_verify_task('a')
    assert jobs and jobs[0]['id'] == 'retry_verify_a' and jobs[0]['args'] == ['a', 1]


def test_backup_status_incremental_read(env):
    """Druhé volanie dočíta len nové riadky; rozpísaný riadok počká; nový
    'backup command begin' začne nový beh."""
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=1)

    def ts(sec):
        return (t0 + timedelta(seconds=sec)).strftime('%Y-%m-%d %H:%M:%S.000')
    p = env / 'logs' / 'inc-backup.log'
    p.write_bytes((_log_line(ts(0), '  INFO: backup command begin 2.59.1: --stanza=inc')
                   + _log_line(ts(10), 'DETAIL: backup file /a (bundle 1/1, 10MB, 10.00%) checksum x')).encode())
    assert get_backup_status('inc')['done_mb'] == pytest.approx(10)
    with open(p, 'ab') as f:   # celý riadok + rozpísaný riadok bez \n
        f.write((_log_line(ts(20), 'DETAIL: backup file /b (bundle 1/2, 30MB, 40.00%) checksum x')
                 + ts(21) + ' P00 DETAIL: backup file /c (bundle 1/3, 5').encode())
    st = get_backup_status('inc')
    assert st['done_mb'] == pytest.approx(40) and st['percent'] == pytest.approx(40)
    with open(p, 'ab') as f:   # dopísanie riadku
        f.write(b'0MB, 60.00%) checksum x\n')
    st = get_backup_status('inc')
    assert st['done_mb'] == pytest.approx(90) and st['percent'] == pytest.approx(60)
    with open(p, 'ab') as f:   # nový beh
        f.write((_log_line(ts(30), '  INFO: backup command begin 2.59.1: --stanza=inc')
                 + _log_line(ts(40), 'DETAIL: backup file /d (bundle 1/1, 1MB, 1.00%) checksum x')).encode())
    st = get_backup_status('inc')
    assert st['done_mb'] == pytest.approx(1) and st['percent'] == pytest.approx(1)


def test_tail_file_and_incremental_count(env):
    from log_logic import _tail_file
    p = env / 'logs' / 'tail-backup.log'
    p.write_text(''.join(f'riadok {i}\n' for i in range(1, 50001)), encoding='utf-8')
    lines, total = _tail_file(str(p), 3)
    assert lines == ['riadok 49998', 'riadok 49999', 'riadok 50000'] and total == 50000
    with open(p, 'a', encoding='utf-8') as f:
        f.write('riadok 50001\nrozpísaný')
    lines, total = _tail_file(str(p), 2)
    assert lines == ['riadok 50001', 'rozpísaný'] and total == 50002
    p.write_text('iba\njeden kratší\n', encoding='utf-8')     # orezaný log
    assert _tail_file(str(p), 10) == (['iba', 'jeden kratší'], 2)


def test_backup_status_after_copytruncate_regrow(env):
    """logrotate copytruncate: ten istý súbor vyprázdnený a narastený nad
    starý offset — nesmie sa brať ako pokračovanie starého behu."""
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=1)

    def ts(sec):
        return (t0 + timedelta(seconds=sec)).strftime('%Y-%m-%d %H:%M:%S.000')
    p = env / 'logs' / 'rot-backup.log'
    p.write_bytes((_log_line(ts(0), '  INFO: backup command begin 2.59.1: --stanza=rot')
                   + _log_line(ts(5), 'DETAIL: backup file /a (bundle 1/1, 70MB, 70.00%) checksum x')).encode())
    assert get_backup_status('rot')['done_mb'] == pytest.approx(70)
    with open(p, 'r+b') as f:      # truncate na mieste + nový, dlhší beh
        f.truncate(0)
        f.write((_log_line(ts(10), '  INFO: backup command begin 2.59.1: --stanza=rot --type=full')
                 + ''.join(_log_line(ts(11 + i), f'DETAIL: backup file /n{i} (bundle 1/{i}, 1MB, {i + 1}.00%) checksum x')
                           for i in range(5))).encode())
    st = get_backup_status('rot')
    assert st['done_mb'] == pytest.approx(5) and st['percent'] == pytest.approx(5)


def test_zabbix_query_token_can_be_disabled(client, monkeypatch):
    import auth
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    assert client.get('/api/zabbix?token=tok').status_code == 401      # predvolene len hlavička
    monkeypatch.setattr(auth, 'ZABBIX_ALLOW_QUERY_TOKEN', True)
    assert client.get('/api/zabbix?token=tok').status_code == 200
    assert client.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).status_code == 200


def test_pgbr_info_stale_while_revalidate(env, monkeypatch):
    import time as _t

    import monitoring_logic as ml
    calls = []
    monkeypatch.setattr(ml, '_fetch_info', lambda: calls.append(1) or [{'name': f'v{len(calls)}'}])
    monkeypatch.setitem(ml._info_cache, 'data', [{'name': 'old'}])
    monkeypatch.setitem(ml._info_cache, 'ts', _t.time() - ml.INFO_CACHE_TTL - 5)     # expirované, nie príliš staré
    assert ml.get_pgbr_info() == [{'name': 'old'}]           # hneď, bez čakania
    for _ in range(100):
        if not ml._info_refreshing.is_set():
            break
        _t.sleep(0.01)
    assert ml.get_pgbr_info() == [{'name': 'v1'}] and len(calls) == 1
    monkeypatch.setitem(ml._info_cache, 'ts', _t.time() - ml.INFO_MAX_STALE - 5)     # príliš staré -> čaká sa
    assert ml.get_pgbr_info() == [{'name': 'v2'}]
    monkeypatch.setitem(ml._info_cache, 'data', None)


# ---------- retencia / expire ----------
def test_parse_last_expire(env):
    from log_logic import get_last_expire
    lines = [
        '2026-09-20 02:00:00.000 P00   INFO: backup command begin 2.59.1: --stanza=exp --type=full',
        '2026-09-20 02:30:00.000 P00   INFO: backup command end: completed successfully',
        '2026-09-20 02:30:01.000 P00   INFO: expire command begin 2.59.1: --stanza=exp',
        '2026-09-20 02:30:01.100 P00   INFO: repo1: expire full backup set 20260906-020000F, 20260906-020000F_20260907-020000D',
        '2026-09-20 02:30:01.200 P00   INFO: repo1: remove expired backup 20260906-020000F_20260907-020000D',
        '2026-09-20 02:30:01.300 P00   INFO: repo1: remove expired backup 20260906-020000F',
        '2026-09-20 02:30:01.400 P00   INFO: repo1: 17-1 remove archive, start = 0000000100000190000000A1, stop = 0000000100000191000000B7',
        '2026-09-20 02:30:01.412 P00   INFO: expire command end: completed successfully (412ms)',
        '2026-09-21 02:00:00.000 P00   INFO: backup command begin 2.59.1: --stanza=exp --type=incr',
    ]
    (env / 'logs' / 'exp-backup.log').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    e = get_last_expire('exp')
    assert e['result'] == 'ok' and e['duration_ms'] == 412 and e['started'].startswith('2026-09-20 02:30:01')
    assert e['expired'] == [{'type': 'full', 'labels': ['20260906-020000F', '20260906-020000F_20260907-020000D']}]
    assert e['removed_backups'] == ['20260906-020000F_20260907-020000D', '20260906-020000F']
    assert e['archive_removed'] == [{'archive_id': '17-1', 'start': '0000000100000190000000A1',
                                     'stop': '0000000100000191000000B7'}]
    assert get_last_expire('ziadny') is None


def test_retention_settings_and_endpoint(env, logged_in):
    import monitoring_logic
    conf = env / 'ret.conf'
    conf.write_text('[global]\nrepo1-retention-full=2\nrepo1-retention-diff=6\n\n[st]\nrepo1-retention-full=4\n', encoding='utf-8')
    orig = monitoring_logic.PGBACKREST_CONF
    monitoring_logic.PGBACKREST_CONF = str(conf)
    try:
        assert monitoring_logic.get_retention_settings('st') == {
            'retention-full': '4', 'retention-diff': '6', 'retention-full-type': 'count', 'retention-archive-type': 'full'}
    finally:
        monitoring_logic.PGBACKREST_CONF = orig
    r = logged_in.get('/api/retention?stanza=exp')
    assert r.status_code == 200 and {'settings', 'counts', 'oldest_backup', 'last_expire'} <= r.get_json().keys()
    assert logged_in.get('/api/retention?stanza=a;b').status_code == 400


def test_stanza_status_code_marks_error(env, monkeypatch):
    import monitoring_logic as ml
    b = {'label': 'x', 'type': 'full', 'error': False, 'timestamp': {'start': 1, 'stop': 2}, 'info': {'delta': 5, 'size': 5}}
    monkeypatch.setattr(ml, 'get_pgbr_info', lambda: [
        {'name': 'ok', 'status': {'code': 0, 'message': 'ok'}, 'backup': [b]},
        {'name': 'bad', 'status': {'code': 1, 'message': 'missing stanza path'}, 'backup': [b]}])
    m = ml.get_zabbix_metrics()
    assert m['stanzas']['ok']['status'] == 'OK'
    assert m['stanzas']['bad']['status'] == 'ERROR' and m['stanzas']['bad']['status_message'] == 'missing stanza path'
    assert m['overall_status'] == 'ERROR'


# ---------- guide & health checks ----------
def test_guide_page_requires_auth(client):
    r = client.get('/guide')
    assert r.status_code == 302
    assert '/login' in r.headers.get('Location', '')


def test_guide_page_authenticated(logged_in):
    r = logged_in.get('/guide')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Sysadmin Príručka' in html
    assert 'code-box' in html
    assert 'copyFromBlock' in html


def test_guide_template_and_js_syntax():
    import re

    # 1. Test overujúci prítomnosť delimiters: ['[[', ']]'] v guide.js
    js_path = os.path.join(APP_DIR, 'static', 'js', 'guide.js')
    with open(js_path, encoding='utf-8') as f:
        js_content = f.read()
    assert "delimiters: ['[[', ']]']" in js_content or 'delimiters: ["[[", "]]"]' in js_content
    assert 'copyFromBlock' in js_content

    # 2. Test overujúci, že guide.html neobsahuje žiadne surové copyCmd( v @click
    tpl_path = os.path.join(APP_DIR, 'templates', 'guide.html')
    with open(tpl_path, encoding='utf-8') as f:
        tpl_content = f.read()
    assert 'copyCmd(' not in tpl_content

    # 3. Test overujúci, že každé kopírovacie tlačidlo v guide.html používa copyFromBlock
    click_matches = re.findall(r'@click="([^"]+)"', tpl_content)
    copy_clicks = [c for c in click_matches if 'copy' in c.lower()]
    assert len(copy_clicks) >= 7
    for c in copy_clicks:
        assert c.startswith('copyFromBlock($event,')


def test_health_details_need_login_or_token(client, monkeypatch):
    import auth
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    r = client.get('/api/health')
    assert r.status_code in (200, 503) and list(r.get_json()) == ['status']
    assert list(client.get('/api/health', headers={'X-Auth-Token': 'zly'}).get_json()) == ['status']
    assert 'checks' in client.get('/api/health', headers={'X-Auth-Token': 'tok'}).get_json()
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', '')          # prázdny token nič neodomkne
    assert list(client.get('/api/health', headers={'X-Auth-Token': ''}).get_json()) == ['status']


def test_health_checks_extended(logged_in, tmp_path, monkeypatch):
    import routes_api

    r = logged_in.get('/api/health')
    data = r.get_json()
    assert 'checks' in data
    assert 'repo_writable' in data['checks']
    assert 'conf_readable' in data['checks']
    assert 'disk_space' in data['checks']
    assert data['checks']['conf_readable'] == 'ok'

    # Overenie stavov pri chybajucich cestach
    monkeypatch.setattr(routes_api, 'REPO_PATH', str(tmp_path / 'nonexistent_repo'))
    monkeypatch.setattr(routes_api, 'PGBACKREST_CONF', str(tmp_path / 'nonexistent.conf'))
    h = routes_api._health_payload()
    assert h['checks']['repo_writable'] == 'read-only'
    assert h['checks']['conf_readable'] == 'unreadable'

    # Overenie diskového priestoru >= 95%
    monkeypatch.setattr(routes_api, 'get_disk_usage', lambda: {'percent': 95.0})
    h_crit = routes_api._health_payload()
    assert h_crit['checks']['disk_space'] == 'critical'

    monkeypatch.setattr(routes_api, 'get_disk_usage', lambda: {'percent': 40.0})
    h_ok = routes_api._health_payload()
    assert h_ok['checks']['disk_space'] == 'ok'


def test_login_dual_rate_limit(client, app_module):
    app_module.limiter.enabled = True
    app_module.limiter.reset()
    try:
        # 1. 10 pokusov na ten istý účet prejde, 11. vráti 429
        codes_user = [client.post('/login', data={'username': 'dual_u1', 'password': 'y'}).status_code for _ in range(11)]
        assert codes_user[:10] == [200] * 10 and codes_user[10] == 429

        app_module.limiter.reset()
        # 2. Rôzne účty z tej istej IP: 30 prejde, 31. narazí na IP limit (30/min)
        codes_ip = [client.post('/login', data={'username': f'dual_u_{i}', 'password': 'y'}).status_code for i in range(31)]
        assert codes_ip[:30] == [200] * 30 and codes_ip[30] == 429
    finally:
        app_module.limiter.enabled = False


def test_guide_html_integrity():
    tpl_path = os.path.join(APP_DIR, 'templates', 'guide.html')
    with open(tpl_path, encoding='utf-8') as f:
        tpl_content = f.read()
    import re
    assert 'rm -f' not in tpl_content
    assert 'flock()' in tpl_content
    assert '--archive-mode=off' in tpl_content
    assert 'ansible db_servers -b -m apt' in tpl_content
    assert 'SHOW data_directory' not in tpl_content
    assert 'ansible-playbook' not in tpl_content
    # kopírovateľné bloky (.code-box) — premenné namiesto <placeholder>
    # (v bashi je <x> presmerovanie), nič, čo inštaluje balíky, PITR čas s zónou
    boxes = re.findall(r'class="code-box.*?<code>(.*?)</code>', tpl_content, re.S)
    assert len(boxes) >= 7
    for code in boxes:
        assert '&lt;' not in code.replace('&lt; /dev/null', ''), code
        assert 'apt' not in code and 'ansible' not in code, code
    # prázdne premenné + ${X:?} — zabudnutá hodnota príkaz zastaví (žiadny reálny ukážkový čas)
    pitr = next(c for c in boxes if '--type=time' in c)
    assert '--target="${TARGET:?' in pitr and re.search(r'^TARGET=\s', pitr, re.M)
    for code in boxes:
        if 'STANZA' in code:
            assert re.search(r'^STANZA=$', code, re.M) and '${STANZA:?' in code, code
    # Vue delimiter [[ ]] len pre copiedKey — napr. grep [[:space:]] by rozbil šablónu
    assert all('copiedKey' in m for m in re.findall(r'\[\[(.*?)\]\]', tpl_content))
