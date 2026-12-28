"""Generátor (python zabbix/gen_template.py) Zabbix 7.4 template pre pgBackRest Dashboard.

    python zabbix/gen_template.py --check   (CI: commitnutý YAML zodpovedá generátoru)

UUID existujúcich objektov (export zbx_export_.yaml) ostávajú — import ich
aktualizuje a zachová históriu. Nové objekty majú pevné, raz vygenerované UUID
(nie náhodné pri každom behu), aby opakovaný import neduplikoval.
"""
# ruff: noqa: C408 -- tabuľky itemov ako dict(key=...) sú čitateľnejšie než literály
import hashlib
import os
import sys

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pgbackrest_dashboard_template.yaml')
T = 'pgBackRest Dashboard'


def uid(name):
    """Deterministické UUIDv4 z mena objektu."""
    h = bytearray(hashlib.md5(f'pgbrdash:{name}'.encode(), usedforsecurity=False).digest())
    h[6] = (h[6] & 0x0F) | 0x40
    h[8] = (h[8] & 0x3F) | 0x80
    return h.hex()


def q(s):
    return "'" + s.replace("'", "''") + "'"


def block(text, indent):
    pad = ' ' * indent
    return '|\n' + '\n'.join(pad + ln if ln else '' for ln in text.strip('\n').split('\n'))


def null_discard(ind):
    """null z JSON (napr. ešte žiadna záloha) -> hodnotu zahodiť, nie 'unsupported'.

    Nie JAVASCRIPT: ten error_handler nepodporuje a Zabbix ho pri importe ticho zahodí."""
    i = ' ' * ind
    return (f"{i}- type: NOT_MATCHES_REGEX\n{i}  parameters:\n"
            f"{i}    - ^null$\n"
            f"{i}  error_handler: DISCARD_VALUE")


def null_empty(ind):
    """Preprocessing pre textové položky: JSON null -> prázdny reťazec (nie chyba)."""
    i = ' ' * ind
    return (f"{i}- type: JAVASCRIPT\n{i}  parameters:\n"
            f"{i}    - 'return value === \"null\" ? \"\" : value;'")

