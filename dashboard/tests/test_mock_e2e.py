"""Komplexný End-to-End test na mockovaných dátach s viacerými scenármi stanz,
overením HTML renderovania, API endpointov, statických assetov, Jinja2 šablón
a UI visibility kontrol.
"""
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import unquote

import pytest

NOW = int(time.time())

MOCK_INFO = [
    # 1. Produkčná stanzy v poriadku (OK)
    {
        "name": "prod-pg01",
        "status": {"code": 0, "message": "ok"},
        "repo": [{"key": 1, "cipher": "aes-256-cbc", "status": {"code": 0, "message": "ok"}}],
        "archive": [{"id": "16-1", "min": "000000010000000100000001", "max": "000000010000000100000020"}],
        "backup": [
            {
                "label": "20261001-010000F",
                "type": "full",
                "timestamp": {"start": NOW - 86400 * 5, "stop": NOW - 86400 * 5 + 3600},
                "info": {"size": 500 * 1024**3, "delta": 500 * 1024**3, "repository": {"delta": 150 * 1024**3}},
            },
            {
                "label": "20261005-020000D",
                "type": "diff",
                "timestamp": {"start": NOW - 86400, "stop": NOW - 86400 + 1200},
                "info": {"size": 510 * 1024**3, "delta": 20 * 1024**3, "repository": {"delta": 8 * 1024**3}},
            },
            {
                "label": "20261006-180000I",
                "type": "incr",
                "timestamp": {"start": NOW - 1800, "stop": NOW - 1200},
                "info": {"size": 512 * 1024**3, "delta": 2 * 1024**3, "repository": {"delta": 500 * 1024**2}},
            },
        ],
    },
    # 2. Testovacia / nonprod stanzy (OK, bez INCR)
    {
        "name": "test-pg01",
        "status": {"code": 0, "message": "ok"},
        "repo": [{"key": 1, "cipher": "none", "status": {"code": 0, "message": "ok"}}],
        "archive": [{"id": "15-1", "min": "000000010000000200000001", "max": "000000010000000200000010"}],
        "backup": [
            {
                "label": "20261002-010000F",
                "type": "full",
                "timestamp": {"start": NOW - 86400 * 4, "stop": NOW - 86400 * 4 + 1800},
                "info": {"size": 50 * 1024**3, "delta": 50 * 1024**3, "repository": {"delta": 20 * 1024**3}},
            },
            {
                "label": "20261006-020000D",
                "type": "diff",
                "timestamp": {"start": NOW - 3600 * 10, "stop": NOW - 3600 * 10 + 600},
                "info": {"size": 52 * 1024**3, "delta": 3 * 1024**3, "repository": {"delta": 1 * 1024**3}},
            },
        ],
    },
    # 3. Produkčná stanzy so zastaranou zálohou (STALE / WARNING)
    {
        "name": "prod-pg02",
        "status": {"code": 0, "message": "ok"},
        "repo": [{"key": 1, "cipher": "aes-256-cbc", "status": {"code": 0, "message": "ok"}}],
        "archive": [{"id": "16-1", "min": "000000010000000300000001", "max": "000000010000000300000005"}],
        "backup": [
            {
                "label": "20261004-010000F",
                "type": "full",
                "timestamp": {"start": NOW - 86400 * 3, "stop": NOW - 86400 * 3 + 3600},
                "info": {"size": 200 * 1024**3, "delta": 200 * 1024**3, "repository": {"delta": 70 * 1024**3}},
            },
        ],
    },
    # 4. Produkčná stanzy v chybe (ERROR - posledná záloha zlyhala)
    {
        "name": "prod-pg03",
        "status": {"code": 1, "message": "missing stanza path"},
        "repo": [{"key": 1, "cipher": "aes-256-cbc", "status": {"code": 1, "message": "missing stanza path"}}],
        "archive": [],
        "backup": [
            {
                "label": "20261005-010000F",
                "type": "full",
                "error": True,
                "timestamp": {"start": NOW - 86400, "stop": NOW - 86400 + 300},
                "info": {"size": 0, "delta": 0, "repository": {"delta": 0}},
            },
        ],
    },
    # 5. Produkčná stanzy s bežiacou zálohou (RUNNING)
    {
        "name": "prod-pg04",
        "status": {"code": 0, "message": "ok"},
        "repo": [{"key": 1, "cipher": "aes-256-cbc", "status": {"code": 0, "message": "ok"}}],
        "archive": [{"id": "16-1", "min": "000000010000000400000001", "max": "000000010000000400000015"}],
        "backup": [
            {
                "label": "20261005-010000F",
                "type": "full",
                "timestamp": {"start": NOW - 86400, "stop": NOW - 86400 + 3600},
                "info": {"size": 300 * 1024**3, "delta": 300 * 1024**3, "repository": {"delta": 100 * 1024**3}},
            },
        ],
    },
]


