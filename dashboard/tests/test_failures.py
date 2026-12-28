"""zlyhané behy v detaile stanzy, kolízia incr/diff v tej istej minúte."""
import os
import time
from datetime import datetime

import pytest


@pytest.fixture
def sl(app_module):
    import scheduler_logic
    return scheduler_logic


@pytest.fixture
def fresh_audit(app_module, tmp_path, monkeypatch):
    import audit
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    return audit


class _Running:
    """Proces, ktorý ešte beží (poll() -> None)."""
    def poll(self):
        return None


# ---------- kolízia v tej istej minúte ----------
def test_incr_never_on_quarter_hour(sl):
    for i in range(40):
        m = int(sl._default_crons(f'prod-pg{i:02d}', 'prod', 3)['incr'].split()[0])
        assert m % 15, m                     # full/diff štartujú len na :00/:15/:30/:45


def test_backup_started_this_second_blocks_second_job(sl, monkeypatch, fake_popen, fresh_audit):
    """incr a diff tej istej stanzy v tej istej sekunde — v /proc ešte nič nie je."""
    jobs = []
    monkeypatch.setattr(sl.scheduler, 'add_job', lambda **kw: jobs.append(kw))
    monkeypatch.setattr(sl, 'stanza_blockers', lambda _s: [])
    monkeypatch.setattr(sl, 'list_pgbackrest_processes', lambda **_k: [])
    monkeypatch.setitem(sl._spawned, 'a', (_Running(), 'incr'))     # incr práve spustený
    sl.run_backup_task('a', 'diff')
    assert fake_popen.calls == []
    assert jobs[0]['id'] == 'retry_diff_a'                          # diff počká na incr
    sl.run_backup_task('a', 'incr')
    assert fake_popen.calls == [] and len(jobs) == 1                # druhý incr ticho vynechaný


def test_lock_error_is_retried(sl, monkeypatch, fake_popen, fresh_audit):
    jobs = []
    monkeypatch.setattr(sl.scheduler, 'add_job', lambda **kw: jobs.append(kw))
    monkeypatch.setattr(sl.threading, 'Thread', lambda target, **_k: type('T', (), {'start': lambda _s: target()})())
    fake_popen.rc = sl.LOCK_ERROR_RC
    try:
        sl.spawn_backup('a', 'diff', 'plan')
        sl.spawn_backup('b', 'diff', 'retry')                       # retry sa už znova neopakuje
    finally:
        fake_popen.rc = 0
    assert [j['id'] for j in jobs] == ['retry_diff_a']


# ---------- zlyhané behy ----------
def test_failures_with_log_excerpt(app_module, fresh_audit, tmp_path, monkeypatch):
    import failures_logic
    started = int(time.time()) - 3600
    t = datetime.fromtimestamp(started).strftime('%Y-%m-%d %H:%M:%S')
    log = tmp_path / 'a-backup.log'
    log.write_text(
        '2020-01-01 00:00:00.000 P00   INFO: backup command begin 2.59: --stanza=a\n'
        f'{t}.061 P00   INFO: backup command begin 2.59: --stanza=a --type=diff\n'
        f'{t}.070 P00  ERROR: [050]: unable to acquire lock on file \'/tmp/pgbackrest/a-backup.lock\'\n'
        f'{t}.071 P00   INFO: backup command end: aborted with exception [050]\n', encoding='utf-8')
    monkeypatch.setattr(failures_logic, 'LOG_PATH', str(tmp_path))
    fresh_audit.system('backup.finished', 'error', stanza='a', type='diff', trigger='plan', rc=50,
                       started=started, duration_s=0)
    fresh_audit.system('backup.finished', 'ok', stanza='a', type='incr', rc=0, started=started)
    fresh_audit.system('backup.skipped', 'error', stanza='a', type='full', reason='stále beží verify')
    fresh_audit.system('backup.finished', 'error', stanza='ab', type='diff', rc=56, started=started)
    runs = failures_logic.get('a', 30)
    assert [r['action'] for r in runs] == ['backup.skipped', 'backup.finished']
    lock = runs[1]
    assert 'zamykal iný beh' in lock['cause'] and 'Plánovači' in lock['hint']
    assert len(lock['log']) == 3 and '[050]' in lock['log'][1]      # nie riadok z 2020
    assert runs[0]['cause'] == 'Záloha sa nespustila: stále beží verify.' and runs[0]['log'] == []


def test_failures_api(logged_in, fresh_audit):
    fresh_audit.system('backup.finished', 'error', stanza='prod-pg01', type='incr', rc=50, started=int(time.time()))
    r = logged_in.get('/api/failures?stanza=prod-pg01')
    assert r.status_code == 200 and r.json['runs'][0]['rc'] == 50
    assert logged_in.get('/api/failures?stanza=../x').status_code == 400


def test_log_excerpt_missing_file(app_module):
    import failures_logic
    assert failures_logic.log_excerpt(os.path.join('nie', 'je.log'), time.time(), time.time()) == []


def test_explain_unknown_code_uses_log_message(app_module):
    import failures_logic
    log = ["2026-10-02 05:45:00.059 P00  ERROR: [082]: WAL segment 000000010000000000000001 was not archived"]
    x = failures_logic.explain({'action': 'backup.finished', 'rc': 82}, log)
    assert 'kód 82' in x['cause'] and 'was not archived' in x['cause']
    v = failures_logic.explain({'action': 'verify.finished', 'rc': 1})
    assert v['cause'].startswith('Verify našiel problém') and 'verify log' in v['hint']


def test_report_shows_causes(logged_in, fresh_audit, monkeypatch):
    import monitoring_logic
    import report_logic
    now = time.time()
    info = [{'name': 'prod-pg01', 'backup': [
        {'type': 'full', 'error': False, 'timestamp': {'start': now - 3600, 'stop': now - 3000}}]}]
    monkeypatch.setattr(report_logic, 'get_pgbr_info', lambda: info)
    monkeypatch.setattr(monitoring_logic, 'get_pgbr_info', lambda: info)
    import timeline_logic
    monkeypatch.setattr(timeline_logic, '_cache', {'key': None, 'ts': 0, 'data': None})
    fresh_audit.system('backup.finished', 'error', stanza='prod-pg01', type='diff', rc=50, started=int(now - 600))
    fresh_audit.system('verify.finished', 'error', stanza='prod-pg01', rc=1, started=int(now - 500))
    row = logged_in.get('/api/report?days=7').json['rows'][0]
    assert row['failed_runs'] == 1 and len(row['failures']) == 1          # verify má vlastný stĺpec
    assert row['failures'][0]['what'] == 'DIFF' and 'zamykal' in row['failures'][0]['cause']
    csv = logged_in.get('/api/report.csv?days=7').get_data(as_text=True)
    assert 'príčiny zlyhaní' in csv and 'DIFF: Stanzu práve zamykal' in csv


def test_whatsnew_bold_across_line_break(app_module):
    import whatsnew
    md = '## v9.9 — x\n\n**2026-10-02** — FIX\n\n- **FIX** — padli do **tej istej\n  minúty** a `kód`\n'
    assert whatsnew.parse_entry(md, '9.9')['items'][0]['text'] == 'padli do tej istej minúty a kód'