# ---------- globálne (dependent na raw JSON) ----------
GLOBAL_ITEMS = [
    # key, name, jsonpath, value_type, units, description, nullable, triggers[(uuid_name, expr, name, prio, desc)]  # noqa: ERA001
    ('pgbr.overall_status', 'Overall status', '$.overall_status', 'CHAR', '',
     'OK / ERROR — ERROR when at least one stanza has no successful backup or its last backup failed.', False, [
         ('trg overall', f'last(/{T}/pgbr.overall_status)<>"OK"',
          'pgBackRest: at least one stanza has an error', 'AVERAGE',
          'See the discovered items "status" and "last backup failed" of each stanza.')]),
    ('pgbr.app_version', 'Dashboard version', '$.app_version', 'CHAR', '',
     'Deployed version of pgBackRest Dashboard.', True, []),
    ('pgbr.pgbackrest_ok', 'pgbackrest binary OK', '$.pgbackrest_ok', 'UNSIGNED', '',
     '1 = `pgbackrest version` succeeded on the backup server.', False, [
         ('trg binary', f'last(/{T}/pgbr.pgbackrest_ok)=0',
          'pgBackRest: binary on the backup server does not work', 'HIGH',
          'pgbackrest version failed — the package is missing or damaged. No backup will run.')]),
    ('pgbr.repo_mount_ok', 'Repository mounted', '$.repo_mount_ok', 'UNSIGNED', '',
     '1 = the repository directory (/var/lib/pgbackrest) exists.', False, [
         ('trg mount', f'last(/{T}/pgbr.repo_mount_ok)=0',
          'pgBackRest: repository is not mounted', 'DISASTER',
          'The repository directory is missing — the disk or NFS is not mounted. Backups and WAL archiving are failing.')]),
    ('pgbr.repo_disk_percent', 'Repository — disk usage', '$.repo_disk_percent', 'FLOAT', '%',
     'Disk usage of the repository.', True, [
         ('trg disk warn', f'last(/{T}/pgbr.repo_disk_percent)>{{$PBR_DISK_PCT_WARN}}',
          'pgBackRest: repository is over {$PBR_DISK_PCT_WARN}% full', 'WARNING',
          'Check retention (repo1-retention-full) and backup growth.'),
         ('trg disk high', f'last(/{T}/pgbr.repo_disk_percent)>{{$PBR_DISK_PCT_HIGH}}',
          'pgBackRest: repository is over {$PBR_DISK_PCT_HIGH}% full', 'HIGH',
          'Backups and WAL archiving may start failing (WAL would pile up on the DB servers).')]),
    ('pgbr.repo_disk_free_gb', 'Repository — free space', '$.repo_disk_free_gb', 'FLOAT', 'GB',
     'Free space on the repository disk.', True, []),
    # --- kapacita v čase ---
    ('pgbr.repo_disk_days_left', 'Repository — days until full (estimate)', '$.repo_disk_days_left', 'FLOAT', 'd',
     'Estimated from the 14-day trend of used space (hourly samples in data/capacity.jsonl). '
     'No value = free space is not shrinking or there is less than a day of history.', True, [
         ('trg disk days warn', f'last(/{T}/pgbr.repo_disk_days_left)<{{$PBR_DISK_DAYS_WARN}}',
          'pgBackRest: repository will be full in less than {$PBR_DISK_DAYS_WARN} days', 'WARNING',
          'Space will run out according to the 14-day trend. Dashboard -> Overview -> Repository capacity shows which stanza is growing; '
          'check retention or enlarge the disk.'),
         ('trg disk days high', f'last(/{T}/pgbr.repo_disk_days_left)<{{$PBR_DISK_DAYS_HIGH}}',
          'pgBackRest: repository will be full in less than {$PBR_DISK_DAYS_HIGH} days', 'HIGH',
          'Once it is full, backups and WAL archiving will fail (WAL will pile up on the DB servers).')]),
    # --- plánovač (samostatná služba pgbrdashboard-scheduler) ---
    ('pgbr.scheduler_ok', 'Backup scheduler running', '$.scheduler_ok', 'UNSIGNED', '',
     '1 = the scheduler sends a heartbeat (at most 2 min old).', False, [
         ('trg scheduler', f'last(/{T}/pgbr.scheduler_ok)=0',
          'pgBackRest: backup scheduler is not running', 'HIGH',
          'No scheduled backups, verify or version checks. On the server: systemctl status pgbrdashboard-scheduler; '
          'journalctl -u pgbrdashboard-scheduler -n 50')]),
    ('pgbr.scheduler_heartbeat_age_s', 'Scheduler — heartbeat age', '$.scheduler_heartbeat_age_s', 'UNSIGNED', 's',
     'Seconds since the last scheduler heartbeat (sent every 15 s).', True, []),
    ('pgbr.scheduler_mode', 'Scheduler — mode', '$.scheduler_mode', 'CHAR', '',
     'service = separate pgbrdashboard-scheduler service, embedded = inside the web process.', True, []),
    ('pgbr.scheduler_pending_restart', 'Scheduler waiting to restart with a new version', '$.scheduler_pending_restart',
     'UNSIGNED', '', '1 = a new version is deployed; the scheduler restarts once no backup or verify is running.', False, [
         ('trg scheduler restart', f'min(/{T}/pgbr.scheduler_pending_restart,6h)=1',
          'pgBackRest: scheduler has been waiting 6 h to restart with a new version', 'WARNING',
          'One of its pgbackrest jobs is still running (long full or verify?). The old scheduler version is active. '
          'By hand: systemctl restart pgbrdashboard-scheduler (interrupts running backups).')]),
    ('pgbr.data_backup_age_h', 'data/ backup — age', '$.data_backup_age_h', 'FLOAT', 'h',
     'Hours since the last backup of /opt/pgbrdashboard/data (schedules, verify history, audit) — daily at 00:45.', True, [
         ('trg data backup', f'last(/{T}/pgbr.data_backup_age_h)>{{$PBR_DATA_BACKUP_MAX_AGE_H}}',
          'pgBackRest: backup of the dashboard data/ is older than {$PBR_DATA_BACKUP_MAX_AGE_H} h', 'WARNING',
          'The daily backup of schedules, verify history and audit is not running or fails (DATA_BACKUP_DIR). '
          'journalctl -u pgbrdashboard-scheduler | grep DATA-BACKUP')]),
    ('pgbr.data_backup_ok', 'data/ backup — last one OK', '$.data_backup_ok', 'UNSIGNED', '',
     '0 = the last attempt to back up data/ failed.', False, [
         ('trg data backup failed', f'last(/{T}/pgbr.data_backup_ok)=0',
          'pgBackRest: backup of the dashboard data/ failed', 'WARNING',
          'Full disk or missing permissions on DATA_BACKUP_DIR. journalctl -u pgbrdashboard-scheduler | grep DATA-BACKUP')]),
    # --- AD prihlásenie ---
    ('pgbr.ldap_ok', 'AD sign-in works', '$.ldap_ok', 'UNSIGNED', '',
     '1 = the DC certificate is valid and the service account can sign in (checked every 10 min). No data without LDAP.', True, [
         ('trg ldap', f'last(/{T}/pgbr.ldap_ok)=0',
          'pgBackRest: AD sign-in does not work', 'HIGH',
          'See the item "AD — error". Common causes: expired or untrusted DC certificate, '
          'locked or disabled service account, expired service account password. The local emergency account still works.')]),
    ('pgbr.ldap_error', 'AD — error', '$.ldap_error', 'CHAR', '',
     'Error from the last AD check (empty = OK).', True, []),
    ('pgbr.ldap_cert_days_left', 'AD — days until the DC certificate expires', '$.ldap_cert_days_left', 'UNSIGNED', 'd',
     'Lowest number of days of certificate validity among the DCs in LDAP_URL.', True, [
         ('trg ldap cert warn', f'last(/{T}/pgbr.ldap_cert_days_left)<{{$PBR_LDAP_CERT_DAYS_WARN}}',
          'pgBackRest: DC certificate expires in less than {$PBR_LDAP_CERT_DAYS_WARN} days', 'WARNING',
          'Renew the DC certificate (auto-enrollment / internal CA), otherwise LDAPS will stop working.'),
         ('trg ldap cert high', f'last(/{T}/pgbr.ldap_cert_days_left)<{{$PBR_LDAP_CERT_DAYS_HIGH}}',
          'pgBackRest: DC certificate expires in less than {$PBR_LDAP_CERT_DAYS_HIGH} days', 'HIGH',
          'After it expires nobody can sign in with AD (only the local emergency account).')]),
    # --- prihlásenia ---
    ('pgbr.login_failed_5m', 'Failed sign-ins in 5 min', '$.login_failed_5m', 'UNSIGNED', '',
     'Wrong usernames or passwords on /login in the last 5 min (counter in web process memory, reset by a restart).',
     False, [
         ('trg login failed', f'last(/{T}/pgbr.login_failed_5m)>={{$PBR_LOGIN_FAILED_WARN}}',
          'pgBackRest: at least {$PBR_LOGIN_FAILED_WARN} failed sign-ins in 5 min', 'WARNING',
          'Possible password guessing. Dashboard -> Audit, filter sign-ins / result denied: '
          'which account and which client IP; journalctl -u pgbrdashboard | grep auth.login | grep denied')]),
    ('pgbr.login_blocked_5m', 'Blocked sign-ins (429) in 5 min', '$.login_blocked_5m', 'UNSIGNED', '',
     'Sign-in attempts rejected by the rate limit (HTTP 429) in the last 5 min '
     '(counter in web process memory, reset by a restart).', False, [
         ('trg login blocked', f'last(/{T}/pgbr.login_blocked_5m)>={{$PBR_LOGIN_BLOCKED_WARN}}',
          'pgBackRest: someone hit the sign-in limit', 'WARNING',
          'Limit: 10 failed attempts/min per username and IP, or 30/min per IP. Dashboard -> Audit, result rate limit '
          '(at most 1 record per client in 10 min); a sample is in the journal (at most 1 line/s, '
          'skipped ones in journal_suppressed, the total is this item): '
          'journalctl -u pgbrdashboard | grep auth.login | grep rate_limited')]),
]