@pytest.fixture
def mock_pbr_env(monkeypatch, env, app_module):
    """Nainštaluje mockované dáta do appky a jej modulov."""
    import monitoring_logic
    import recovery_logic
    import routes_api
    import routes_schedules
    import routes_zabbix

    monkeypatch.setattr(monitoring_logic, 'get_pgbr_info', lambda: MOCK_INFO)
    monkeypatch.setattr(routes_api, 'get_pgbr_info', lambda: MOCK_INFO)
    monkeypatch.setattr(routes_schedules, 'get_pgbr_info', lambda: MOCK_INFO)
    monkeypatch.setattr(routes_zabbix, 'get_pgbr_info', lambda: MOCK_INFO)
    monkeypatch.setattr(recovery_logic, 'get_pgbr_info', lambda: MOCK_INFO)
    monkeypatch.setattr(monitoring_logic, 'pgbackrest_binary_ok', lambda: True)
    monkeypatch.setattr(routes_api, 'pgbackrest_binary_ok', lambda: True)
    monkeypatch.setattr(routes_zabbix, 'pgbackrest_binary_ok', lambda: True)

    # Mock bežiacich procesov: prod-pg04 má bežiacu zálohu
    running_procs = [
        {
            'pid': 99991,
            'stanza': 'prod-pg04',
            'command': 'backup',
            'type': 'incr',
            'age_s': 120,
            'cmd': 'pgbackrest --stanza=prod-pg04 --type=incr backup',
        }
    ]
    monkeypatch.setattr(monitoring_logic, 'list_pgbackrest_processes', lambda with_age=True: running_procs)
    monkeypatch.setattr(routes_api, 'list_pgbackrest_processes', lambda with_age=True: running_procs)

    # Mock conf súboru so stanzami a IP
    conf_content = """[global]
repo1-cipher-pass=tajneheslo123
repo1-retention-full=2
repo1-retention-diff=7

[prod-pg01]
pg1-host=192.0.2.110

[test-pg01]
pg1-host=192.0.2.20

[prod-pg02]
pg1-host=192.0.2.111

[prod-pg03]
pg1-host=192.0.2.112

[prod-pg04]
pg1-host=192.0.2.113
"""
    (env / 'pgbackrest.conf').write_text(conf_content, encoding='utf-8')

    # Nastavíme reálne plány pre prod-pg01 a test-pg01 a prod-pg02
    schedules = [
        {'id': 'job1', 'stanza': 'prod-pg01', 'type': 'full', 'cron': '0 1 * * 0'},
        {'id': 'job2', 'stanza': 'prod-pg01', 'type': 'diff', 'cron': '0 2 * * 1-6'},
        {'id': 'job3', 'stanza': 'prod-pg01', 'type': 'incr', 'cron': '15 0-23/2 * * *'},
        {'id': 'job4', 'stanza': 'test-pg01', 'type': 'full', 'cron': '0 1 * * 1'},
        {'id': 'job5', 'stanza': 'test-pg01', 'type': 'diff', 'cron': '0 2 * * 0,2,3,4,5,6'},
        {'id': 'job6', 'stanza': 'prod-pg02', 'type': 'full', 'cron': '0 1 * * 0'},
        {'id': 'job7', 'stanza': 'prod-pg02', 'type': 'diff', 'cron': '0 2 * * 1-6'},
        {'id': 'job8', 'stanza': 'prod-pg02', 'type': 'incr', 'cron': '30 0-23/2 * * *'},
    ]
    (env / 'schedules.json').write_text(json.dumps(schedules), encoding='utf-8')

    # Mock log súborov pre bežiacu zálohu prod-pg04
    log_file = env / 'logs' / 'prod-pg04-backup.log'
    log_content = (
        f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - 120))}.000 P00   INFO: backup command begin 2.54: --stanza=prod-pg04\n"
        f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - 60))}.000 P00 DETAIL: backup file /pg/base/1 (500MB, 50.0%) checksum x\n"
    )
    log_file.write_text(log_content, encoding='utf-8')

    return env


