"""Demo with invented databases — no pgBackRest needed, nothing real is backed up.

    python tools/demo.py              # http://127.0.0.1:5055, already signed in
    PORT=5056 python tools/demo.py

Linux only; elsewhere use Docker (tools/demo.Dockerfile). There is no login, so it
listens on localhost unless HOST says otherwise. Everything lives in a temporary directory
and a stub `pgbackrest` answers from generated data. Used for the screenshots.
"""
import atexit
import json
import os
import random
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
D = tempfile.mkdtemp(prefix='pbrdemo-')
atexit.register(shutil.rmtree, D, ignore_errors=True)
R = random.Random(7)  # noqa: S311 — demo data, not cryptography
NOW = int(time.time())
GB = 1024**3
RUNNING = 'prod-orders'
#        name             address         GB   WAL segment every N s
DBS = [('prod-orders',    '192.0.2.11', 820, 900),
       ('prod-billing',   '192.0.2.12', 410, 1200),
       ('prod-customers', '192.0.2.13', 265, 1200),
       ('prod-warehouse', '192.0.2.14', 640, 900),
       ('test-orders',    '192.0.2.21', 95, 3600),
       ('dev-billing',    '192.0.2.22', 38, 3600)]
FAILED = ('prod-billing', 3)          # stanza, days ago
WAL_GAP = ('test-orders', 5, 3)       # stanza, days ago, missing segments


