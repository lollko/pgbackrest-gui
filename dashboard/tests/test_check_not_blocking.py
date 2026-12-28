"""`pgbackrest check` (version check plánovača) neblokuje zálohu;
opakovanie zálohy/verify má náhodný posun, aby sa nezaseklo vo fáze
s 5-min intervalovým jobom."""
from datetime import datetime, timedelta

import pytest


def _proc(command, stanza='a', btype=None):
    return {'pid': 1, 'stanza': stanza, 'command': command, 'type': btype, 'age_s': 5, 'cmd': ''}


@pytest.fixture
def procs(app_module, monkeypatch):
    """Nastaví „bežiace“ pgbackrest procesy pre stanza_blockers."""
    import monitoring_logic
    state = []
    monkeypatch.setattr(monitoring_logic, 'list_pgbackrest_processes', lambda with_age=True: list(state))
    return state


def test_check_is_not_a_blocker(procs):
    import monitoring_logic
    procs += [_proc('check'), _proc('archive-push'), _proc('backup', 'b')]
    assert monitoring_logic.stanza_blockers('a') == []
    assert not monitoring_logic.is_stanza_busy('a')
    procs.append(_proc('verify'))
    assert [p['command'] for p in monitoring_logic.stanza_blockers('a')] == ['verify']


def test_incr_starts_while_version_check_runs(app_module, procs, monkeypatch, fake_popen, tmp_path):
    """Bežiaci version check plánovaný INCR nezdrží."""
    import audit
    import scheduler_logic as sl
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    jobs = []
    monkeypatch.setattr(sl.scheduler, 'add_job', lambda **kw: jobs.append(kw))
    monkeypatch.setattr(sl, 'running_backup_stanzas', set)
    procs.append(_proc('check'))
    sl.run_backup_task('a', 'incr')
    assert len(fake_popen.calls) == 1 and jobs == []


def test_retry_has_jitter(app_module, monkeypatch):
    import scheduler_logic as sl
    seen = set()
    for _ in range(50):
        before = datetime.now()
        at = sl._retry_at(sl.BACKUP_RETRY_DELAY)
        off = (at - before - sl.BACKUP_RETRY_DELAY).total_seconds()
        assert -1 <= off <= sl.RETRY_JITTER_S + 1
        seen.add(round(off))
    assert len(seen) > 5                       # naozaj sa mení, nie konštanta


def test_backup_and_verify_retry_use_jitter(app_module, monkeypatch):
    import scheduler_logic as sl
    jobs = []
    monkeypatch.setattr(sl.scheduler, 'add_job', lambda **kw: jobs.append(kw))
    monkeypatch.setattr(sl, '_retry_at', lambda delay: datetime(2030, 1, 1) + delay)
    sl._schedule_backup_retry('a', 'incr', 0, 'test')
    sl._retry_verify('a', 0, 'test')
    assert jobs[0]['run_date'] == datetime(2030, 1, 1) + timedelta(minutes=10)
    assert jobs[1]['run_date'] == datetime(2030, 1, 1) + timedelta(minutes=15)


def test_incr_queue_ends_before_next_incr(app_module):
    import scheduler_logic as sl
    worst = sl.INCR_QUEUE_RETRIES * (sl.BACKUP_RETRY_DELAY + timedelta(seconds=sl.RETRY_JITTER_S))
    assert worst <= timedelta(hours=2)