# =========================================================================
# 1. KONTROLA VŠETKÝCH HTML STRÁNOK A JINJA2 / VUE VYKRESLENIA
# =========================================================================

HTML_ROUTES = [
    ('/', 200, 'Dashboard - pgBackRest'),
    ('/stanza/prod-pg01', 200, 'Dashboard - pgBackRest'),
    ('/stanza/test-pg01', 200, 'Dashboard - pgBackRest'),
    ('/stanza/prod-pg03', 200, 'Dashboard - pgBackRest'),
    ('/stanza/prod-pg04', 200, 'Dashboard - pgBackRest'),
    ('/scheduler', 200, 'Plánovač - pgBackRest'),
    ('/server', 200, 'Server Health - pgBackRest'),
    ('/report', 200, 'SLA report - pgBackRest'),
    ('/audit', 200, 'Audit log'),
    ('/healthz', 200, 'ok'),
]


@pytest.mark.parametrize(('url', 'expected_status', 'expected_snippet'), HTML_ROUTES)
def test_html_pages_render_without_errors(logged_in, mock_pbr_env, url, expected_status, expected_snippet):
    """Každá stránka sa musí bezchybne vyrenderovať (200 OK) a obsahovať očakávaný titulok/obsah."""
    resp = logged_in.get(url)
    assert resp.status_code == expected_status
    text = resp.get_data(as_text=True)

    if expected_snippet:
        assert expected_snippet in text

    # Zabezpečenie, že v HTML nezostali žiadne nepreložené Jinja2 bloky alebo chybové hlášky
    assert 'jinja2.exceptions' not in text
    assert 'Traceback (most recent call last)' not in text
    assert 'Internal Server Error' not in text

    # Kontrola správneho uzatvorenia základných HTML tagov (okrem /healthz ktorý vracia text/plain)
    if url != '/healthz':
        assert '<!DOCTYPE html>' in text or '<html' in text
        assert '</html>' in text
        assert '</body>' in text


def test_invalid_stanza_route_returns_404(logged_in, mock_pbr_env):
    """Neplatné meno stanzy musí vrátiť 404."""
    resp = logged_in.get('/stanza/../../etc/passwd')
    assert resp.status_code == 404
    resp2 = logged_in.get('/stanza/bad$name!')
    assert resp2.status_code == 404


# =========================================================================
# 2. DETEKCIA JINJA2 ŠABLÓNOVEJ INTEGRITY
# =========================================================================

def test_jinja_templates_syntax_compiles(app_module):
    """Všetky šablóny v templates/ sa musia úspešne skompilovať Jinja2 enginom."""
    jinja_env = app_module.app.jinja_env
    for template_name in jinja_env.list_templates():
        if template_name.endswith('.html'):
            tmpl = jinja_env.get_template(template_name)
            assert tmpl is not None


# =========================================================================
# 3. KONTROLA EXISTENCIE STATICKÝCH ASSETOV (CSS, JS)
# =========================================================================

def test_static_assets_exist_on_filesystem():
    """Všetky lokálne statické súbory referencované v šablónach musia reálne existovať na disku."""
    static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'app', 'static'))
    templates_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'app', 'templates'))

    referenced_files = set()
    for fname in os.listdir(templates_dir):
        if not fname.endswith('.html'):
            continue
        filepath = os.path.join(templates_dir, fname)
        with open(filepath, encoding='utf-8') as f:
            content = f.read()

        # Hľadáme url_for('static', filename='...')
        found = re.findall(r"url_for\('static',\s*filename=['\"]([^'\"]+)['\"]\)", content)
        referenced_files.update(found)

    assert len(referenced_files) > 0, "Nenašli sa žiadne statické súbory v šablónach"

    for rel_path in referenced_files:
        full_path = os.path.join(static_dir, rel_path.replace('/', os.sep))
        assert os.path.isfile(full_path), f"Statický súbor chýba na disku: {rel_path} ({full_path})"