# ---------- per stanza (LLD prototypy) ----------
S = "$.stanzas['{#PBR_STANZA}']"
PROTOS = [
    # zachované z pôvodného template
    dict(uuid='3ac9770e12134cefab1e8733cfb8a56c', key='pgbr.stanza.version.checked.age', vt='FLOAT', units='s',
         name='age of the last version check (s)', path='version_checked_age_s', nullable=True,
         desc='Seconds since the last pgbackrest check run.\nIt runs every 5 min, so the value should be < 360s.\nAbove 1h the scheduler is not working.',
         triggers=[dict(uuid='767714c7ade54b22a439f69132049a6f',
                        expr='last(/{T}/pgbr.stanza.version.checked.age[{#PBR_STANZA}])>3600',
                        name='pgBackRest [{#PBR_STANZA}]: version check has not run for more than 1h', prio='WARNING',
                        desc='The version check should run every 5 min. If none was recorded for over 60 min,\nthe dashboard scheduler has stopped or run_version_health_checks() raises an exception.\nCheck: journalctl -u pgbrdashboard -u pgbrdashboard-scheduler | grep VERSION-CHECK')]),
    dict(uuid='e069438590484dc0b968cc475ee2cd41', key='pgbr.stanza.version.error_kind', vt='TEXT',
         name='version error kind', path='version_error_kind', nullable='empty',
         desc='Failure category of pgbackrest check:\n  version_mismatch - different pgbackrest versions on the backup and DB server\n  connection - cannot connect to the DB server (SSH, network, host key)\n  timeout - the check took more than 30s\n  other - other error (see version.error_msg)\n  empty = OK'),
    dict(uuid='c33dbbc603a247eb9619dc378634d427', key='pgbr.stanza.version.error_msg', vt='TEXT',
         name='version error msg', path='version_error', nullable='empty',
         desc='Failure message from pgbackrest check (for debugging).'),
    dict(uuid='0dcb22d9659a47758606773f26479209', key='pgbr.stanza.version.ok', vt='UNSIGNED',
         name='version check OK', path='version_ok', nullable=True,
         desc='Result of the periodic `pgbackrest check --stanza=X` (every 5 min).\n1 = OK (versions on the backup and DB server match, the connection works)\n0 = FAIL (version mismatch, connection error or timeout)',
         triggers=[dict(uuid='0796880d93b34a81855e7904f01fce72',
                        expr='last(/{T}/pgbr.stanza.version.ok[{#PBR_STANZA}])=0',
                        name='pgBackRest [{#PBR_STANZA}]: pgbackrest check failed ({ITEM.LASTVALUE2})', prio='HIGH',
                        expr_extra='and last(/{T}/pgbr.stanza.version.error_kind[{#PBR_STANZA}])<>""',
                        desc='Every 5 min the dashboard runs `pgbackrest check --stanza=X`, which tests the connection\nbackup <-> DB. If it fails, backups of this stanza will not run. Most common cause:\ndifferent pgbackrest versions on the backup and DB server (after apt upgrade on one side).\n\nFix: install the same version on both servers, e.g.\nsudo apt update && sudo apt install --only-upgrade pgbackrest\n\nError details: item version.error_msg')]),
    # nové
    dict(key='pgbr.stanza.status', vt='CHAR', name='status', path='status',
         desc='OK / ERROR / NO_BACKUPS — stanza status from pgbackrest info.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.status[{#PBR_STANZA}])<>"OK"',
                        name='pgBackRest [{#PBR_STANZA}]: stanza status is {ITEM.LASTVALUE1}', prio='HIGH',
                        desc='pgbackrest info reports a problem with the stanza (no successful backup, repository error).')]),
    dict(key='pgbr.stanza.backup.age', vt='FLOAT', units='h', name='age of the last successful backup', path='last_backup_age_h',
         nullable=True, desc='Hours since the end of the last successful backup (any type).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.backup.age[{#PBR_STANZA}])>{$PBR_BACKUP_MAX_AGE_H:"{#PBR_ENV}"}',
                        name='pgBackRest [{#PBR_STANZA}]: last backup is older than {$PBR_BACKUP_MAX_AGE_H:"{#PBR_ENV}"} h', prio='HIGH',
                        desc='The limit depends on the environment: macro {$PBR_BACKUP_MAX_AGE_H:"prod"} etc.\nSee the stanza log and the Scheduler page in the dashboard.')]),
    dict(key='pgbr.stanza.full.age', vt='FLOAT', units='h', name='age of the last FULL backup', path='last_full_age_h',
         nullable=True, desc='Hours since the last successful full backup.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.full.age[{#PBR_STANZA}])>{$PBR_FULL_MAX_AGE_H:"{#PBR_ENV}"}',
                        name='pgBackRest [{#PBR_STANZA}]: FULL backup is older than {$PBR_FULL_MAX_AGE_H:"{#PBR_ENV}"} h', prio='AVERAGE',
                        desc='Without a recent full backup the diff/incr chain keeps growing, which slows down a restore and raises the risk of losing recovery points.')]),
    dict(key='pgbr.stanza.backup.failed', vt='UNSIGNED', name='last backup failed', path='last_backup_failed',
         desc='1 = the last backup attempt ended with an error (an older successful backup may exist).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.backup.failed[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: last backup failed', prio='AVERAGE',
                        desc='See the stanza log in the dashboard (Latest stanza logs).')]),
    dict(key='pgbr.stanza.backup.anomaly', vt='UNSIGNED', name='unusual last backup', path='backup_anomaly',
         desc='1 = the latest successful backup is much larger or longer (or a full much smaller) than the median\n'
              'of the last 10 backups of the same type. The reason is in the item "unusual backup — reason".',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.backup.anomaly[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: unusual backup (size or duration)', prio='WARNING',
                        desc='The backup succeeded, but its size or duration differs a lot from the usual values:\n'
                             'large import, table growth, slow disk or network, or a suspiciously small full.\n'
                             'Stanza details -> Backup history (highlighted row).')]),
    dict(key='pgbr.stanza.backup.anomaly.text', vt='CHAR', name='unusual backup — reason', path='backup_anomaly_text',
         nullable='empty', desc='Why the latest backup is unusual (empty = nothing unusual).'),
    dict(key='pgbr.stanza.stale', vt='UNSIGNED', name='backup stale according to the schedule', path='stale',
         desc='1 = status is OK, but more than 2× the longest expected gap between backups (all schedules\nof the stanza together) + 30 min has passed since the last successful backup.\nNot reported while a backup is running or the stanza is in maintenance, nor without a schedule.\nComputed by the dashboard, independent of the macros.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.stale[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: backups are not running on schedule', prio='WARNING',
                        desc='The last successful backup is older than the schedule expects. Check the Scheduler page and the log.')]),
    dict(key='pgbr.stanza.maintenance', vt='UNSIGNED', name='in maintenance', path='maintenance',
         desc='1 = the stanza is in maintenance in the dashboard (migration, DB downtime): scheduled backups\n'
              'and verify do not start and other triggers of the stanza stay silent. Maintenance always ends (30 days at most).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.maintenance[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: stanza is in maintenance', prio='INFO',
                        in_maintenance_too=True,
                        desc='Started in the dashboard (stanza details -> Maintenance). Who and why: Audit, action maintenance.\n'
                             'Until it ends, the other triggers of this stanza are suppressed.')]),
    dict(key='pgbr.stanza.backup.running', vt='UNSIGNED', name='backup running', path='backup_running',
         desc='1 = pgbackrest backup is running for the stanza.'),
    dict(key='pgbr.stanza.backup.count', vt='UNSIGNED', name='number of backups in the repository', path='count_total',
         desc='Total number of backups kept by retention (full + diff + incr).'),
    dict(key='pgbr.stanza.backup.size', vt='UNSIGNED', units='B', name='size of the last backup', path='last_backup_size_b',
         desc='Size of the last successful backup (delta — what the backup actually copied).'),
    dict(key='pgbr.stanza.wal.age', vt='FLOAT', units='s', name='age of the last archived WAL', path='wal_last_archive_age_s',
         nullable=True, desc='Seconds since the last WAL segment in the repository (file mtime).\nAn idle non-production DB generates no WAL, so the limit depends on the environment.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.wal.age[{#PBR_STANZA}])>{$PBR_WAL_MAX_AGE_S:"{#PBR_ENV}"}',
                        name='pgBackRest [{#PBR_STANZA}]: no new WAL for more than {$PBR_WAL_MAX_AGE_S:"{#PBR_ENV}"} s', prio='HIGH',
                        desc='archive-push on the DB server is lagging or failing — the recovery point (PITR) falls behind.\nOn the DB server: pgbackrest --stanza=X check, the archive-push log, archive_command in PostgreSQL.')]),
    dict(key='pgbr.stanza.verify.status', vt='CHAR', name='verify status', path='verify_status',
         desc='OK / ERROR / NEVER — result of the last pgbackrest verify.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.verify.status[{#PBR_STANZA}])="ERROR"',
                        name='pgBackRest [{#PBR_STANZA}]: verify found an error in the backups', prio='HIGH',
                        desc='pgbackrest verify found damaged files in the repository. Log: Dashboard -> stanza -> Latest stanza logs -> Verify.')]),
    dict(key='pgbr.stanza.verify.age', vt='FLOAT', units='h', name='age of the last verify', path='verify_age_h',
         nullable=True, desc='Hours since the last verify (runs every Sunday with AUTO_PLANS=1).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.verify.age[{#PBR_STANZA}])>{$PBR_VERIFY_MAX_AGE_H}',
                        name='pgBackRest [{#PBR_STANZA}]: verify has not run for more than {$PBR_VERIFY_MAX_AGE_H} h', prio='WARNING',
                        desc='The weekly verify did not start (dashboard was down, stanza was busy the whole time). '
                             'With AUTO_PLANS=0 it has to be started by hand.')]),
]

