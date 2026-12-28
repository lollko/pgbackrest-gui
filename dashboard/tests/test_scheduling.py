"""rozvrh auto plánov, fronta súbežných záloh, interval zo zlúčených plánov."""
from datetime import UTC, datetime

import pytest

H, DAY = 3600, 86400


@pytest.fixture
def sl(app_module):
    import scheduler_logic
    return scheduler_logic


# ---------- rozvrh ----------
def test_prod_crons(sl):
    crons = sl._default_crons('prod-pg01', 'prod', 3)
    assert crons['full'].split()[4] == '3'
    assert crons['diff'].split()[4] == '0,1,2,4,5,6'
    m, h = crons['incr'].split()[:2]
    assert h in ('0-23/2', '1-23/2') and 0 <= int(m) <= 59
    for c in crons.values():
        sl.cron_to_trigger_kwargs(c)


def test_full_dow_is_sticky_and_by_name(sl):
    assert sl._full_dow('x', '15 3 * * 4') == 4                    # doterajší deň ostáva
    assert sl._full_dow('x', '15 3 * * 0') == sl._full_dow('x')    # nedeľa patrí verify
    assert sl._full_dow('x', 'zly cron') == sl._full_dow('x')
    days = [sl._full_dow(f's{i}') for i in range(50)]
    assert all(1 <= d <= 6 for d in days) and len(set(days)) > 3   # rozložené po týždni


def test_unknown_env_scheduled_as_prod(sl):
    assert sl._detect_stanza_type('prod-pg01') == 'prod'
    assert sl._detect_stanza_type('test-pg01') == 'nonprod'
    assert sl._detect_stanza_type('db1') == 'prod'


def test_auto_jobs_keep_full_day(sl, monkeypatch):
    monkeypatch.setattr(sl, 'add_cron_job', lambda *a: None)
    monkeypatch.setattr(sl, '_maybe_catchup_verify', lambda *a: None)
    monkeypatch.setattr(sl.scheduler, 'get_jobs', list)
    name = 'test-pg01'
    sl.save_schedules([{'id': f'auto_full_{name}', 'stanza': name, 'type': 'full', 'cron': '0 2 * * 5'},
                       {'id': f'auto_incr_{name}', 'stanza': name, 'type': 'incr', 'cron': '7 * * * *'}])
    try:
        # nová stanza pred ňou v zozname deň full neposunie
        sl._auto_verify_jobs(['aaa_nova', name])
        mine = {s['type']: s['cron'] for s in sl.load_schedules() if s['stanza'] == name}
        assert mine['full'].split()[4] == '5'
        assert '5' not in mine['diff'].split()[4].split(',')
        assert 'incr' not in mine                                  # nonprod hodinový incr zmizol
    finally:
        sl.save_schedules([])


@pytest.mark.parametrize('value', [None, '0', ''])
def test_auto_plans_off_by_default(sl, monkeypatch, value):
    """Bez AUTO_PLANS=1 nevznikne žiadny plán, verify ani catch-up; vlastné plány ostanú."""
    if value is None:
        monkeypatch.delenv('AUTO_PLANS')
    else:
        monkeypatch.setenv('AUTO_PLANS', value)
    created = []
    monkeypatch.setattr(sl, 'add_cron_job', lambda *a: created.append(a))
    monkeypatch.setattr(sl.scheduler, 'add_job', lambda **kw: created.append(kw))
    monkeypatch.setattr(sl.scheduler, 'get_jobs', list)
    own = {'id': 'job_1', 'stanza': 'prod-pg01', 'type': 'full', 'cron': '0 4 * * 0'}
    sl.save_schedules([own, {'id': 'auto_diff_prod-pg01', 'stanza': 'prod-pg01', 'type': 'diff', 'cron': '0 2 * * 1'}])
    try:
        sl._auto_verify_jobs(['prod-pg01', 'test-pg01'])
        assert created == []
        assert sl.load_schedules() == [own]
    finally:
        sl.save_schedules([])


