"""záloha, ktorá spadla uprostred kopírovania, je zlyhaná (nie STALLED);
príznak error z pgbackrest info = záloha s chybami (label do metrík);
validácia stanzy/labelu bez koncového '\\n'."""
from datetime import datetime, timedelta


def _ts(dt):
    return dt.strftime('%Y-%m-%d %H:%M:%S.000')


def _write(env, stanza, lines):
    (env / 'logs' / f'{stanza}-backup.log').write_text(''.join(f'{x}\n' for x in lines), encoding='utf-8')


def test_aborted_run_with_progress_is_failed_not_stalled(env):
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(hours=2)        # >10 min -> predtým "stalled"
    _write(env, 'abrt', [
        f'{_ts(t0)} P00   INFO: backup command begin 2.59.1: --stanza=abrt --type=incr',
        f'{_ts(t0 + timedelta(seconds=10))} P01 DETAIL: backup file h:/pg/base/1 (bundle 1/1, 1GB, 40.00%) checksum x',
        f'{_ts(t0 + timedelta(seconds=20))} P01 DETAIL: backup file h:/pg/base/2 (bundle 1/2, 1GB, 75.00%) checksum x',
        f'{_ts(t0 + timedelta(seconds=80))} P00  ERROR: [082]: WAL segment 000000010000001F000000A2 was not archived before the 60000ms timeout',
        f'{_ts(t0 + timedelta(seconds=80))} P00   INFO: backup command end: aborted with exception [082]',
    ])
    st = get_backup_status('abrt')
    assert st['running'] is False and st['stalled'] is False
    assert st['failed'] is True
    assert '[082]' in st['error'] and 'ERROR' in st['error']
    assert st['percent'] == 75.0
    assert st['failed_at'] == _ts(t0 + timedelta(seconds=80))


def test_terminated_without_error_line_is_failed(env):
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=1)
    _write(env, 'sig', [
        f'{_ts(t0)} P00   INFO: backup command begin 2.59.1: --stanza=sig',
        f'{_ts(t0 + timedelta(seconds=5))} P01 DETAIL: backup file h:/pg/base/1 (10MB, 10.00%) checksum x',
        f'{_ts(t0 + timedelta(seconds=9))} P00   INFO: backup command end: terminated on signal [SIGTERM]',
    ])
    st = get_backup_status('sig')
    assert st['running'] is False and st['failed'] is True
    assert 'terminated on signal' in st['error']


def test_new_run_after_failure_is_running(env):
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=30)
    t1 = datetime.now() - timedelta(seconds=30)
    _write(env, 'retry', [
        f'{_ts(t0)} P00   INFO: backup command begin 2.59.1: --stanza=retry',
        f'{_ts(t0)} P01 DETAIL: backup file h:/pg/base/1 (10MB, 10.00%) checksum x',
        f'{_ts(t0)} P00  ERROR: [039]: remote-0 process terminated unexpectedly',
        f'{_ts(t0)} P00   INFO: backup command end: aborted with exception [039]',
        f'{_ts(t1)} P00   INFO: backup command begin 2.59.1: --stanza=retry',
        f'{_ts(t1)} P01 DETAIL: backup file h:/pg/base/1 (10MB, 20.00%) checksum x',
    ])
    st = get_backup_status('retry')
    assert st['running'] is True and st['error'] is None
    assert not st.get('failed')


def test_completed_run_is_not_failed(env):
    from log_logic import get_backup_status
    t0 = datetime.now() - timedelta(minutes=5)
    _write(env, 'okrun', [
        f'{_ts(t0)} P00   INFO: backup command begin 2.59.1: --stanza=okrun',
        f'{_ts(t0)} P01 DETAIL: backup file h:/pg/base/1 (10MB, 100.00%) checksum x',
        f'{_ts(t0)} P00   INFO: backup command end: completed successfully (1000ms)',
    ])
    st = get_backup_status('okrun')
    assert st['running'] is False and st['error'] is None and st['percent'] == 100
    assert not st.get('failed')


def test_metrics_carry_label_of_backup_with_errors(env, monkeypatch):
    import monitoring_logic
    info = [{'name': 'chk', 'status': {'code': 0, 'message': 'ok'}, 'archive': [], 'backup': [
        {'label': '20261201-010000F', 'type': 'full', 'timestamp': {'start': 1, 'stop': 2},
         'info': {'size': 1, 'delta': 1}},
        {'label': '20261202-010000F_20261202-020000I', 'type': 'incr', 'error': True,
         'timestamp': {'start': 3, 'stop': 4}, 'info': {'size': 1, 'delta': 1}},
    ]}]
    monkeypatch.setattr(monitoring_logic, 'get_pgbr_info', lambda: info)
    monkeypatch.setattr(monitoring_logic, 'list_pgbackrest_processes', lambda with_age=True: [])
    m = monitoring_logic.get_zabbix_metrics()['stanzas']['chk']
    assert m['last_backup_failed'] is True and m['status'] == 'ERROR'
    assert m['last_backup_label'] == '20261202-010000F_20261202-020000I'
    assert m['last_success_timestamp'] == 2


def test_stanza_and_label_reject_trailing_newline():
    from common import is_valid_label, is_valid_stanza
    assert is_valid_stanza('prod-pg01')
    assert not is_valid_stanza('abc\n')
    assert not is_valid_stanza('')
    assert is_valid_label('20261202-010000F_20261202-020000I')
    assert not is_valid_label('20261202-010000F\n')


def test_detail_template_shows_failed_run(logged_in):
    html = logged_in.get('/stanza/abc').get_data(as_text=True)
    assert 'v-if="backupFailed"' in html
    assert 'dobehla s chybami' in html