def path(*parts):
    p = os.path.join(D, *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def write(name, text):
    with open(path(name), 'w', encoding='utf-8') as f:
        f.write(text)


def seg_name(i):
    return f'00000001{i // 256:08X}{i % 256:08X}'


def stanza_info(name, size_gb, wal_every, full_dow):
    """One stanza of `pgbackrest info` for the last 15 days, with WAL files in the repository."""
    prod = name.startswith('prod')
    t0 = NOW - 15 * 86400
    base = R.randrange(4000, 90000)
    count = (NOW - 120 - t0) // wal_every
    arch = path('repo', 'archive', name, '17-1', 'x')
    gap = range(0)
    if name == WAL_GAP[0]:
        start = count - WAL_GAP[1] * 86400 // wal_every
        gap = range(start, start + WAL_GAP[2])
    for i in range(count + 1):
        if i in gap:
            continue
        seg = seg_name(base + i)
        f = os.path.join(os.path.dirname(arch), seg[:16], f'{seg}-{R.getrandbits(160):040x}.zst')
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, 'wb'):
            pass
        ts = NOW - 120 - (count - i) * wal_every
        os.utime(f, (ts, ts))

    def seg_at(ts):
        return seg_name(base + max(0, min(count, count - (NOW - 120 - ts) // wal_every)))

    backups, full, prior = [], None, None
    today = datetime.fromtimestamp(NOW).replace(hour=0, minute=0, second=0, microsecond=0)
    for day in range(14, -1, -1):
        d = today - timedelta(days=day)
        is_full = d.weekday() == full_dow or full is None
        plan = [(2 if is_full else 3, 15, 'full' if is_full else 'diff')]
        if prod:
            plan += [(h, 37, 'incr') for h in range(5, 24, 2)]
        for hour, minute, kind in plan:
            start = int((d + timedelta(hours=hour, minutes=minute)).timestamp())
            size = size_gb * GB * (1 - 0.002 * day)
            share = {'full': 1, 'diff': 0.035, 'incr': 0.006}[kind] * R.uniform(0.85, 1.15)
            delta = int(size * min(share, 1))
            stop = start + int(delta / (190 * 1024**2)) + R.randrange(15, 50)
            if stop > NOW - 60 or ((name, day) == FAILED and kind == 'diff'):
                continue
            stamp = datetime.fromtimestamp(start).strftime('%Y%m%d-%H%M%S')
            label = f'{stamp}F' if kind == 'full' else f'{full}_{stamp}{kind[0].upper()}'
            if kind == 'full':
                full = label
            backups.append({
                'label': label, 'type': kind, 'error': False, 'prior': None if kind == 'full' else prior,
                'reference': None, 'database': {'id': 1, 'repo-key': 1},
                'backrest': {'format': 5, 'version': '2.58.0'},
                'timestamp': {'start': start, 'stop': stop},
                'archive': {'start': seg_at(start), 'stop': seg_at(stop)},
                'lsn': {'start': '0/0', 'stop': '0/0'},
                'info': {'size': int(size), 'delta': delta,
                         'repository': {'size': int(size * 0.31), 'delta': int(delta * 0.31)}}})
            prior = label
    return {'name': name, 'cipher': 'aes-256-cbc', 'status': {'code': 0, 'message': 'ok'},
            'repo': [{'key': 1, 'cipher': 'aes-256-cbc', 'status': {'code': 0, 'message': 'ok'}}],
            'db': [{'id': 1, 'repo-key': 1, 'version': '17'}],
            'archive': [{'id': '17-1', 'min': seg_name(base), 'max': seg_name(base + count),
                         'database': {'id': 1, 'repo-key': 1}}],
            'backup': backups}


info = [stanza_info(n, gb, wal, i % 6) for i, (n, _ip, gb, wal) in enumerate(DBS)]
write('info.json', json.dumps(info))
write('pgbackrest.conf', f'[global]\nrepo1-path={D}/repo\nrepo1-retention-full=3\n\n'
      + ''.join(f'[{n}]\npg1-host={ip}\npg1-path=/var/lib/postgresql/17/main\n\n' for n, ip, _gb, _w in DBS))
write('data/schedules.json', '[]')
write('data/verify_history.json', json.dumps({
    n: {'timestamp': t, 'status': 'OK', 'returncode': 0, 'last_verify_ts': t, 'last_verify_rc': 0,
        'last_verify_ok': True} for i, (n, *_) in enumerate(DBS) for t in [NOW - 2 * 86400 - i * 2400]}))

# repository usage, one sample per hour for 60 days
TOTAL, USED = 8000 * GB, 4870 * GB
write('data/capacity.jsonl', ''.join(json.dumps({
    'ts': NOW - h * 3600, 'total': TOTAL, 'used': (u := int(USED - h * 0.9 * GB + R.uniform(-9, 9) * GB)),
    'free': TOTAL - u}) + '\n' for h in range(60 * 24, 0, -1)))

audit = []
for st in info:
    for b in st['backup']:
        t = b['timestamp']
        audit.append({'ts': t['stop'], 'action': 'backup.finished', 'result': 'ok', 'user': 'system', 'auth': 'system',
                      'stanza': st['name'], 'type': b['type'], 'trigger': 'plan', 'rc': 0, 'started': t['start'],
                      'duration_s': t['stop'] - t['start']})
failed_at = int((datetime.fromtimestamp(NOW).replace(hour=3, minute=15, second=0)
                 - timedelta(days=FAILED[1])).timestamp())
audit.append({'ts': failed_at + 64, 'action': 'backup.finished', 'result': 'error', 'user': 'system', 'auth': 'system',
              'stanza': FAILED[0], 'type': 'diff', 'trigger': 'plan', 'rc': 82, 'started': failed_at, 'duration_s': 64})
for ago, action, user, extra in [
        (90000, 'auth.login', 'anna.dba@example.com', {}),
        (88200, 'backup.start', 'anna.dba@example.com', {'stanza': 'prod-warehouse', 'type': 'diff'}),
        (3000, 'auth.login', 'admin', {})]:
    audit.append({'ts': NOW - ago, 'action': action, 'result': 'ok', 'user': user,
                  'auth': 'local' if user == 'admin' else 'ldap', 'ip': '198.51.100.20', **extra})
write('data/audit.jsonl', ''.join(json.dumps(a) + '\n' for a in sorted(audit, key=lambda a: a['ts'])))


def log_ts(ts):
    return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S') + '.000'


# backup in progress
run_start = NOW - 420
lines = [f'{log_ts(run_start)} P00   INFO: backup command begin 2.58.0: --stanza={RUNNING} --type=diff',
         f'{log_ts(run_start + 4)} P00   INFO: last backup label = {info[0]["backup"][-1]["label"]}, version = 2.58.0']
lines += [f'{log_ts(run_start + 5 + int(i * 6.6))} P0{1 + i % 4} DETAIL: backup file 192.0.2.11:'
          f'/var/lib/postgresql/17/main/base/16384/{24000 + i} (1GB, {i * 1.09:.2f}%) checksum {R.getrandbits(160):040x}'
          for i in range(1, 63)]
write(f'logs/{RUNNING}-backup.log', '\n'.join(lines) + '\n')

for st in info:
    if st['name'] != RUNNING:
        b = st['backup'][-1]
        write(f"logs/{st['name']}-backup.log",
              f"{log_ts(b['timestamp']['start'])} P00   INFO: backup command begin 2.58.0: --stanza={st['name']}\n"
              f"{log_ts(b['timestamp']['stop'])} P00   INFO: backup command end: completed successfully\n")

write('bin/pgbackrest', f'''#!{sys.executable}
import sys
if 'info' in sys.argv:
    print(open({path('info.json')!r}, encoding='utf-8').read())
elif 'version' in sys.argv:
    print('pgBackRest 2.58.0')
''')
os.chmod(path('bin/pgbackrest'), 0o700)
os.makedirs(path('verify', ''), exist_ok=True)

from werkzeug.security import generate_password_hash  # noqa: E402

os.environ.update({
    'PATH': os.path.join(D, 'bin') + os.pathsep + os.environ['PATH'],
    'SECRET_KEY': 'demo', 'DASHBOARD_PASSWORD_HASH': generate_password_hash('demo'),
    'SCHEDULE_FILE': path('data/schedules.json'), 'VERIFY_HISTORY_FILE': path('data/verify_history.json'),
    'PBR_LOG_PATH': path('logs', 'x')[:-2], 'PBR_VERIFY_DIR': path('verify', 'x')[:-2],
    'PBR_SERVICE_LOG_DIR': path('svc', 'x')[:-2], 'PBR_REPO_PATH': path('repo', 'x')[:-2],
    'PGBACKREST_CONF': path('pgbackrest.conf'), 'PBR_SPOOL_PATH': path('spool', 'x')[:-2],
    'SESSION_COOKIE_SECURE': '0', 'PBR_SCHEDULER': 'auto', 'AUTO_PLANS': os.environ.get('AUTO_PLANS', '1'),
})
sys.path.insert(0, os.path.join(HERE, '..', 'dashboard', 'app'))

# replaced before the other modules import them
import monitoring_logic  # noqa: E402
import storage_logic  # noqa: E402

monitoring_logic.list_pgbackrest_processes = lambda with_age=True: [
    {'pid': 21877, 'stanza': RUNNING, 'command': 'backup', 'type': 'diff', 'age_s': int(time.time()) - run_start,
     'cmd': f'pgbackrest --stanza={RUNNING} --type=diff backup'}]
storage_logic.shutil = SimpleNamespace(disk_usage=lambda _p: (TOTAL, USED, TOTAL - USED))

import app as appmod  # noqa: E402
import auth  # noqa: E402
import routes_server  # noqa: E402
import version_check  # noqa: E402
import whatsnew  # noqa: E402

routes_server._read_loadavg = lambda: {'1m': 2.1, '5m': 1.8, '15m': 1.4, 'cores': 8,
                                       'pct_1m': 26.2, 'pct_5m': 22.5, 'pct_15m': 17.5}
routes_server._read_meminfo = lambda: {'total_mb': 32096.0, 'available_mb': 24880.0, 'free_mb': 9120.0, 'used_pct': 22.5}
whatsnew.current = lambda: None
version_check.run_version_health_checks()


@appmod.app.before_request
def sign_in():
    """No login in the demo."""
    if not auth._session_valid():
        auth._start_session(auth='local', user='admin', name='admin', hash_mark=auth._local_hash_mark())


appmod.app.run(host=os.environ.get('HOST', '127.0.0.1'), port=int(os.environ.get('PORT', '5055')), debug=False)