def test_auto_plans_state_in_ui(logged_in, monkeypatch):
    assert 'AUTO_PLANS=1' not in logged_in.get('/server').get_data(as_text=True)
    monkeypatch.setenv('AUTO_PLANS', '0')
    assert 'AUTO_PLANS=1' in logged_in.get('/server').get_data(as_text=True)
    assert 'AUTO_PLANS=0' in logged_in.get('/').get_data(as_text=True)


# ---------- spúšťanie ----------
@pytest.fixture
def run(sl, monkeypatch, fake_popen, tmp_path):
    import audit
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    jobs = []
    monkeypatch.setattr(sl.scheduler, 'add_job', lambda **kw: jobs.append(kw))

    def go(btype, blockers=(), busy=(), attempt=0):
        monkeypatch.setattr(sl, 'stanza_blockers', lambda _s: list(blockers))
        monkeypatch.setattr(sl, 'running_backup_stanzas', lambda: set(busy))
        sl.run_backup_task('a', btype, attempt)
        return {'popen': fake_popen.calls, 'jobs': jobs, 'audit': audit.query(10, 0, {})[0]}
    return go


def _bk(btype):
    return {'command': 'backup', 'stanza': 'a', 'type': btype}


def test_incr_during_backup_is_silent(run):
    r = run('incr', [_bk('full')])
    assert r['popen'] == [] and r['jobs'] == [] and r['audit'] == []


def test_diff_waits_for_running_incr(run):
    r = run('diff', [_bk('incr')])
    assert r['popen'] == []
    assert r['jobs'][0]['id'] == 'retry_diff_a' and r['jobs'][0]['args'] == ['a', 'diff', 1]


def test_diff_skipped_when_full_runs(run):
    r = run('diff', [_bk('full')])
    assert r['popen'] == [] and r['jobs'] == [] and r['audit'][0]['action'] == 'backup.skipped'


def test_parallel_limit_queues_full(run, sl):
    busy = {f's{i}' for i in range(sl.BACKUP_MAX_PARALLEL)}
    r = run('full', busy=busy)
    assert r['popen'] == [] and r['jobs'][0]['id'] == 'retry_full_a'
    r = run('full', busy=busy, attempt=sl.BACKUP_QUEUE_RETRIES)
    assert len(r['jobs']) == 1 and r['audit'][0]['result'] == 'error'


def test_parallel_limit_incr_waits_then_skips_quietly(run, sl):
    busy = {f's{i}' for i in range(sl.BACKUP_MAX_PARALLEL)}
    r = run('incr', busy=busy)
    assert r['popen'] == [] and r['jobs'][0]['id'] == 'retry_incr_a'
    r = run('incr', busy=busy, attempt=sl.INCR_QUEUE_RETRIES)       # pred ďalším plánovaným
    assert len(r['jobs']) == 1 and r['audit'] == []


def test_under_limit_starts(run, sl):
    # vlastná stanza sa do limitu neráta
    r = run('full', busy={'a'} | {f's{i}' for i in range(sl.BACKUP_MAX_PARALLEL - 1)})
    assert r['popen'] == [['pgbackrest', '--stanza=a', 'backup', '--type=full']]


# ---------- interval zo zlúčených plánov ----------
def test_interval_merges_plans(sl):
    now = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)   # streda
    nonprod = [{'stanza': 'a', 'type': 'full', 'cron': '0 1 * * 1'},
               {'stanza': 'a', 'type': 'diff', 'cron': '0 6 * * 0,2,3,4,5,6'}]
    # Ne 6:00 -> Po 1:00 (19 h) -> Ut 6:00 (29 h); samotný diff by bol 48 h
    assert sl.backup_interval_s(nonprod, 'a', now) == 29 * H
    prod = [*nonprod, {'stanza': 'a', 'type': 'incr', 'cron': '30 1-23/2 * * *'}]
    assert sl.backup_interval_s(prod, 'a', now) == 2 * H
    monthly = [{'stanza': 'b', 'type': 'full', 'cron': '0 2 1 * *'}]
    assert sl.backup_interval_s(monthly, 'b', now) == 31 * DAY
