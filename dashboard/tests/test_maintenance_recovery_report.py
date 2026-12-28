"""režim údržby, okno obnovy (PITR), SLA report, „Čo je nové“."""
import os
import time
from datetime import datetime

import pytest

H, DAY = 3600, 86400


def _bk(label, btype, stop, *, start_seg=None, error=False):
    return {'label': label, 'type': btype, 'error': error, 'timestamp': {'start': stop - 60, 'stop': stop},
            'info': {'size': 10, 'delta': 5, 'repository': {'delta': 3}},
            'archive': {'start': start_seg, 'stop': start_seg}}


@pytest.fixture
def maint(app_module, tmp_path, monkeypatch):
    import maintenance
    monkeypatch.setattr(maintenance, 'MAINTENANCE_FILE', str(tmp_path / 'maintenance.json'))
    return maintenance


@pytest.fixture
def fresh_audit(app_module, tmp_path, monkeypatch):
    import audit
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    return audit


# ---------- režim údržby ----------
def test_maintenance_start_stop(maint):
    now = time.time()
    e = maint.start('a', now + 2 * H, ' migrácia ', 'jan', now=now)
    assert e['reason'] == 'migrácia' and e['by'] == 'jan' and e['until'] == int(now + 2 * H)
    assert maint.get('a', now) and maint.get('b', now) is None
    since = e['since']
    assert maint.start('a', now + 5 * H, 'dlhšie', now=now + 60)['since'] == since     # predĺženie drží začiatok
    assert maint.stop('a')['reason'] == 'dlhšie' and maint.get('a') is None
    assert maint.stop('a') is None


@pytest.mark.parametrize('delta', [-1, 0, 31 * DAY])
def test_maintenance_rejects_bad_end(maint, delta):
    now = time.time()
    with pytest.raises(ValueError):
        maint.start('a', now + delta, now=now)


def test_maintenance_expire_is_audited(maint, fresh_audit):
    now = time.time()
    maint.start('a', now + H, 'x', 'u', now=now)
    maint.start('b', now + 3 * H, now=now)
    assert maint.expire(now + 2 * H) == ['a']
    assert set(maint.load()) == {'b'}
    e = fresh_audit.query(10, 0, {'action': 'maintenance.'})[0][0]
    assert (e['action'], e['stanza'], e['auth']) == ('maintenance.expired', 'a', 'system')


def test_scheduled_backup_skipped_in_maintenance(maint, fresh_audit, fake_popen, monkeypatch):
    import scheduler_logic
    monkeypatch.setattr(scheduler_logic, 'stanza_blockers', lambda _s: [])
    maint.start('a', time.time() + H, 'migrácia')
    scheduler_logic.run_backup_task('a', 'incr')
    assert fake_popen.calls == []
    e = fresh_audit.query(10, 0, {'action': 'backup.skipped'})[0][0]
    assert e['result'] == 'skipped' and 'údržba' in e['reason']
    scheduler_logic.run_backup_task('a', 'full', trigger='manual')            # manuálna ide
    assert fake_popen.calls == [['pgbackrest', '--stanza=a', 'backup', '--type=full']]


def test_scheduled_verify_skipped_in_maintenance(maint, fresh_audit, monkeypatch):
    import scheduler_logic
    ran = []
    monkeypatch.setattr(scheduler_logic.subprocess, 'run', lambda *a, **k: ran.append(a))
    maint.start('a', time.time() + H)
    scheduler_logic.run_verify_task('a')
    assert ran == [] and fresh_audit.query(10, 0, {'action': 'verify.skipped'})[0]


def test_maintenance_api(maint, fresh_audit, logged_in):
    r = logged_in.post('/api/maintenance', json={'stanza': 'prod-pg01', 'hours': 8, 'reason': 'migrácia'})
    assert r.status_code == 200 and r.get_json()['reason'] == 'migrácia'
    assert 'prod-pg01' in logged_in.get('/api/maintenance').get_json()
    assert logged_in.post('/api/maintenance', json={'stanza': 'x;y', 'hours': 1}).status_code == 400
    assert logged_in.post('/api/maintenance', json={'stanza': 'abc', 'hours': 0}).status_code == 400
    assert logged_in.post('/api/maintenance', json={'stanza': 'abc', 'hours': 'x'}).status_code == 400
    assert logged_in.delete('/api/maintenance/prod-pg01').status_code == 200
    assert logged_in.delete('/api/maintenance/prod-pg01').status_code == 404
    actions = [e['action'] for e in fresh_audit.query(20, 0, {'action': 'maintenance.'})[0]]
    assert actions[:2] == ['maintenance.stop', 'maintenance.stop'] and 'maintenance.start' in actions