# =========================================================================
# 4. KONTROLA SVG IKÔN V common.js (BADGE & FAVICON VALIDITA)
# =========================================================================

def test_common_js_favicon_svgs_are_valid_xml():
    """Overenie SVG data-URI reťazcov v common.js pre stavy ERROR, STALE, OK.
    SVG musí byť validné XML bez syntaktických chýb.
    """
    common_js_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'app', 'static', 'js', 'common.js'))
    with open(common_js_path, encoding='utf-8') as f:
        js = f.read()

    # Extrahuj všetky data:image/svg+xml,... (ukončené dvojitými úvodzovkami)
    svg_uris = re.findall(r'data:image/svg\+xml,([^"]+)', js)
    assert len(svg_uris) >= 3, "V common.js musia byť minimálne 3 SVG ikony (ERROR, STALE, OK)"

    for raw_uri in svg_uris:
        svg_xml = unquote(raw_uri)
        # XML parser musí prejsť bez výnimky
        try:
            root = ET.fromstring(svg_xml)  # noqa: S314
            assert root.tag.endswith('svg')
        except ET.ParseError as err:
            pytest.fail(f"Neplatné SVG XML v common.js: {err} | Obsah: {svg_xml}")


# =========================================================================
# 5. KONTROLA VŠETKÝCH API ENDPOINTOV S MOCKOVANÝMI DÁTAMI
# =========================================================================

def test_api_dashboard_payload_and_integrity(logged_in, mock_pbr_env):
    """GET /api/dashboard musí vrátiť kompletný JSON so správnymi stavmi stanz."""
    resp = logged_in.get('/api/dashboard')
    assert resp.status_code == 200
    data = resp.get_json()

    # Povinné sekcie v dashboard payload
    for section in ('info', 'metrics', 'storage', 'health', 'orphans', 'backup_status'):
        assert section in data, f"Chýba kľúč {section} v /api/dashboard"

    metrics = data['metrics']
    stanzas = metrics['stanzas']

    # Všetkých 5 stanz musí byť prítomných
    assert set(stanzas.keys()) == {'prod-pg01', 'test-pg01', 'prod-pg02', 'prod-pg03', 'prod-pg04'}

    # 1. prod-pg01 = OK, prod, má plány, nie je stale
    s1 = stanzas['prod-pg01']
    assert s1['status'] == 'OK'
    assert s1['has_schedule'] is True
    assert s1['stale'] is False
    assert metrics['stanza_envs']['prod-pg01'] == 'prod'

    # 2. test-pg01 = OK, test (nonprod)
    s2 = stanzas['test-pg01']
    assert s2['status'] == 'OK'
    assert metrics['stanza_envs']['test-pg01'] == 'test'

    # 3. prod-pg02 = STALE (posledná záloha je 3 dni stará, plán je každé 2 h)
    s3 = stanzas['prod-pg02']
    assert s3['status'] == 'OK'
    assert s3['stale'] is True, "prod-pg02 musí byť označená ako stale (zastaraná záloha)"

    # 4. prod-pg03 = ERROR (posledná záloha zlyhala + status code 1)
    s3_err = stanzas['prod-pg03']
    assert s3_err['status'] == 'ERROR'
    assert s3_err['last_backup_failed'] is True

    # 5. prod-pg04 = RUNNING
    s4_run = stanzas['prod-pg04']
    assert s4_run['backup_running'] is True
    b_stat = data['backup_status']['prod-pg04']
    assert b_stat['running'] is True
    assert b_stat['percent'] == pytest.approx(50.0)

    # Celkový status musí byť ERROR kvôli prod-pg03
    assert metrics['overall_status'] == 'ERROR'


def test_api_metrics_payload(logged_in, mock_pbr_env):
    """GET /api/metrics vracia JSON payload metrík pre Vue frontend."""
    resp = logged_in.get('/api/metrics')
    assert resp.status_code == 200
    data = resp.get_json()

    assert data['overall_status'] == 'ERROR'
    assert 'stanzas' in data
    assert 'scheduler' in data
    assert 'stanza_ips' in data
    assert 'stanza_envs' in data

    # Každá stanza musí mať metriku
    for name in ('prod-pg01', 'test-pg01', 'prod-pg02', 'prod-pg03', 'prod-pg04'):
        assert name in data['stanzas']


