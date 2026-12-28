"""Oddelený plánovač (pgbrdashboard-scheduler): synchronizácia plánov, fronta
manuálnych akcií, heartbeat, reštart po deployi, záloha data/, zdravie AD."""
import json
import os
import subprocess
import sys
import tarfile
import time

import pytest

from conftest import APP_DIR


@pytest.fixture
def rt(app_module):
    import scheduler_runtime
    return scheduler_runtime


@pytest.fixture
def web_without_scheduler(app_module, monkeypatch, tmp_path):
    """Web v režime, keď plánuje samostatná služba (APScheduler tu nebeží)."""
    import scheduler_ipc
    from flask_apscheduler import APScheduler
    monkeypatch.setattr(APScheduler, 'running', property(lambda _s: False))
    monkeypatch.setattr(scheduler_ipc, 'QUEUE_DIR', str(tmp_path / 'queue'))
    monkeypatch.setattr(scheduler_ipc, 'STATE_FILE', str(tmp_path / 'state.json'))
    return scheduler_ipc


# ---------- synchronizácia schedules.json -> APScheduler ----------
def test_sync_jobs_from_file(rt):
    from scheduler_logic import load_schedules, save_schedules, scheduler
    base = load_schedules()
    try:
        save_schedules([*base, {'id': 'job_sync_test', 'stanza': 'prod-pg01', 'type': 'incr', 'cron': '7 * * * *'}])
        rt.sync_jobs_from_file()
        job = scheduler.get_job('job_sync_test')
        assert job and rt.next_runs()['job_sync_test']['cron'].startswith('7 ')
        save_schedules([*base, {'id': 'job_sync_test', 'stanza': 'prod-pg01', 'type': 'incr', 'cron': '9 * * * *'}])
        rt.sync_jobs_from_file()
        assert rt.next_runs()['job_sync_test']['cron'].startswith('9 ')     # zmenený cron
        save_schedules(base)
        rt.sync_jobs_from_file()
        assert scheduler.get_job('job_sync_test') is None                    # zmazaný
        assert any(j.startswith('auto_verify_') for j in rt.next_runs())    # auto verify nechá tak
    finally:
        save_schedules(base)
        rt.sync_jobs_from_file()


# ---------- web bez plánovača: fronta ----------
def test_backup_and_verify_go_to_queue(logged_in, web_without_scheduler):
    ipc = web_without_scheduler
    r = logged_in.post('/api/backup', json={'stanza': 'prod-pg01', 'type': 'incr'})
    assert r.status_code == 200 and r.get_json()['queued'] is True
    assert logged_in.post('/api/backup', json={'stanza': 'prod-pg01', 'type': 'full'}).status_code == 409
    r = logged_in.post('/api/verify', json={'stanza': 'prod-pg01'})
    assert r.get_json()['status'] == 'STARTED'
    assert logged_in.get('/api/verify-status?stanza=prod-pg01').get_json()['status'] == 'RUNNING'
    items = ipc.pending()
    assert [(i['action'], i['stanza'], i.get('type'), i['user']) for i in items] == [
        ('backup', 'prod-pg01', 'incr', 'admin'), ('verify', 'prod-pg01', None, 'admin')]


def test_schedules_without_scheduler(logged_in, web_without_scheduler):
    r = logged_in.post('/api/schedules', json={'stanza': 'prod-pg01', 'type': 'diff', 'cron': '1 2 * * 3'})
    assert r.status_code == 200
    sid = r.get_json()['id']
    listed = {s['id']: s for s in logged_in.get('/api/schedules').get_json()}
    assert listed[sid]['next_run_str'] == 'čaká na plánovač'
    assert logged_in.post('/api/schedules', json={'stanza': 'prod-pg01', 'type': 'diff',
                                                  'cron': '99 2 * * *'}).status_code == 400
    logged_in.delete(f'/api/schedules/{sid}')


