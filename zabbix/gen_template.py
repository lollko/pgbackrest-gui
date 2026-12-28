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
    """null z JSON (napr. ešte žiadna záloha) -> hodnotu zahodiť, nie 'unsupported'."""
    i = ' ' * ind
    return (f"{i}- type: JAVASCRIPT\n{i}  parameters:\n"
            f"{i}    - 'if (value === \"null\") {{ throw \"null\"; }} return value;'\n"
            f"{i}  error_handler: DISCARD_VALUE")


def null_empty(ind):
    """Preprocessing pre textové položky: JSON null -> prázdny reťazec (nie chyba)."""
    i = ' ' * ind
    return (f"{i}- type: JAVASCRIPT\n{i}  parameters:\n"
            f"{i}    - 'return value === \"null\" ? \"\" : value;'")

# ---------- globálne (dependent na raw JSON) ----------
GLOBAL_ITEMS = [
    # key, name, jsonpath, value_type, units, description, nullable, triggers[(uuid_name, expr, name, prio, desc)]  # noqa: ERA001
    ('pgbr.overall_status', 'Celkový stav', '$.overall_status', 'CHAR', '',
     'OK / ERROR — ERROR ak aspoň jedna stanza nemá úspešnú zálohu alebo zlyhala posledná.', False, [
         ('trg overall', f'last(/{T}/pgbr.overall_status)<>"OK"',
          'pgBackRest: aspoň jedna stanza je v chybe', 'AVERAGE',
          'Detail per stanza v LLD položkách „status“ a „posledná záloha zlyhala“.')]),
    ('pgbr.app_version', 'Verzia dashboardu', '$.app_version', 'CHAR', '',
     'Nasadená verzia pgBackRest Dashboardu (deploy/VERSION).', True, []),
    ('pgbr.pgbackrest_ok', 'pgbackrest binárka OK', '$.pgbackrest_ok', 'UNSIGNED', '',
     '1 = `pgbackrest version` na backup serveri prešiel.', False, [
         ('trg binary', f'last(/{T}/pgbr.pgbackrest_ok)=0',
          'pgBackRest: binárka na backup serveri nefunguje', 'HIGH',
          'pgbackrest version zlyhal — chýba balík alebo je poškodený. Žiadna záloha nepobeží.')]),
    ('pgbr.repo_mount_ok', 'Repozitár pripojený', '$.repo_mount_ok', 'UNSIGNED', '',
     '1 = adresár repozitára (/var/lib/pgbackrest) existuje.', False, [
         ('trg mount', f'last(/{T}/pgbr.repo_mount_ok)=0',
          'pgBackRest: repozitár nie je pripojený', 'DISASTER',
          'Adresár repozitára chýba — disk/NFS nie je pripojený. Zálohy aj archivácia WAL zlyhávajú.')]),
    ('pgbr.repo_disk_percent', 'Repozitár — obsadenosť disku', '$.repo_disk_percent', 'FLOAT', '%',
     'Využitie disku repozitára.', True, [
         ('trg disk warn', f'last(/{T}/pgbr.repo_disk_percent)>{{$PBR_DISK_PCT_WARN}}',
          'pgBackRest: repozitár zaplnený nad {$PBR_DISK_PCT_WARN}%', 'WARNING',
          'Skontroluj retenciu (repo1-retention-full) a rast záloh.'),
         ('trg disk high', f'last(/{T}/pgbr.repo_disk_percent)>{{$PBR_DISK_PCT_HIGH}}',
          'pgBackRest: repozitár zaplnený nad {$PBR_DISK_PCT_HIGH}%', 'HIGH',
          'Hrozí zlyhanie záloh aj archivácie WAL (archive-push na DB serveroch sa začne hromadiť).')]),
    ('pgbr.repo_disk_free_gb', 'Repozitár — voľné miesto', '$.repo_disk_free_gb', 'FLOAT', 'GB',
     'Voľné miesto na disku repozitára.', True, []),
    # --- kapacita v čase ---
    ('pgbr.repo_disk_days_left', 'Repozitár — dni do zaplnenia (odhad)', '$.repo_disk_days_left', 'FLOAT', 'd',
     'Odhad z trendu obsadeného miesta za 14 dní (hodinové vzorky data/capacity.jsonl). '
     'Bez hodnoty = miesto neubúda alebo je história kratšia ako deň.', True, [
         ('trg disk days warn', f'last(/{T}/pgbr.repo_disk_days_left)<{{$PBR_DISK_DAYS_WARN}}',
          'pgBackRest: repozitár sa zaplní o menej ako {$PBR_DISK_DAYS_WARN} dní', 'WARNING',
          'Podľa trendu za 14 dní dôjde miesto. Dashboard -> Prehľad -> Kapacita: ktorá stanza rastie; '
          'skontroluj retenciu alebo zväčši disk.'),
         ('trg disk days high', f'last(/{T}/pgbr.repo_disk_days_left)<{{$PBR_DISK_DAYS_HIGH}}',
          'pgBackRest: repozitár sa zaplní o menej ako {$PBR_DISK_DAYS_HIGH} dní', 'HIGH',
          'Po zaplnení zlyhajú zálohy aj archivácia WAL (archive-push na DB serveroch sa začne hromadiť).')]),
    # --- plánovač (samostatná služba pgbrdashboard-scheduler) ---
    ('pgbr.scheduler_ok', 'Plánovač záloh beží', '$.scheduler_ok', 'UNSIGNED', '',
     '1 = plánovač posiela heartbeat (najviac 2 min starý).', False, [
         ('trg scheduler', f'last(/{T}/pgbr.scheduler_ok)=0',
          'pgBackRest: plánovač záloh nebeží', 'HIGH',
          'Žiadne plánované zálohy, verify ani version check. Na serveri: systemctl status pgbrdashboard-scheduler; '
          'journalctl -u pgbrdashboard-scheduler -n 50')]),
    ('pgbr.scheduler_heartbeat_age_s', 'Plánovač — vek heartbeatu', '$.scheduler_heartbeat_age_s', 'UNSIGNED', 's',
     'Sekundy od posledného heartbeatu plánovača (každých 15 s).', True, []),
    ('pgbr.scheduler_mode', 'Plánovač — režim', '$.scheduler_mode', 'CHAR', '',
     'service = samostatná služba pgbrdashboard-scheduler, embedded = vo webe (pred prechodom).', True, []),
    ('pgbr.scheduler_pending_restart', 'Plánovač čaká na reštart s novou verziou', '$.scheduler_pending_restart',
     'UNSIGNED', '', '1 = nasadená nová verzia, plánovač sa reštartuje, keď nebude bežať záloha/verify.', False, [
         ('trg scheduler restart', f'min(/{T}/pgbr.scheduler_pending_restart,6h)=1',
          'pgBackRest: plánovač 6 h čaká na reštart s novou verziou', 'WARNING',
          'Stále beží nejaká jeho pgbackrest úloha (dlhá full/verify?). Beží stará verzia plánovača. '
          'Ručne: systemctl restart pgbrdashboard-scheduler (preruší bežiace zálohy).')]),
    ('pgbr.data_backup_age_h', 'Záloha data/ — vek', '$.data_backup_age_h', 'FLOAT', 'h',
     'Hodiny od poslednej zálohy /opt/pgbrdashboard/data (plány, verify história, audit) — denne 00:45.', True, [
         ('trg data backup', f'last(/{T}/pgbr.data_backup_age_h)>{{$PBR_DATA_BACKUP_MAX_AGE_H}}',
          'pgBackRest: záloha data/ dashboardu staršia ako {$PBR_DATA_BACKUP_MAX_AGE_H} h', 'WARNING',
          'Denná záloha plánov, histórie verify a auditu nebeží alebo zlyháva (DATA_BACKUP_DIR). '
          'journalctl -u pgbrdashboard-scheduler | grep DATA-BACKUP')]),
    ('pgbr.data_backup_ok', 'Záloha data/ — posledná OK', '$.data_backup_ok', 'UNSIGNED', '',
     '0 = posledný pokus o zálohu data/ zlyhal.', False, [
         ('trg data backup failed', f'last(/{T}/pgbr.data_backup_ok)=0',
          'pgBackRest: záloha data/ dashboardu zlyhala', 'WARNING',
          'Plný disk alebo práva na DATA_BACKUP_DIR. journalctl -u pgbrdashboard-scheduler | grep DATA-BACKUP')]),
    # --- AD prihlásenie ---
    ('pgbr.ldap_ok', 'AD prihlásenie funguje', '$.ldap_ok', 'UNSIGNED', '',
     '1 = certifikát DC platný a servisný účet sa prihlási (kontrola každých 10 min). Bez LDAP žiadne dáta.', True, [
         ('trg ldap', f'last(/{T}/pgbr.ldap_ok)=0',
          'pgBackRest: prihlásenie cez AD nefunguje', 'HIGH',
          'Detail v položke „AD — chyba“. Časté príčiny: expirovaný/nedôveryhodný certifikát DC, '
          'zamknutý alebo vypnutý servisný účet, expirované heslo servisného účtu. Núdzový lokálny účet funguje.')]),
    ('pgbr.ldap_error', 'AD — chyba', '$.ldap_error', 'CHAR', '',
     'Chyba poslednej kontroly AD (prázdne = OK).', True, []),
    ('pgbr.ldap_cert_days_left', 'AD — dni do expirácie certifikátu DC', '$.ldap_cert_days_left', 'UNSIGNED', 'd',
     'Najmenší počet dní platnosti certifikátu spomedzi DC v LDAP_URL.', True, [
         ('trg ldap cert warn', f'last(/{T}/pgbr.ldap_cert_days_left)<{{$PBR_LDAP_CERT_DAYS_WARN}}',
          'pgBackRest: certifikát DC expiruje o menej ako {$PBR_LDAP_CERT_DAYS_WARN} dní', 'WARNING',
          'Obnov certifikát DC (auto-enrollment / interná CA), inak prestane fungovať LDAPS.'),
         ('trg ldap cert high', f'last(/{T}/pgbr.ldap_cert_days_left)<{{$PBR_LDAP_CERT_DAYS_HIGH}}',
          'pgBackRest: certifikát DC expiruje o menej ako {$PBR_LDAP_CERT_DAYS_HIGH} dní', 'HIGH',
          'Po expirácii sa nikto neprihlási cez AD (len núdzový lokálny účet).')]),
    # --- prihlásenia ---
    ('pgbr.login_failed_5m', 'Neúspešné prihlásenia za 5 min', '$.login_failed_5m', 'UNSIGNED', '',
     'Počet zlých mien/hesiel na /login za posledných 5 min (počítadlo v pamäti webu — reštart webu ho vynuluje).',
     False, [
         ('trg login failed', f'last(/{T}/pgbr.login_failed_5m)>={{$PBR_LOGIN_FAILED_WARN}}',
          'pgBackRest: aspoň {$PBR_LOGIN_FAILED_WARN} neúspešných prihlásení za 5 min', 'WARNING',
          'Možné hádanie hesiel. Dashboard -> Audit, filter prihlásenia / výsledok odmietnuté: '
          'ktorý účet a ktorá IP klienta; journalctl -u pgbrdashboard | grep auth.login | grep denied')]),
    ('pgbr.login_blocked_5m', 'Zablokované prihlásenia (429) za 5 min', '$.login_blocked_5m', 'UNSIGNED', '',
     'Počet pokusov o prihlásenie odmietnutých limitom (HTTP 429) za posledných 5 min '
     '(počítadlo v pamäti webu — reštart webu ho vynuluje).', False, [
         ('trg login blocked', f'last(/{T}/pgbr.login_blocked_5m)>={{$PBR_LOGIN_BLOCKED_WARN}}',
          'pgBackRest: niekto narazil na limit prihlásenia', 'WARNING',
          'Limit 10 zlých pokusov/min na meno a IP alebo 30/min na IP. Dashboard -> Audit, výsledok rate limit '
          '(do súboru najviac 1 záznam na klienta za 10 min); vzorka v journale (najviac 1 riadok/s, '
          'preskočené v poli journal_suppressed, celkový počet = táto položka): '
          'journalctl -u pgbrdashboard | grep auth.login | grep rate_limited')]),
]