def test_maintenance_api_requires_login(client):
    assert client.post('/api/maintenance', json={'stanza': 'a', 'hours': 1}).status_code == 401


def test_zabbix_maintenance_flag(client, maint, monkeypatch, env):
    import auth
    import routes_zabbix
    (env / 'repo').mkdir(exist_ok=True)
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tok')
    old = int(time.time()) - 30 * DAY
    monkeypatch.setattr(routes_zabbix, 'get_zabbix_metrics', lambda: {'overall_status': 'OK', 'stanzas': {
        's1': {'status': 'OK', 'last_success_timestamp': old}}})
    monkeypatch.setattr(routes_zabbix, 'load_schedules', lambda: [{'stanza': 's1', 'type': 'incr', 'cron': '0 * * * *'}])
    st = client.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).get_json()['stanzas']['s1']
    assert st['maintenance'] == 0 and st['stale'] == 1
    maint.start('s1', time.time() + H)
    st = client.get('/api/zabbix', headers={'X-Auth-Token': 'tok'}).get_json()['stanzas']['s1']
    assert st['maintenance'] == 1 and st['stale'] == 0 and st['maintenance_until']


# ---------- okno obnovy (PITR) ----------
def _wal(root, stanza, aid, names, mtime0):
    for i, n in enumerate(names):
        d = root / 'archive' / stanza / aid / n[:16]
        d.mkdir(parents=True, exist_ok=True)
        f = d / f'{n}-{"a" * 40}.zst'
        f.write_bytes(b'')
        os.utime(f, (mtime0 + i * 60, mtime0 + i * 60))


def seg(log, s, tli=1):
    return f'{tli:08X}{log:08X}{s:08X}'


def test_recovery_window_with_gap(tmp_path):
    import recovery_logic
    t0 = int(time.time()) - DAY
    # log 1: FE, FF, log 2: 00, 01 (súvislé cez hranicu logu), diera 02–04, potom 05, 06
    names = [seg(1, 0xFE), seg(1, 0xFF), seg(2, 0), seg(2, 1), seg(2, 5), seg(2, 6)]
    _wal(tmp_path, 'st', '17-1', names, t0)
    raw = {'name': 'st', 'archive': [{'id': '17-1', 'min': names[0], 'max': names[-1]}],
           'backup': [_bk('old', 'full', t0 + 100, start_seg=seg(1, 0xFE)),
                      _bk('new', 'incr', t0 + 300, start_seg=seg(2, 5))]}
    r = recovery_logic.build(raw, repo_path=str(tmp_path))
    assert r['available'] and r['segments'] == 6 and r['segments_per_log'] == 256
    assert [(x['from'], x['to'], x['count']) for x in r['runs']] == [(seg(1, 0xFE), seg(2, 1), 4), (seg(2, 5), seg(2, 6), 2)]
    assert r['gaps'] == [{'after': seg(2, 1), 'before': seg(2, 5), 'missing': 3,
                          'from_ts': t0 + 180, 'to_ts': t0 + 240}]
    assert [b['pitr'] for b in r['backups']] == [False, True]      # stará záloha je pred dierou
    assert r['pitr_from_ts'] == t0 + 300 and r['pitr_to_ts'] == t0 + 300


def test_recovery_timeline_switch_is_not_gap(tmp_path):
    import recovery_logic
    names = [seg(1, 10), seg(1, 11), seg(3, 11, tli=2), seg(3, 12, tli=2)]
    _wal(tmp_path, 'st', '16-1', names, int(time.time()) - H)
    raw = {'name': 'st', 'archive': [{'id': '16-1'}], 'backup': [_bk('b', 'full', int(time.time()), start_seg=seg(3, 11, tli=2))]}
    r = recovery_logic.build(raw, repo_path=str(tmp_path))
    assert r['gaps'] == [] and len(r['runs']) == 2 and r['backups'][0]['pitr']