def test_process_queue(rt, web_without_scheduler, monkeypatch, fake_popen):
    ipc = web_without_scheduler
    started, jobs = fake_popen.calls, []

    class FakeSched:
        def add_job(self, **kw):
            jobs.append(kw)
    monkeypatch.setattr(rt, 'scheduler', FakeSched())
    monkeypatch.setattr(rt, 'stanza_blockers', lambda s: [{'command': 'backup'}] if s == 'busy01' else [])
    ipc.enqueue('backup', stanza='prod-pg01', type='full', user='u')
    ipc.enqueue('backup', stanza='busy01', type='incr', user='u')          # obsadená — nespustí
    ipc.enqueue('backup', stanza='../etc', type='full', user='u')          # neplatná — nespustí
    ipc.enqueue('verify', stanza='prod-pg01', user='u')
    with open(os.path.join(ipc.QUEUE_DIR, 'zly.json'), 'w', encoding='utf-8') as f:
        f.write('{nie json')
    rt.process_queue()
    assert started == [['pgbackrest', '--stanza=prod-pg01', 'backup', '--type=full']]
    assert [(j['id'], j['kwargs']) for j in jobs] == [('manual_verify_prod-pg01', {'manual': True, 'user': 'u'})]
    assert ipc.pending() == [] and os.path.exists(os.path.join(ipc.QUEUE_DIR, 'zly.json.bad'))


# ---------- heartbeat / stav ----------
def test_heartbeat_and_health(logged_in, rt, web_without_scheduler, monkeypatch):
    ipc = web_without_scheduler
    assert rt.status()['alive'] is False
    assert logged_in.get('/api/health').get_json()['checks']['scheduler'] == 'nebeží'
    ipc.write_state({'mode': 'service', 'jobs': [{'id': 'auto_verify_x', 'next_run': 2000000000,
                                                  'stanza': 'x', 'type': 'verify', 'cron': '20 9 * * sun'}]})
    st = rt.status()
    assert st['alive'] and st['mode'] == 'service' and st['heartbeat_age_s'] <= 1
    assert logged_in.get('/api/health').get_json()['checks']['scheduler'] == 'ok'
    assert rt.next_runs()['auto_verify_x']['next_run'] == 2000000000
    with open(ipc.STATE_FILE, encoding='utf-8') as f:
        old = json.load(f)
    old['heartbeat'] = int(time.time()) - 600
    with open(ipc.STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(old, f)
    assert rt.status()['alive'] is False
    assert logged_in.get('/api/health').get_json()['checks']['scheduler'].startswith('nebeží (')


def test_write_heartbeat_embedded(rt, tmp_path, monkeypatch):
    import scheduler_ipc
    monkeypatch.setattr(scheduler_ipc, 'STATE_FILE', str(tmp_path / 's.json'))
    rt.write_heartbeat()
    st = scheduler_ipc.read_state()
    assert st['mode'] == 'embedded' and st['pid'] == os.getpid()
    assert any(j['id'].startswith('auto_verify_') and j['type'] == 'verify' for j in st['jobs'])


def test_restart_after_deploy_waits_for_idle(rt, monkeypatch):
    kills = []
    monkeypatch.setitem(rt._rt, 'mode', 'service')
    monkeypatch.setitem(rt._rt, 'pending_restart_since', None)
    monkeypatch.setattr(rt, 'load_version_info', lambda: {'version': '99.0', 'package': 'pgbrdashboard-99.0-abc.tar.gz'})
    monkeypatch.setattr(rt.os, 'kill', lambda pid, sig: kills.append(sig))
    monkeypatch.setattr(rt.ipc, 'pending', lambda *a, **k: [])
    monkeypatch.setattr(rt, 'own_pgbackrest_children', lambda: [4242])     # beží záloha
    rt._check_restart()
    assert kills == [] and rt._rt['pending_restart_since']
    monkeypatch.setattr(rt, 'own_pgbackrest_children', list)
    rt._check_restart()
    assert len(kills) == 1                                                 # nič nebeží -> SIGTERM
    monkeypatch.setitem(rt._rt, 'mode', 'embedded')                        # web sa sám nereštartuje
    rt._check_restart()
    assert len(kills) == 1


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='flock len na POSIX')
def test_lock_is_exclusive(app_module):
    import scheduler_ipc
    assert scheduler_ipc.try_lock()           # drží ho web (embedded) v tomto procese
    code = (f"import sys; sys.path.insert(0, {os.path.abspath(APP_DIR)!r}); import scheduler_ipc as i; "
            "print(i.try_lock())")
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=os.environ, check=True)
    assert out.stdout.strip() == 'False'