def test_api_zabbix_and_discovery_contract(client, monkeypatch, mock_pbr_env):
    """GET /api/zabbix a /api/zabbix/discovery musia spĺňať striktný Zabbix kontrakt s tokenom."""
    import auth
    import login_guard
    monkeypatch.setattr(auth, 'ZABBIX_API_TOKEN', 'tajny-zabbix-token')
    login_guard.reset()
    client.post('/login', data={'username': 'admin', 'password': 'zle'})

    # 1. Metriky s X-Auth-Token hlavičkou
    resp = client.get('/api/zabbix', headers={'X-Auth-Token': 'tajny-zabbix-token'})
    assert resp.status_code == 200
    zb = resp.get_json()
    # prihlásenia za 5 min — vždy celé čísla (0, keď nič)
    assert zb['login_failed_5m'] == 1 and zb['login_blocked_5m'] == 0
    assert type(zb['login_failed_5m']) is int and type(zb['login_blocked_5m']) is int

    assert zb['overall_status'] == 'ERROR'
    assert 'prod-pg01' in zb['stanzas']
    assert zb['stanzas']['prod-pg01']['env'] == 'prod'
    assert zb['stanzas']['test-pg01']['env'] == 'test'

    # 2. LLD Discovery s X-Auth-Token hlavičkou
    resp_disc = client.get('/api/zabbix/discovery', headers={'X-Auth-Token': 'tajny-zabbix-token'})
    assert resp_disc.status_code == 200
    disc = resp_disc.get_json()

    assert 'data' in disc
    items = disc['data']
    discovered_stanzas = {item['{#PBR_STANZA}'] for item in items}
    assert discovered_stanzas == {'prod-pg01', 'test-pg01', 'prod-pg02', 'prod-pg03', 'prod-pg04'}

    # Kontrola {#PBR_ENV} makra
    envs = {item['{#PBR_STANZA}']: item['{#PBR_ENV}'] for item in items}
    assert envs['prod-pg01'] == 'prod'
    assert envs['test-pg01'] == 'test'


def test_api_server_health_and_recovery(logged_in, mock_pbr_env):
    """Test /api/server/health, /api/recovery a /api/recovery/evaluate."""
    # Server health
    r_srv = logged_in.get('/api/server/health')
    assert r_srv.status_code == 200
    d_srv = r_srv.get_json()
    for key in ('timestamp', 'loadavg', 'memory', 'disk', 'wal_lag', 'processes', 'active_backups', 'spool', 'verify_jobs'):
        assert key in d_srv, f"Chýba kľúč {key} v odpovedi /api/server/health"

    # Recovery okno (PITR)
    r_rec_win = logged_in.get('/api/recovery?stanza=prod-pg01')
    assert r_rec_win.status_code == 200
    assert 'available' in r_rec_win.get_json()

    # Recovery evaluation pre konkrétny čas
    target_dt = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - 1500))
    r_rec = logged_in.get(f'/api/recovery/evaluate?stanza=prod-pg01&target={target_dt}')
    assert r_rec.status_code == 200
    d_rec = r_rec.get_json()
    assert 'valid' in d_rec
    assert d_rec.get('code') in ('UNAVAILABLE', 'VALID', 'READY')


# =========================================================================
# 6. OVERENIE ŠPECIFICKÝCH ZMIEN NA MOCK DÁTACH
# =========================================================================

def test_auto_reconcile_with_mock_stanzas(mock_pbr_env):
    """Overenie, že auto_reconcile_schedules pre naše mockované stanzy vygeneruje správne typy plánov."""
    import routes_schedules
    import scheduler_logic

    # Vyprázdnime existujúce plány a necháme auto-reconcile vytvoriť nové
    scheduler_logic.save_schedules([])
    routes_schedules.auto_reconcile_schedules()
    scheds = scheduler_logic.load_schedules()

    s1_types = {s['type'] for s in scheds if s['stanza'] == 'prod-pg01'}
    s2_types = {s['type'] for s in scheds if s['stanza'] == 'test-pg01'}

    # Prod stanza má plný trojuholník (full, diff, incr)
    assert s1_types == {'full', 'diff', 'incr'}

    # Nonprod stanza má len full a diff (nikdy nie incr)
    assert s2_types == {'full', 'diff'}
    assert 'incr' not in s2_types