def test_recovery_no_archive_dir(tmp_path):
    import recovery_logic
    r = recovery_logic.build({'name': 'st', 'archive': [{'id': '17-1'}], 'backup': []}, repo_path=str(tmp_path))
    assert r['available'] is False and 'repo2' in r['reason']
    assert recovery_logic.build({'name': 'st', 'archive': []})['available'] is False


def test_recovery_endpoint(logged_in, monkeypatch):
    import recovery_logic
    monkeypatch.setattr(recovery_logic, 'get_pgbr_info', list)
    recovery_logic._cache.clear()
    assert logged_in.get('/api/recovery?stanza=nie').status_code == 404
    assert logged_in.get('/api/recovery?stanza=a;b').status_code == 400


# ---------- SLA report ----------
def test_report_statuses(fresh_audit, monkeypatch, app_module):
    import report_logic
    import timeline_logic
    now = datetime(2026, 9, 30, 12, 0).timestamp()
    good = [_bk(f'g{d}', 'incr', now - d * DAY + 600) for d in range(10)]
    bad = [_bk('b1', 'full', now - 9 * DAY), _bk('b2', 'incr', now - 2 * DAY)]       # 7 dní medzera
    info = [{'name': 'good', 'backup': good}, {'name': 'bad', 'backup': bad}, {'name': 'empty', 'backup': []}]
    for mod in (report_logic, timeline_logic):
        monkeypatch.setattr(mod, 'get_pgbr_info', lambda: info, raising=False)
    monkeypatch.setattr(report_logic, 'load_schedules', lambda: [
        {'stanza': s, 'type': 'incr', 'cron': '0 3 * * *'} for s in ('good', 'bad')])
    monkeypatch.setattr(report_logic, 'load_verify_history', dict)
    rep = report_logic.build(7, now)
    rows = {r['stanza']: r for r in rep['rows']}
    assert rows['good']['status'] == 'ok' and rows['good']['days_ok_pct'] == 100.0 and rows['good']['days_counted'] == 6
    assert rows['bad']['status'] == 'fail' and rows['bad']['max_gap_h'] >= 48
    assert rows['empty']['status'] == 'nodata'
    assert rep['summary'] == {**rep['summary'], 'stanzas': 3, 'ok': 1, 'fail': 1, 'nodata': 1}
    assert [r['stanza'] for r in rep['rows']] == ['bad', 'empty', 'good']          # problémy navrchu
    csv = report_logic.to_csv(rep)
    assert csv.startswith('﻿stanza;') and 'nevyhovuje' not in csv and 'bad;' in csv


def test_report_endpoints(logged_in, fresh_audit, monkeypatch):
    import report_logic
    import timeline_logic
    for mod in (report_logic, timeline_logic):
        monkeypatch.setattr(mod, 'get_pgbr_info', list, raising=False)
    assert logged_in.get('/api/report?days=30').get_json()['days'] == 30
    r = logged_in.get('/api/report.csv?days=7')
    assert r.status_code == 200 and r.mimetype == 'text/csv'
    assert fresh_audit.query(5, 0, {'action': 'export.report'})[0]                # export je v audite
    assert logged_in.get('/report').status_code == 200


# ---------- „Čo je nové“ ----------
MD = """# Changelog

## v2.0 — nová verzia

**2026-10-01** — FEATURE

- **FEATURE** — **tučné** a `kód`
  pokračovanie riadku
- **FIX (UI)** — oprava *kurzíva*

## v1.9 — stará
- **FIX** — nič
"""


def test_whatsnew_parse():
    import whatsnew
    e = whatsnew.parse_entry(MD, '2.0')
    assert e == {'version': '2.0', 'title': 'nová verzia', 'date': '2026-10-01', 'items': [
        {'tag': 'FEATURE', 'text': 'tučné a kód pokračovanie riadku'}, {'tag': 'FIX', 'text': 'oprava kurzíva'}]}
    assert whatsnew.parse_entry(MD, '2.1') is None
    assert whatsnew.parse_entry(MD, '1.9')['items'] == [{'tag': 'FIX', 'text': 'nič'}]


def test_whatsnew_endpoint(logged_in):
    import whatsnew
    d = logged_in.get('/api/whatsnew').get_json()
    assert d == {} or d['version'] == whatsnew.APP_VERSION
