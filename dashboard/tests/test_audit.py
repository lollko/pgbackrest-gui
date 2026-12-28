"""Audit log: čo sa zapisuje, čo nie (heslá, náhľad cronu), filtre, rotácia."""
import json

import pytest

from conftest import PASSWORD


@pytest.fixture
def audit_mod(app_module, tmp_path, monkeypatch):
    import audit
    monkeypatch.setattr(audit, 'AUDIT_FILE', str(tmp_path / 'audit.jsonl'))
    return audit


def entries(audit_mod):
    try:
        with open(audit_mod.AUDIT_FILE, encoding='utf-8') as f:
            return [json.loads(x) for x in f]
    except FileNotFoundError:
        return []


def test_login_logout_recorded_without_password(client, audit_mod):
    client.post('/login', data={'username': 'admin', 'password': 'zle-heslo-123'})
    client.post('/login', data={'username': 'admin', 'password': PASSWORD})
    client.get('/logout')
    e = entries(audit_mod)
    assert [(x['action'], x['result']) for x in e] == [('auth.login', 'denied'), ('auth.login', 'ok'),
                                                        ('auth.logout', 'ok')]
    assert e[0]['user'] == 'admin' and e[1]['auth'] == 'local' and e[1]['ip']
    # bez AD: lokálny účet explicitne break_glass=false; neúspešný pokus nemá sid
    assert e[1]['break_glass'] is False and e[1]['sid'] == e[2]['sid'] and 'sid' not in e[0]
    with open(audit_mod.AUDIT_FILE, encoding='utf-8') as f:
        raw = f.read()
    assert 'zle-heslo-123' not in raw and PASSWORD not in raw


def test_schedule_add_delete_recorded(logged_in, audit_mod):
    r = logged_in.post('/api/schedules', json={'stanza': 'prod-pg01', 'type': 'diff', 'cron': '15 3 * * 6'})
    sid = r.get_json()['id']
    logged_in.delete(f'/api/schedules/{sid}')
    add, delete = [x for x in entries(audit_mod) if x['action'].startswith('schedule.')]
    assert add['action'] == 'schedule.add' and add['result'] == 'ok' and add['user'] == 'admin'
    assert (add['stanza'], add['type'], add['cron'], add['id']) == ('prod-pg01', 'diff', '15 3 * * 6', sid)
    # pri mazaní sa zapíše aj čo presne sa zmazalo (v požiadavke je len ID)
    assert delete['action'] == 'schedule.delete'
    assert (delete['stanza'], delete['type'], delete['cron']) == ('prod-pg01', 'diff', '15 3 * * 6')


def test_rejected_denied_and_ignored(client, logged_in, audit_mod):
    logged_in.post('/api/backup', json={'stanza': 'prod-pg01', 'type': 'bogus'})
    logged_in.post('/api/cron-preview', json={'cron': '0 2 * * *'})       # len náhľad — nezapisuje sa
    logged_in.get('/api/schedules')                                     # čítanie — nezapisuje sa
    logged_in.get('/logout')
    # bez prihlásenia (401) a neexistujúca cesta: len journal, nie audit.jsonl
    client.post('/api/backup', json={'stanza': 'prod-pg01', 'type': 'full'})
    client.post('/api/' + 'x' * 3000)
    client.post('/api/check', json={'stanza': 'prod-pg01'}, headers={'Origin': 'http://evil'})   # CSRF 403
    e = [x for x in entries(audit_mod) if not x['action'].startswith('auth.')]
    assert [(x['action'], x['result'], x['status']) for x in e] == [('backup.start', 'rejected', 400)]
    assert 'neplatný typ' in e[0]['message']


def test_api_audit_filters_and_paging(logged_in, audit_mod):
    for i in range(5):
        audit_mod.record('schedule.add', 'ok', user='jan.novak@example.com', auth='ldap', stanza=f's{i}')
    audit_mod.record('backup.start', 'error', user='iny@example.com', auth='ldap', stanza='x')
    d = logged_in.get('/api/audit?action=schedule.&limit=2').get_json()
    assert [x['stanza'] for x in d['entries']] == ['s4', 's3'] and d['has_more']
    d = logged_in.get('/api/audit?action=schedule.&limit=2&offset=4').get_json()
    assert [x['stanza'] for x in d['entries']] == ['s0'] and not d['has_more']
    assert [x['stanza'] for x in logged_in.get('/api/audit?result=error').get_json()['entries']] == ['x']
    assert len(logged_in.get('/api/audit?user=jan&action=schedule.').get_json()['entries']) == 5
    assert logged_in.get('/api/audit?limit=abc').status_code == 400
    assert logged_in.get('/audit').status_code == 200


def test_rotation(audit_mod, monkeypatch):
    monkeypatch.setattr(audit_mod, 'AUDIT_MAX_BYTES', 400)
    monkeypatch.setattr(audit_mod, 'AUDIT_KEEP', 2)
    for i in range(20):
        audit_mod.record('check.run', 'ok', user='u', auth='local', stanza=f'stanza{i:02d}')
    import os
    # audit.jsonl.lock = flock pre web + plánovač (len POSIX), nie rotovaný súbor
    files = sorted(p for p in os.listdir(os.path.dirname(audit_mod.AUDIT_FILE))
                   if p.startswith('audit.jsonl') and not p.endswith('.lock'))
    assert files == ['audit.jsonl', 'audit.jsonl.1', 'audit.jsonl.2']
    got, _ = audit_mod.query(limit=100)
    assert got[0]['stanza'] == 'stanza19'                  # najnovší prvý, cez všetky súbory
    assert [x['stanza'] for x in got] == sorted((x['stanza'] for x in got), reverse=True)


def test_audit_page_requires_login(client):
    assert client.get('/api/audit').status_code == 401