MACROS = [
    ('{$PBR_BACKUP_MAX_AGE_H}', '48', 'Max. age of the last successful backup (h) — default for non-production environments.'),
    ('{$PBR_BACKUP_MAX_AGE_H:"prod"}', '26', 'Max. age of the last successful backup (h) for prod.'),
    ('{$PBR_FULL_MAX_AGE_H}', '200', 'Max. age of a FULL backup (h) — weekly full + margin.'),
    ('{$PBR_WAL_MAX_AGE_S}', '86400', 'Max. age of the last WAL (s) — non-production DBs may be idle.'),
    ('{$PBR_WAL_MAX_AGE_S:"prod"}', '10800', 'Max. age of the last WAL (s) for prod — INCR every 2 h + 1 h margin '
     '(an idle DB generates no WAL, but every backup does). The 5-min check also reports a failing archive-push.'),
    ('{$PBR_VERIFY_MAX_AGE_H}', '192', 'Max. age of the last verify (h) — weekly + 1 day.'),
    ('{$PBR_DISK_PCT_WARN}', '80', 'Repository usage — warning (%).'),
    ('{$PBR_DISK_PCT_HIGH}', '90', 'Repository usage — high (%).'),
    ('{$PBR_DISK_DAYS_WARN}', '30', 'Repository full estimate — warning (days).'),
    ('{$PBR_DISK_DAYS_HIGH}', '14', 'Repository full estimate — high (days).'),
    ('{$PBR_DATA_BACKUP_MAX_AGE_H}', '48', 'Max. age of the dashboard data/ backup (h) — daily + margin.'),
    ('{$PBR_LDAP_CERT_DAYS_WARN}', '30', 'DC certificate — warning (days until expiry).'),
    ('{$PBR_LDAP_CERT_DAYS_HIGH}', '7', 'DC certificate — high (days until expiry).'),
    ('{$PBR_LOGIN_FAILED_WARN}', '20', 'Failed sign-ins in 5 min — warning.'),
    ('{$PBR_LOGIN_BLOCKED_WARN}', '1', 'Sign-ins rejected by the limit (429) in 5 min — warning.'),
]

