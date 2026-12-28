"""názov stanzy a label bez koncového nového riadku. `$` v regexe
pripúšťal 'meno\\n' (re.match: `$` sedí aj pred koncovým \\n) — cesty bez
strip() (/api/logs, /api/maintenance/<stanza>, /stanza/<name>) ho brali ako
platný názov."""
import pytest


@pytest.mark.parametrize('value', ['prod-pg01\n', 'a\n', '\n'])
def test_trailing_newline_is_not_valid(env, value):
    from common import is_valid_label, is_valid_stanza
    assert not is_valid_stanza(value)
    assert not is_valid_label(value)


def test_plain_names_still_valid(env):
    from common import is_valid_label, is_valid_stanza
    assert is_valid_stanza('prod-pg01')
    assert is_valid_stanza('a_b-C9')
    assert is_valid_label('20261103-010000F_20261104-010000D')


def test_logs_rejects_trailing_newline(logged_in):
    r = logged_in.get('/api/logs?stanza=prod-pg01%0A')
    assert r.status_code == 400


def test_maintenance_stop_rejects_trailing_newline(logged_in):
    r = logged_in.delete('/api/maintenance/prod-pg01%0A')
    assert r.status_code == 400


def test_stanza_page_trailing_newline_is_404(logged_in):
    r = logged_in.get('/stanza/prod-pg01%0A')
    assert r.status_code == 404