# ---------- per stanza (LLD prototypy) ----------
S = "$.stanzas['{#PBR_STANZA}']"
PROTOS = [
    # zachované z pôvodného template
    dict(uuid='3ac9770e12134cefab1e8733cfb8a56c', key='pgbr.stanza.version.checked.age', vt='FLOAT', units='s',
         name='vek posledného version checku (s)', path='version_checked_age_s', nullable=True,
         desc='Koľko sekúnd uplynulo od posledného pgbackrest check behu.\nBeh je naplánovaný každých 5 min, hodnota by mala byť < 360s.\nAk stúpa nad 1h, scheduler nefunguje.',
         triggers=[dict(uuid='767714c7ade54b22a439f69132049a6f',
                        expr='last(/{T}/pgbr.stanza.version.checked.age[{#PBR_STANZA}])>3600',
                        name='pgBackRest [{#PBR_STANZA}]: version check scheduler nebežal viac ako 1h', prio='WARNING',
                        desc='Version check má bežať každých 5 min. Ak sa nezaznamenal viac ako 60 min,\nAPScheduler v dashboarde spadol alebo run_version_health_checks() má výnimku.\nSkontroluj: journalctl -u pgbrdashboard | grep VERSION-CHECK')]),
    dict(uuid='e069438590484dc0b968cc475ee2cd41', key='pgbr.stanza.version.error_kind', vt='TEXT',
         name='version error kind', path='version_error_kind', nullable='empty',
         desc='Kategória zlyhania pgbackrest check:\n  version_mismatch - rôzne verzie pgbackrest na backup a DB\n  connection - nemožno sa pripojiť na DB (SSH, sieť, host key)\n  timeout - check trval viac ako 30s\n  other - iná chyba (pozri version.error_msg)\n  prázdne = OK'),
    dict(uuid='c33dbbc603a247eb9619dc378634d427', key='pgbr.stanza.version.error_msg', vt='TEXT',
         name='version error msg', path='version_error', nullable='empty',
         desc='Textový popis zlyhania z pgbackrest check (pre debugging).'),
    dict(uuid='0dcb22d9659a47758606773f26479209', key='pgbr.stanza.version.ok', vt='UNSIGNED',
         name='version check OK', path='version_ok', nullable=True,
         desc='Výsledok periodického `pgbackrest check --stanza=X` (každých 5 min).\n1 = OK (verzie na backup serveri a DB sedia, spojenie funguje)\n0 = FAIL (version mismatch, connection error, alebo timeout)',
         triggers=[dict(uuid='0796880d93b34a81855e7904f01fce72',
                        expr='last(/{T}/pgbr.stanza.version.ok[{#PBR_STANZA}])=0',
                        name='pgBackRest [{#PBR_STANZA}]: pgbackrest check zlyhal ({ITEM.LASTVALUE2})', prio='HIGH',
                        expr_extra='and last(/{T}/pgbr.stanza.version.error_kind[{#PBR_STANZA}])<>""',
                        desc='Dashboard každých 5 min spúšťa `pgbackrest check --stanza=X`, ktorý overí spojenie\nbackup <-> DB. Ak zlyhá, zálohy tejto stanzy nebudú bežať. Najčastejšia príčina:\nrozdielna verzia pgbackrest na backup serveri a DB (po apt upgrade na jednej strane).\n\nRiešenie:\nansible db_servers -b -m apt -a "name=pgbackrest state=latest update_cache=yes"\n\nDetaily chyby: item version.error_msg')]),
    # nové
    dict(key='pgbr.stanza.status', vt='CHAR', name='status', path='status',
         desc='OK / ERROR / NO_BACKUPS — stav stanzy podľa pgbackrest info.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.status[{#PBR_STANZA}])<>"OK"',
                        name='pgBackRest [{#PBR_STANZA}]: stanza v stave {ITEM.LASTVALUE1}', prio='HIGH',
                        desc='pgbackrest info hlási problém so stanzou (chýba úspešná záloha, chyba repozitára).')]),
    dict(key='pgbr.stanza.backup.age', vt='FLOAT', units='h', name='vek poslednej úspešnej zálohy', path='last_backup_age_h',
         nullable=True, desc='Hodiny od konca poslednej úspešnej zálohy (ľubovoľný typ).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.backup.age[{#PBR_STANZA}])>{$PBR_BACKUP_MAX_AGE_H:"{#PBR_ENV}"}',
                        name='pgBackRest [{#PBR_STANZA}]: posledná záloha je staršia ako {$PBR_BACKUP_MAX_AGE_H:"{#PBR_ENV}"} h', prio='HIGH',
                        desc='Limit podľa prostredia: makro {$PBR_BACKUP_MAX_AGE_H:"prod"} atď.\nPozri log stanzy v dashboarde a Plánovač.')]),
    dict(key='pgbr.stanza.full.age', vt='FLOAT', units='h', name='vek poslednej FULL zálohy', path='last_full_age_h',
         nullable=True, desc='Hodiny od poslednej úspešnej full zálohy.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.full.age[{#PBR_STANZA}])>{$PBR_FULL_MAX_AGE_H:"{#PBR_ENV}"}',
                        name='pgBackRest [{#PBR_STANZA}]: FULL záloha staršia ako {$PBR_FULL_MAX_AGE_H:"{#PBR_ENV}"} h', prio='AVERAGE',
                        desc='Bez čerstvej full rastie reťaz diff/incr a pri retention-full=2 aj riziko straty bodu obnovy.')]),
    dict(key='pgbr.stanza.backup.failed', vt='UNSIGNED', name='posledná záloha zlyhala', path='last_backup_failed',
         desc='1 = posledný pokus o zálohu skončil chybou (staršia úspešná záloha môže existovať).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.backup.failed[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: posledná záloha zlyhala', prio='AVERAGE',
                        desc='Pozri log stanzy v dashboarde (sekcia Posledné logy).')]),
    dict(key='pgbr.stanza.backup.anomaly', vt='UNSIGNED', name='nezvyčajná posledná záloha', path='backup_anomaly',
         desc='1 = najnovšia úspešná záloha je výrazne väčšia / dlhšia (alebo full výrazne menší) ako medián\n'
              'posledných 10 záloh toho istého typu. Dôvod je v item „nezvyčajná záloha — dôvod“.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.backup.anomaly[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: nezvyčajná záloha (veľkosť alebo trvanie)', prio='WARNING',
                        desc='Záloha sa podarila, ale jej veľkosť alebo trvanie sa výrazne líši od bežných hodnôt:\n'
                             'veľký import, rast tabuľky, pomalý disk/sieť, alebo podozrivo malý full.\n'
                             'Detail stanzy -> História záloh (zvýraznený riadok).')]),
    dict(key='pgbr.stanza.backup.anomaly.text', vt='CHAR', name='nezvyčajná záloha — dôvod', path='backup_anomaly_text',
         nullable='empty', desc='Prečo je najnovšia záloha nezvyčajná (prázdne = v poriadku).'),
    dict(key='pgbr.stanza.stale', vt='UNSIGNED', name='záloha zastaraná podľa plánu', path='stale',
         desc='1 = status OK, ale od poslednej úspešnej zálohy ubehlo viac ako 2× najdlhšia očakávaná medzera\nmedzi zálohami (všetky plány stanzy dokopy) + 30 min — plán sa nespúšťa, stanza vypnutá, …\nNehlási sa, kým záloha beží alebo je stanza v údržbe. Nezávisí od makier — počíta dashboard.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.stale[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: zálohy nebežia podľa plánu', prio='WARNING',
                        desc='Posledná úspešná záloha je staršia, ako plán predpokladá. Skontroluj Plánovač a log.')]),
    dict(key='pgbr.stanza.maintenance', vt='UNSIGNED', name='v režime údržby', path='maintenance',
         desc='1 = stanza je v dashboarde v režime údržby (migrácia, odstávka DB): plánované zálohy\n'
              'a verify sa nespúšťajú a ostatné triggery stanzy mlčia. Údržba má vždy koniec (najviac 30 dní).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.maintenance[{#PBR_STANZA}])=1',
                        name='pgBackRest [{#PBR_STANZA}]: stanza v režime údržby', prio='INFO',
                        in_maintenance_too=True,
                        desc='Zapnuté v dashboarde (detail stanzy -> Údržba). Kto a prečo: Audit, akcia maintenance.\n'
                             'Kým trvá, ostatné triggery tejto stanzy sú potlačené.')]),
    dict(key='pgbr.stanza.backup.running', vt='UNSIGNED', name='záloha práve beží', path='backup_running',
         desc='1 = pre stanzu beží pgbackrest backup.'),
    dict(key='pgbr.stanza.backup.count', vt='UNSIGNED', name='počet záloh v repozitári', path='count_total',
         desc='Celkový počet záloh (full + diff + incr) podľa retencie.'),
    dict(key='pgbr.stanza.backup.size', vt='UNSIGNED', units='B', name='veľkosť poslednej zálohy', path='last_backup_size_b',
         desc='Veľkosť poslednej úspešnej zálohy (delta — čo záloha reálne zapísala).'),
    dict(key='pgbr.stanza.wal.age', vt='FLOAT', units='s', name='vek posledného archivovaného WAL', path='wal_last_archive_age_s',
         nullable=True, desc='Sekundy od posledného WAL segmentu v repozitári (mtime súboru).\nNeprodukčná nečinná DB WAL negeneruje — limit je preto per prostredie.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.wal.age[{#PBR_STANZA}])>{$PBR_WAL_MAX_AGE_S:"{#PBR_ENV}"}',
                        name='pgBackRest [{#PBR_STANZA}]: žiadny nový WAL viac ako {$PBR_WAL_MAX_AGE_S:"{#PBR_ENV}"} s', prio='HIGH',
                        desc='archive-push na DB serveri zaostáva alebo zlyháva — bod obnovy (PITR) zaostáva.\nNa DB: pgbackrest --stanza=X check, log archive-push, archive_command v PostgreSQL.')]),
    dict(key='pgbr.stanza.verify.status', vt='CHAR', name='verify status', path='verify_status',
         desc='OK / ERROR / NEVER — výsledok posledného týždenného pgbackrest verify.',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.verify.status[{#PBR_STANZA}])="ERROR"',
                        name='pgBackRest [{#PBR_STANZA}]: verify našiel chybu v zálohách', prio='HIGH',
                        desc='pgbackrest verify zistil poškodené súbory v repozitári. Log: Dashboard -> stanza -> Posledné logy -> Verify.')]),
    dict(key='pgbr.stanza.verify.age', vt='FLOAT', units='h', name='vek posledného verify', path='verify_age_h',
         nullable=True, desc='Hodiny od posledného verify (pri AUTO_PLANS=1 beží automaticky každú nedeľu).',
         triggers=[dict(expr='last(/{T}/pgbr.stanza.verify.age[{#PBR_STANZA}])>{$PBR_VERIFY_MAX_AGE_H}',
                        name='pgBackRest [{#PBR_STANZA}]: verify nebežal viac ako {$PBR_VERIFY_MAX_AGE_H} h', prio='WARNING',
                        desc='Týždenný verify sa nespustil (dashboard nebežal, stanza bola celý čas obsadená). '
                             'S AUTO_PLANS=0 ho treba spúšťať ručne.')]),
]