HEADERS = """          headers:
            - name: X-Auth-Token
              value: '{$PBR_TOKEN}'"""

out = []
w = out.append
w("zabbix_export:")
w("  version: '7.4'")
w("  template_groups:")
w("    - uuid: d9698975134b40278fb8e5ef4ffaf215")
w("      name: pgBackRest")
w("  templates:")
w("    - uuid: c65886d491bb4ca7968b1fd9ad59e2e8")
w(f"      template: {q(T)}")
w(f"      name: {q(T)}")
w("      description: " + block("""
Monitors pgBackRest through the pgBackRest Dashboard endpoint /api/zabbix.
Stanzas are discovered automatically; limits per environment use macro context {#PBR_ENV} (prod/test/devl/qa/ta).
The token is sent in the X-Auth-Token header (not in the URL, which ends up in access logs).
On the host set {$PBR_URL} (e.g. https://pgbackrest.example.com) and {$PBR_TOKEN} (Secret text).
Source: https://github.com/lollko/pgbackrest-gui
""", 8))
w("      groups:")
w("        - name: pgBackRest")
w("      items:")
w("        - uuid: 40438f8dd0f142a29c11d22fe51637a1")
w("          name: 'pgBackRest RAW JSON'")
w("          type: HTTP_AGENT")
w("          key: pgbr.raw.json")
w("          delay: 5m")
w("          history: 1d")
w("          value_type: TEXT")
w("          trends: '0'")
w("          timeout: 30s")
w("          url: '{$PBR_URL}/api/zabbix'")
w(HEADERS)
w("          tags:")
w("            - tag: component")
w("              value: raw")
w("          triggers:")
w(f"            - uuid: {uid('trg nodata')}")
w(f"              expression: 'nodata(/{T}/pgbr.raw.json,20m)=1'")
w("              name: 'pgBackRest: dashboard has not responded for 20 min'")
w("              priority: HIGH")
w("              description: " + block("""
/api/zabbix returned no data for 20 min — the pgbrdashboard service is down, proxy or network problem, or a wrong token (401).
On the server: systemctl status pgbrdashboard; curl -s http://127.0.0.1:8080/healthz
""", 16))
for key, name, path, vt, units, desc, nullable, trigs in GLOBAL_ITEMS:
    w(f"        - uuid: {uid('item ' + key)}")
    w(f"          name: {q('pgBackRest: ' + name)}")
    w("          type: DEPENDENT")
    w(f"          key: {key}")
    w("          delay: '0'")
    if vt != 'UNSIGNED':
        w(f"          value_type: {vt}")
    if vt in ('CHAR', 'TEXT'):
        w("          trends: '0'")
    if units:
        w(f"          units: {q(units)}")
    w("          description: " + block(desc, 12))
    w("          preprocessing:")
    w("            - type: JSONPATH")
    w("              parameters:")
    w(f"                - {q(path)}")
    if nullable:
        # text: null -> "" (prázdne = OK, napr. AD bez chyby); pri zahodení by
        # položka nikdy nedostala hodnotu a Zabbix pri nej ukazoval chybu
        w(null_empty(12) if vt in ('CHAR', 'TEXT') else null_discard(12))
    w("          master_item:")
    w("            key: pgbr.raw.json")
    w("          tags:")
    w("            - tag: component")
    w("              value: repository")
    if trigs:
        w("          triggers:")
        for tname, expr, trname, prio, tdesc in trigs:
            w(f"            - uuid: {uid(tname)}")
            w(f"              expression: {q(expr)}")
            w(f"              name: {q(trname)}")
            w(f"              priority: {prio}")
            w("              description: " + block(tdesc, 16))