# ---------- záloha data/ ----------
def test_data_backup(app_module, tmp_path, monkeypatch):
    import data_backup
    import scheduler_ipc
    data = tmp_path / 'data'
    (data / 'queue').mkdir(parents=True)
    (data / 'schedules.json').write_text('[]', encoding='utf-8')
    (data / 'audit.jsonl').write_text('{}\n', encoding='utf-8')
    (data / 'scheduler.lock').write_text('1', encoding='utf-8')
    (data / 'queue' / 'x.json').write_text('{}', encoding='utf-8')
    (data / 'schedules.json.corrupt-20260101').write_text('x', encoding='utf-8')
    monkeypatch.setattr(scheduler_ipc, 'DATA_DIR', str(data))
    monkeypatch.setattr(data_backup, 'DATA_BACKUP_DIR', str(tmp_path / 'bk'))
    monkeypatch.setattr(data_backup, 'DATA_BACKUP_KEEP', 2)
    monkeypatch.setattr(data_backup, '_last', dict.fromkeys(('ok', 'ts', 'file', 'error', 'size')))
    for i in range(3):
        r = data_backup.run()
        assert r['ok'] and os.path.exists(r['file'])
        os.utime(r['file'], (time.time() - 100 + i, time.time() - 100 + i))
        os.rename(r['file'], r['file'].replace('.tar.gz', f'-{i}.tar.gz'))
    files = data_backup.backups()
    assert len(files) == 2                                  # rotácia
    with tarfile.open(files[0][0]) as t:
        assert sorted(t.getnames()) == ['data/audit.jsonl', 'data/schedules.json']
    if os.name == 'posix':
        assert oct(os.stat(files[0][0]).st_mode & 0o777) == '0o600'
    assert data_backup.age_h({'data_backup': {'ok': True, 'ts': time.time() - 7200}}) == 2.0
    assert data_backup.age_h({'started': time.time() - 3600}) < 0.1   # posledný súbor pred ~100 s


def test_data_backup_never_ran_counts_from_start(app_module, tmp_path, monkeypatch):
    import data_backup
    monkeypatch.setattr(data_backup, 'DATA_BACKUP_DIR', str(tmp_path / 'nic'))
    assert data_backup.age_h({'started': time.time() - 50 * 3600}) == 50.0
    assert data_backup.age_h({}) is None


# ---------- zdravie AD ----------
def test_ldap_health(app_module, tmp_path, monkeypatch):
    import ldap_auth
    import ldap_health

    class Conn:
        def unbind(self):
            pass
    monkeypatch.setattr(ldap_auth, 'ENABLED', True)
    monkeypatch.setattr(ldap_auth, 'LDAP_URLS', ['ldaps://dc1.example:636', 'ldaps://dc2.example:636'])
    monkeypatch.setattr(ldap_auth, 'config_errors', list)
    monkeypatch.setattr(ldap_health, 'HEALTH_FILE', str(tmp_path / 'ldap.json'))
    now = time.time()
    monkeypatch.setattr(ldap_health, 'cert_not_after',
                        lambda url: now + (200 if 'dc1' in url else 20) * 86400 + 60)
    monkeypatch.setattr(ldap_auth, '_bind', lambda *_: Conn())
    r = ldap_health.run()
    assert r['ok'] and r['cert_days_left'] == 20             # najkratšie platný certifikát
    st = ldap_health.status()
    assert st['ok'] and not st['stale'] and st['cert_days_left'] == 20
    monkeypatch.setattr(ldap_auth, '_bind', lambda *_: None)     # zlé heslo servisného účtu
    r = ldap_health.run()
    assert not r['ok'] and 'servisný účet' in r['error']

    def bad_cert(url):
        raise OSError('certificate verify failed')
    monkeypatch.setattr(ldap_health, 'cert_not_after', bad_cert)
    monkeypatch.setattr(ldap_auth, '_bind', lambda *_: Conn())
    r = ldap_health.run()
    assert not r['ok'] and 'certificate verify failed' in r['error']


def test_zabbix_new_fields(client, web_without_scheduler, monkeypatch):
    import auth
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'zbx-test')
    web_without_scheduler.write_state({'mode': 'service', 'pending_restart': True,
                                       'data_backup': {'ok': False, 'ts': None}})
    d = client.get('/api/zabbix', headers={'X-Auth-Token': 'zbx-test'}).get_json()
    assert (d['scheduler_ok'], d['scheduler_mode'], d['scheduler_pending_restart']) == (1, 'service', 1)
    assert d['data_backup_ok'] == 0 and d['ldap_enabled'] == 0 and d['ldap_ok'] is None