MACROS = [
    ('{$PBR_BACKUP_MAX_AGE_H}', '48', 'Max. vek poslednej úspešnej zálohy (h) — default pre neprodukčné prostredia.'),
    ('{$PBR_BACKUP_MAX_AGE_H:"prod"}', '26', 'Max. vek poslednej úspešnej zálohy (h) pre prod.'),
    ('{$PBR_FULL_MAX_AGE_H}', '200', 'Max. vek FULL zálohy (h) — full 1× týždenne + rezerva.'),
    ('{$PBR_WAL_MAX_AGE_S}', '86400', 'Max. vek posledného WAL (s) — neprodukčné DB môžu byť nečinné.'),
    ('{$PBR_WAL_MAX_AGE_S:"prod"}', '10800', 'Max. vek posledného WAL (s) pre prod — INCR každé 2 h + 1 h rezerva '
     '(nečinná DB v noci WAL negeneruje, každá záloha áno). Zlyhávajúci archive-push hlási aj check každých 5 min.'),
    ('{$PBR_VERIFY_MAX_AGE_H}', '192', 'Max. vek posledného verify (h) — týždenný + 1 deň.'),
    ('{$PBR_DISK_PCT_WARN}', '80', 'Obsadenosť repozitára — warning (%).'),
    ('{$PBR_DISK_PCT_HIGH}', '90', 'Obsadenosť repozitára — high (%).'),
    ('{$PBR_DISK_DAYS_WARN}', '30', 'Odhad zaplnenia repozitára — warning (dni).'),
    ('{$PBR_DISK_DAYS_HIGH}', '14', 'Odhad zaplnenia repozitára — high (dni).'),
    ('{$PBR_DATA_BACKUP_MAX_AGE_H}', '48', 'Max. vek zálohy data/ dashboardu (h) — denná + rezerva.'),
    ('{$PBR_LDAP_CERT_DAYS_WARN}', '30', 'Certifikát DC — warning (dni do expirácie).'),
    ('{$PBR_LDAP_CERT_DAYS_HIGH}', '7', 'Certifikát DC — high (dni do expirácie).'),
    ('{$PBR_LOGIN_FAILED_WARN}', '20', 'Neúspešné prihlásenia za 5 min — warning.'),
    ('{$PBR_LOGIN_BLOCKED_WARN}', '1', 'Prihlásenia odmietnuté limitom (429) za 5 min — warning.'),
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
Monitoring pgBackRest cez pgBackRest Dashboard /api/zabbix.
LLD per stanza, limity podľa prostredia cez kontext makier {#PBR_ENV} (prod/test/devl/qa/ta).
Token ide v hlavičke X-Auth-Token (nie v URL — tá končí v access logoch).
Na hoste nastav {$PBR_URL} (napr. https://pgbackrest.example.com) a {$PBR_TOKEN} (Secret text).
Zdroj: repo pgbackrest, zabbix/pgbackrest_dashboard_template.yaml.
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
w("              name: 'pgBackRest: dashboard neodpovedá 20 min'")
w("              priority: HIGH")
w("              description: " + block("""
/api/zabbix nevrátil dáta 20 min — služba pgbrdashboard nebeží, HAProxy/sieť, alebo zlý token (401).
Na serveri: systemctl status pgbrdashboard; curl -s http://127.0.0.1:8080/healthz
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