w("      discovery_rules:")
w("        - uuid: 00855793594940318d0e0d13d51cb2d1")
w("          name: 'pgBackRest stanza discovery'")
w("          type: HTTP_AGENT")
w("          key: pgbr.stanza.discovery")
w("          delay: 5m")
w("          lifetime: 7d")
w("          timeout: 30s")
w("          url: '{$PBR_URL}/api/zabbix/discovery'")
w(HEADERS)
w("          item_prototypes:")
for p in PROTOS:
    key = p['key']
    w(f"            - uuid: {p.get('uuid') or uid('proto ' + key)}")
    w(f"              name: {q('Stanza {#PBR_STANZA} [{#PBR_ENV}]: ' + p['name'])}")
    w("              type: DEPENDENT")
    w(f"              key: '{key}[{{#PBR_STANZA}}]'")
    w("              delay: '0'")
    if p['vt'] != 'UNSIGNED':
        w(f"              value_type: {p['vt']}")
    if p['vt'] in ('CHAR', 'TEXT'):
        w("              trends: '0'")
    if p.get('units'):
        w(f"              units: {q(p['units'])}")
    w("              description: " + block(p['desc'], 16))
    w("              preprocessing:")
    w("                - type: JSONPATH")
    w("                  parameters:")
    w(f"                    - {q(S + '.' + p['path'])}")
    if p.get('nullable') == 'empty':
        w(null_empty(16))
    elif p.get('nullable'):
        w(null_discard(16))
    w("              master_item:")
    w("                key: pgbr.raw.json")
    w("              tags:")
    w("                - tag: stanza")
    w("                  value: '{#PBR_STANZA}'")
    w("                - tag: env")
    w("                  value: '{#PBR_ENV}'")
    if p.get('triggers'):
        w("              trigger_prototypes:")
        for t in p['triggers']:
            expr = t['expr'].replace('{T}', T)
            if t.get('expr_extra'):
                expr += ' ' + t['expr_extra'].replace('{T}', T)
            if not t.get('in_maintenance_too'):
                # stanza v režime údržby (dashboard) -> trigger mlčí
                expr += f' and last(/{T}/pgbr.stanza.maintenance[{{#PBR_STANZA}}])<>1'
            w(f"                - uuid: {t.get('uuid') or uid('tproto ' + key)}")
            w(f"                  expression: {q(expr)}")
            w(f"                  name: {q(t['name'])}")
            w(f"                  priority: {t['prio']}")
            w("                  description: " + block(t['desc'], 20))
            w("                  tags:")
            w("                    - tag: stanza")
            w("                      value: '{#PBR_STANZA}'")
w("      macros:")
for m, v, d in MACROS:
    w(f"        - macro: {q(m)}")
    w(f"          value: {q(v)}")
    w(f"          description: {q(d)}")

text = '\n'.join(out) + '\n'
if '--check' in sys.argv:
    with open(OUT, encoding='utf-8', newline='') as f:
        if f.read() != text:
            sys.exit(f'{OUT} nezodpovedá generátoru — spusti python zabbix/gen_template.py a commitni výsledok')
    print('ok', len(out), 'lines (aktuálne)')
    sys.exit(0)
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
    f.write(text)
print('ok', len(out), 'lines')
