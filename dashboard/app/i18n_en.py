"""Anglické preklady (kľúč = slovenský text). Použitie a pravidlá: i18n.py."""

# šablóny: {% trans %} a {{ _('…') }}; výrazy [[ … ]] musia ostať rovnaké
TEMPLATES = {
    'balík':
        'package',
    'nasadené':
        'deployed',
    'Plánovač':
        'Scheduler',
    'Príručka':
        'Guide',
    'prihlásený cez Active Directory':
        'signed in with Active Directory',
    'lokálny (núdzový) účet':
        'local (emergency) account',
    'Odhlásiť':
        'Sign out',
    'Jazyk':
        'Language',
    'Prihlásenie · pgBackRest':
        'Sign in · pgBackRest',
    'Meno':
        'Username',
    'meno':
        'user',
    'meno@doména':
        'user@domain',
    'Heslo':
        'Password',
    'alebo':
        'or',
    'Prihlásiť sa cez Microsoft':
        'Sign in with Microsoft',
    'Prihlásiť':
        'Sign in',
    'Skúsiť znova':
        'Try again',
    "⛔ <strong>Plánovač záloh nebeží</strong>[[ metrics.scheduler.heartbeat_age_s ? $t(' (posledný heartbeat pred ') + schedulerAge + ')' : '' ]] — plánované zálohy, verify ani version check sa nespúšťajú.":
        "⛔ <strong>The backup scheduler is not running</strong>[[ metrics.scheduler.heartbeat_age_s ? $t(' (posledný heartbeat pred ') + schedulerAge + ')' : '' ]] — scheduled backups, verify and version checks are not being started.",
    "⚠ <strong>[[ orphans.length ]]</strong> plánov pre neexistujúce stanzy: [[ [...new Set(orphans.map(o => o.stanza))].join(', ') ]]":
        "⚠ <strong>[[ orphans.length ]]</strong> schedule(s) for stanzas that no longer exist: [[ [...new Set(orphans.map(o => o.stanza))].join(', ') ]]",
    'Odstrániť všetky':
        'Remove all',
    'Zoznam stanz':
        'Stanzas',
    '📊 Prehľad':
        '📊 Overview',
    'hľadať stanzu / IP…':
        'find stanza / IP…',
    'Hľadať stanzu':
        'Find stanza',
    'Nič nenájdené.':
        'Nothing found.',
    '🛠 ÚDRŽBA':
        '🛠 MAINTENANCE',
    'Využitie disku (Repo)':
        'Disk usage (repo)',
    'Odhad z trendu obsadeného miesta za 14 dní — detail v prehľade (Kapacita repozitára)':
        'Estimated from the used-space trend over 14 days — details in the overview (Repository capacity)',
    'Odhad zaplnenia:':
        'Estimated full in:',
    '~[[ storage.days_until_full ]] dní':
        '~[[ storage.days_until_full ]] days',
    'Navigácia':
        'Navigation',
    'Plánované zálohy a verify sa nespúšťajú, alarmy stanzy mlčia':
        'Scheduled backups and verify are not started and alerts for this stanza are muted',
    '🛠 Údržba':
        '🛠 Maintenance',
    '⚡ Záloha':
        '⚡ Backup',
    'posledná úspešná <strong>[[ timeAgo(currentMetrics.last_success_timestamp) ]]</strong>':
        'last successful <strong>[[ timeAgo(currentMetrics.last_success_timestamp) ]]</strong>',
    "ďalšia <strong>[[ currentMetrics.next_type ? currentMetrics.next_type.toUpperCase() + ' ' : '' ]][[ currentMetrics.next_run || '—' ]]</strong>":
        "next <strong>[[ currentMetrics.next_type ? currentMetrics.next_type.toUpperCase() + ' ' : '' ]][[ currentMetrics.next_run || '—' ]]</strong>",
    'Súčet záloh stanzy v repozitári (bez WAL archívu)':
        "Total size of this stanza's backups in the repository (without the WAL archive)",
    'v repozitári <strong>[[ formatSize(currentCapacity.size) ]]</strong>':
        'in repository <strong>[[ formatSize(currentCapacity.size) ]]</strong>',
    '([[ growthText(currentCapacity.growth_7d) ]] / 7 dní)':
        '([[ growthText(currentCapacity.growth_7d) ]] / 7 days)',
    "⚠ <strong>Nezvyčajná posledná záloha</strong> ([[ currentMetrics.anomaly.type.toUpperCase() ]] [[ currentMetrics.anomaly.label ]]): [[ currentMetrics.anomaly.reasons.join('; ') ]]":
        "⚠ <strong>Unusual last backup</strong> ([[ currentMetrics.anomaly.type.toUpperCase() ]] [[ currentMetrics.anomaly.label ]]): [[ currentMetrics.anomaly.reasons.join('; ') ]]",
    'Záloha sa podarila — porovnanie s mediánom posledných 10 záloh toho istého typu.':
        'The backup succeeded — it is compared with the median of the last 10 backups of the same type.',
    '🛠 <strong>Stanza je v údržbe</strong> do [[ formatTime(currentMaintenance.until) ]]':
        '🛠 <strong>Stanza is in maintenance</strong> until [[ formatTime(currentMaintenance.until) ]]',
    '(ešte [[ pbr.duration(currentMaintenance.until - Date.now() / 1000) ]])':
        '([[ pbr.duration(currentMaintenance.until - Date.now() / 1000) ]] left)',
    'Plánované zálohy a verify sa nespúšťajú, Zabbix triggery stanzy mlčia. Manuálna záloha funguje.':
        'Scheduled backups and verify are not started and Zabbix triggers for this stanza are muted. Manual backups still work.',
    'Predĺžiť':
        'Extend',
    'Ukončiť údržbu':
        'End maintenance',
    "Najnovšia záloha[[ currentMetrics.last_backup_type ? ' (' + currentMetrics.last_backup_type.toUpperCase() + ')' : '' ]] <strong>dobehla s chybami</strong> — pgBackRest v nej našiel chyby, typicky neplatné checksumy stránok (poškodené dáta v databáze, nie problém zálohovania). Dashboard ju nepočíta ako úspešnú ani do okna obnovy; údaje vyššie patria poslednej zálohe bez chýb.":
        "The latest backup[[ currentMetrics.last_backup_type ? ' (' + currentMetrics.last_backup_type.toUpperCase() + ')' : '' ]] <strong>finished with errors</strong> — pgBackRest found errors in it, typically invalid page checksums (corrupted data in the database, not a backup problem). The dashboard does not count it as successful or include it in the recovery window; the figures above refer to the last backup without errors.",
    "Zoznam poškodených súborov: <code>[[ 'pgbackrest --stanza=' + selectedStanza + ' --set=' + currentMetrics.last_backup_label + ' info' ]]</code>":
        "List of corrupted files: <code>[[ 'pgbackrest --stanza=' + selectedStanza + ' --set=' + currentMetrics.last_backup_label + ' info' ]]</code>",
    'Prebieha zálohovanie...':
        'Backup in progress...',
    'Spracovaný objem (súčet veľkostí súborov, vrátane nezmenených pri --delta)':
        'Amount processed (sum of file sizes, including files unchanged with --delta)',
    'Prebieha verify...':
        'Verify in progress...',
    'beží [[ verifyRunningAge ]]':
        'running for [[ verifyRunningAge ]]',
    'Kontrola integrity repozitára (<code>pgbackrest verify</code>). Môže trvať niekoľko minút v závislosti od veľkosti repozitára.':
        'Repository integrity check (<code>pgbackrest verify</code>). It can take several minutes depending on the repository size.',
    '⚠ Záloha nereaguje (stalled)':
        '⚠ Backup is not responding (stalled)',
    "✖ Posledný beh zálohy skončil chybou[[ backupFailed.percent != null ? $t(' (pri ') + backupFailed.percent + ' %)' : '' ]][[ backupFailed.failed_at ? ' · ' + backupFailed.failed_at : '' ]]":
        "✖ The last backup run ended with an error[[ backupFailed.percent != null ? $t(' (pri ') + backupFailed.percent + ' %)' : '' ]][[ backupFailed.failed_at ? ' · ' + backupFailed.failed_at : '' ]]",
    'Celý priebeh je v logu nižšie (filter <code>error</code>). Údaje o zálohách patria poslednej <strong>úspešnej</strong> zálohe.':
        'The full run is in the log below (filter <code>error</code>). The backup figures refer to the last <strong>successful</strong> backup.',
    'Retention / Zálohy':
        'Retention / Backups',
    'WAL Archív':
        'WAL archive',
    'Bez detailov':
        'No details',
    'Repozitáre':
        'Repositories',
    'WAL Archív — rozsah segmentov':
        'WAL archive — segment range',
    'Retencia &amp; expire':
        'Retention &amp; expire',
    'Nastavenie (repo1)':
        'Settings (repo1)',
    'retention-full nie je nastavené — pgbackrest nič neexpiruje':
        'retention-full is not set — pgbackrest expires nothing',
    "WAL: [[ retention.settings['retention-archive'] ? retention.settings['retention-archive'] + ' × ' : '' ]][[ retention.settings['retention-archive-type'] ]] (drží sa pre ponechané zálohy)":
        "WAL: [[ retention.settings['retention-archive'] ? retention.settings['retention-archive'] + ' × ' : '' ]][[ retention.settings['retention-archive-type'] ]] (kept for the retained backups)",
    'Čo repo drží':
        'What the repo holds',
    'Najskorší bod obnovy: <strong>[[ formatTime(retention.oldest_backup.stop) ]]</strong>':
        'Earliest recovery point: <strong>[[ formatTime(retention.oldest_backup.stop) ]]</strong>',
    'WAL od [[ retention.wal_min ]]':
        'WAL since [[ retention.wal_min ]]',
    'Posledný expire':
        'Last expire',
    'odstránené zálohy: <strong>[[ expiredCount ]]</strong>':
        'removed backups: <strong>[[ expiredCount ]]</strong>',
    '(detail v tooltipe)':
        '(details in the tooltip)',
    'žiadna záloha nebola po retencii':
        'no backup was past retention',
    'v logu nenájdený (beží automaticky po úspešnej zálohe)':
        'not found in the log (runs automatically after a successful backup)',
    'Náhľad expire — čo by sa zmazalo pri retencii':
        'Expire preview — what would be deleted with retention',
    'iná hodnota retention-full (prázdne = aktuálne nastavenie)':
        'different retention-full value (empty = current setting)',
    'retention-full pre náhľad expire':
        'retention-full for the expire preview',
    'nič nemaže (--dry-run)':
        'deletes nothing (--dry-run)',
    "Pri retention-full = [[ expirePreview.retention_full || retention.settings['retention-full'] ]]:":
        "With retention-full = [[ expirePreview.retention_full || retention.settings['retention-full'] ]]:",
    'nič by sa nezmazalo':
        'nothing would be deleted',
    'a WAL k nim':
        'and their WAL',
    'Najskorší bod obnovy by sa posunul':
        'The earliest recovery point would move',
    'na <strong>[[ formatTime(expireSummary.newOldest) ]]</strong>':
        'to <strong>[[ formatTime(expireSummary.newOldest) ]]</strong>',
    '&nbsp;(o [[ pbr.duration(expireSummary.newOldest - retention.oldest_backup.stop) ]] neskôr)':
        '&nbsp;([[ pbr.duration(expireSummary.newOldest - retention.oldest_backup.stop) ]] later)',
    'Nezostala by žiadna záloha.':
        'No backup would be left.',
    'zoznam záloh a WAL':
        'list of backups and WAL',
    'Okno obnovy (PITR)':
        'Recovery window (PITR)',
    'WAL [[ recovery.archive_id ]] · [[ recovery.segments ]] segmentov · overené [[ timeAgo(recovery.checked_at) ]]':
        'WAL [[ recovery.archive_id ]] · [[ recovery.segments ]] segments · checked [[ timeAgo(recovery.checked_at) ]]',
    'načítavam…':
        'loading…',
    'Okno obnovy sa nedá zistiť: [[ recovery.reason ]]':
        'Cannot determine the recovery window: [[ recovery.reason ]]',
    'Obnova na <strong>ľubovoľný okamih</strong> od <strong>[[ formatTime(recovery.pitr_from_ts) ]]</strong> do <strong>[[ formatTime(recovery.pitr_to_ts) ]]</strong>':
        'Restore to <strong>any point in time</strong> from <strong>[[ formatTime(recovery.pitr_from_ts) ]]</strong> to <strong>[[ formatTime(recovery.pitr_to_ts) ]]</strong>',
    'Žiadna záloha nemá súvislý WAL až po posledný segment — PITR do súčasnosti nie je možný.':
        'No backup has continuous WAL up to the latest segment — PITR to the present is not possible.',
    'posledný archivovaný WAL [[ timeAgo(recovery.last_wal_ts) ]] — novšie zmeny by sa pri obnove stratili':
        'last archived WAL [[ timeAgo(recovery.last_wal_ts) ]] — newer changes would be lost in a restore',
    'Odhad z rýchlosti posledných full záloh a objemu WAL za poslednou zálohou — skutočnú dobu ukáže až skúšobná obnova.':
        'Estimated from the speed of recent full backups and the amount of WAL since the last backup — only a test restore shows the real time.',
    'Obnova na teraz by trvala približne <strong>[[ pbr.duration(recovery.rto.total_s) ]]</strong>':
        'Restoring to now would take about <strong>[[ pbr.duration(recovery.rto.total_s) ]]</strong>',
    '— kopírovanie [[ formatSize(recovery.rto.copy_bytes) ]] pri [[ formatSize(recovery.rto.copy_bps) ]]/s (rýchlosť full záloh) + prehranie [[ formatSize(recovery.rto.wal_bytes) ]] WAL; len odhad':
        '— copying [[ formatSize(recovery.rto.copy_bytes) ]] at [[ formatSize(recovery.rto.copy_bps) ]]/s (full backup speed) + replaying [[ formatSize(recovery.rto.wal_bytes) ]] of WAL; estimate only',
    'Kliknutím vyberiete cieľový čas obnovy':
        'Click to pick the recovery target time',
    'teraz':
        'now',
    'okno PITR':
        'PITR window',
    'súvislý WAL':
        'continuous WAL',
    'diera vo WAL':
        'WAL gap',
    'zvolený cieľ':
        'selected target',
    '✖ <strong>[[ recovery.gaps.length ]]×</strong> diera vo WAL archíve — na čas v diere sa obnoviť nedá:':
        '✖ <strong>[[ recovery.gaps.length ]]×</strong> gap in the WAL archive — a time inside a gap cannot be restored:',
    '[[ formatTime(g.from_ts) ]] – [[ formatTime(g.to_ts) ]] · chýba [[ g.missing ]] segmentov ([[ g.after ]] → [[ g.before ]])':
        '[[ formatTime(g.from_ts) ]] – [[ formatTime(g.to_ts) ]] · [[ g.missing ]] segments missing ([[ g.after ]] → [[ g.before ]])',
    'Kalkulačka obnovy (PITR na cieľový čas)':
        'Recovery calculator (PITR to a target time)',
    'Informatívny prepočet — dashboard obnovu z webu nikdy nespúšťa':
        'For information only — the dashboard never starts a restore from the web',
    'Cieľový čas:':
        'Target time:',
    'Cieľový čas obnovy':
        'Recovery target time',
    'pred 1 h':
        '1 h ago',
    'pred 4 h':
        '4 h ago',
    'pred 24 h':
        '24 h ago',
    'najstarší bod':
        'earliest point',
    'posledný WAL':
        'latest WAL',
    'Akcia po obnove (<code>--target-action</code>):':
        'Action after restore (<code>--target-action</code>):',
    'pause (pozastaviť DB pred zápismi — odporúčané)':
        'pause (pause the DB before writes — recommended)',
    'promote (okamžite spustiť DB ako primary)':
        'promote (start the DB as primary immediately)',
    'Obnova len zmenených súborov (rýchlejšia)':
        'Restore only changed files (faster)',
    '<code>--delta</code> (rýchla obnova len zmenených súborov)':
        '<code>--delta</code> (fast restore of changed files only)',
    '<strong>Obnova na tento čas nie je možná:</strong> [[ pitrCalc.reason ]]':
        '<strong>Restore to this time is not possible:</strong> [[ pitrCalc.reason ]]',
    'Základná záloha:':
        'Base backup:',
    'zastavená [[ formatTime(pitrCalc.base_backup.stop) ]]':
        'stopped [[ formatTime(pitrCalc.base_backup.stop) ]]',
    'Prehratie WAL:':
        'WAL replay:',
    '<strong>[[ pitrCalc.wal_segments ]] segmentov</strong>':
        '<strong>[[ pitrCalc.wal_segments ]] segments</strong>',
    'cca [[ formatSize(pitrCalc.wal_bytes) ]]':
        'approx. [[ formatSize(pitrCalc.wal_bytes) ]]',
    'Odhad doby obnovy (RTO):':
        'Estimated restore time (RTO):',
    'kopírovanie [[ pbr.duration(pitrCalc.rto.copy_s) ]] + WAL [[ pbr.duration(pitrCalc.rto.wal_s) ]]':
        'copying [[ pbr.duration(pitrCalc.rto.copy_s) ]] + WAL [[ pbr.duration(pitrCalc.rto.wal_s) ]]',
    'Príkaz pre terminál na databázovom serveri:':
        'Command for the terminal on the database server:',
    '<strong>Postup pre DBA:</strong> Zastavte PostgreSQL (<code>sudo systemctl stop postgresql</code>), spustite príkaz vyššie pod používateľom <code>postgres</code> a po overení konzistencie službu spustite.':
        '<strong>Steps for the DBA:</strong> Stop PostgreSQL (<code>sudo systemctl stop postgresql</code>), run the command above as the <code>postgres</code> user and start the service once you have verified consistency.',
    'Zo súborov archívu v repozitári (repo1 na tomto serveri). Samotnú obnovu dashboard nerobí.':
        'Based on the archive files in the repository (repo1 on this server). The dashboard does not perform the restore itself.',
    'Plány zálohovania':
        'Backup schedules',
    'upraviť v Plánovači →':
        'edit in Scheduler →',
    'Stanza nemá žiaden plán zálohovania.':
        'The stanza has no backup schedule.',
    'ďalšia [[ s.next_run_str ]]':
        'next [[ s.next_run_str ]]',
    'automatický plán (generuje sa pri štarte plánovača)':
        'automatic schedule (generated when the scheduler starts)',
    'Verify beží automaticky raz týždenne v nedeľu (08:00–19:40).':
        'Verify runs automatically once a week on Sunday (08:00–19:40).',
    '📈 Veľkosť a trvanie záloh':
        '📈 Backup size and duration',
    "posledných [[ Math.min(30, filteredBackups.length) ]] · filter podľa histórie nižšie ([[ backupTypeFilter === 'all' ? $t('všetky typy') : backupTypeFilter.toUpperCase() ]])":
        "last [[ Math.min(30, filteredBackups.length) ]] · filtered by the history below ([[ backupTypeFilter === 'all' ? $t('všetky typy') : backupTypeFilter.toUpperCase() ]])",
    'História záloh':
        'Backup history',
    '[[ filteredBackups.length ]] / [[ currentStanza.backup.length ]] záznamov':
        '[[ filteredBackups.length ]] / [[ currentStanza.backup.length ]] records',
    'Zlyhané behy — posledných 30 dní':
        'Failed runs — last 30 days',
    'Načítavam…':
        'Loading…',
    'Žiadny zlyhaný ani vzdaný beh.':
        'No failed or abandoned run.',
    '· trvanie [[ pbr.duration(r.duration_s) ]]':
        '· duration [[ pbr.duration(r.duration_s) ]]',
    'návratový kód pgbackrest':
        'pgbackrest return code',
    '(kód [[ r.rc ]])':
        '(code [[ r.rc ]])',
    'Čo s tým: [[ r.hint ]]':
        'What to do: [[ r.hint ]]',
    'V logu stanzy sa k tomuto času nenašiel riadok ERROR/WARN (log mohol byť medzitým zrotovaný).':
        'No ERROR/WARN line was found in the stanza log for this time (the log may have been rotated since).',
    'Typ':
        'Type',
    'Štart':
        'Start',
    'Trvanie':
        'Duration',
    'Veľkosť':
        'Size',
    'Záloha dobehla, ale pgBackRest v nej našiel chyby (typicky neplatné checksumy stránok). Detail: klik na label.':
        'The backup finished, but pgBackRest found errors in it (typically invalid page checksums). Details: click the label.',
    'na stránku:':
        'per page:',
    'Počet záloh na stránku':
        'Backups per page',
    '‹ Predošlá':
        '‹ Previous',
    'strana [[ backupPage ]] / [[ backupTotalPages ]]':
        'page [[ backupPage ]] / [[ backupTotalPages ]]',
    'Ďalšia ›':
        'Next ›',
    'Posledné logy stanzy':
        'Latest stanza logs',
    'zobrazených [[ filteredLogLines.length ]] / [[ logTotal ]] riadkov':
        'showing [[ filteredLogLines.length ]] / [[ logTotal ]] lines',
    'Filter riadkov logu':
        'Log line filter',
    '📊 Globálny prehľad záloh':
        '📊 Global backup overview',
    '⏸ pozastavené':
        '⏸ paused',
    'auto-refresh za':
        'auto-refresh in',
    'Stavy stanz':
        'Stanza status',
    'celkom':
        'total',
    '[[ kpiStaleCount ]] ZASTARANÁ':
        '[[ kpiStaleCount ]] STALE',
    '[[ kpiErrorCount ]] CHYBA':
        '[[ kpiErrorCount ]] ERROR',
    '0 problémov':
        '0 problems',
    'Repo Úložisko':
        'Repo storage',
    'Voľné: <strong>[[ storage.free ]] GB</strong>':
        'Free: <strong>[[ storage.free ]] GB</strong>',
    '· cca [[ storage.days_until_full ]] dní':
        '· approx. [[ storage.days_until_full ]] days',
    'Aktivita záloh':
        'Backup activity',
    'bežiacich procesov':
        'running processes',
    '✔ Pokojný stav (0 aktívnych)':
        '✔ Idle (0 active)',
    'Najbližší plán':
        'Next schedule',
    'Nenastavené':
        'Not set',
    'Termín: <strong>[[ kpiNextJob.next_run ]]</strong>':
        'Time: <strong>[[ kpiNextJob.next_run ]]</strong>',
    'filter: názov / prostredie':
        'filter: name / environment',
    'Filter stanz':
        'Stanza filter',
    'Stav':
        'Status',
    'Zobrazenie':
        'View',
    'Karty':
        'Cards',
    'Tabuľka':
        'Table',
    'zobrazených [[ overviewList.length ]] / [[ Object.keys(metrics.stanzas).length ]] · problémy navrchu':
        'showing [[ overviewList.length ]] / [[ Object.keys(metrics.stanzas).length ]] · problems first',
    'Vek poslednej úspešnej zálohy':
        'Age of the last successful backup',
    'Hodiny od poslednej úspešnej zálohy · čiarka = limit (2× interval plánu) · zelená OK, žltá zastaraná, červená chyba':
        'Hours since the last successful backup · dash = limit (2× schedule interval) · green OK, yellow stale, red error',
    'Časová os záloh':
        'Backup timeline',
    'Farba = najvyšší typ zálohy v daný deň · červený rámik = v ten deň zlyhal beh · klik na riadok = detail':
        'Colour = highest backup type on that day · red frame = a run failed that day · click a row = details',
    'Rozsah':
        'Range',
    '[[ n ]] dní':
        '[[ n ]] days',
    'len zlyhané':
        'failed only',
    'záloha + zlyhaný beh':
        'backup + failed run',
    'chýba (denný plán)':
        'missing (daily schedule)',
    'bez zálohy':
        'no backup',
    'mimo retencie':
        'outside retention',
    'Kapacita repozitára':
        'Repository capacity',
    'Hodinové vzorky obsadenosti disku · odhad z trendu za 14 dní · história [[ capacity.history_days ]] dní':
        'Hourly disk usage samples · estimated from the 14-day trend · [[ capacity.history_days ]] days of history',
    'Obsadené':
        'Used',
    'Voľné':
        'Free',
    '[[ growthText(capacity.forecast.per_day) ]] / deň':
        '[[ growthText(capacity.forecast.per_day) ]] / day',
    'málo dát':
        'not enough data',
    'Miesto dôjde':
        'Space runs out',
    "okolo [[ new Date(capacity.forecast.full_date).toLocaleDateString('sk-SK') ]]":
        "around [[ new Date(capacity.forecast.full_date).toLocaleDateString('sk-SK') ]]",
    'História sa zbiera — prvé vzorky zapisuje plánovač každú hodinu (graf od 2 vzoriek).':
        'History is being collected — the scheduler records samples every hour (chart from 2 samples).',
    'Najväčšie stanzy (zálohy v repozitári, bez WAL)':
        'Largest stanzas (backups in the repository, without WAL)',
    'Posledná úspešná':
        'Last successful',
    'Nasledujúca':
        'Next',
    'Najnovšia záloha dobehla s chybami (pgbackrest info: error — typicky neplatné checksumy stránok)':
        'The latest backup finished with errors (pgbackrest info: error — typically invalid page checksums)',
    '✖ posledná':
        '✖ last',
    'Žiadna stanza nezodpovedá filtru.':
        'No stanza matches the filter.',
    'Stanza nemá žiaden plán zálohovania':
        'The stanza has no backup schedule',
    'BEZ PLÁNU':
        'NO SCHEDULE',
    "Najnovšia záloha[[ details.last_backup_type ? ' (' + details.last_backup_type.toUpperCase() + ')' : '' ]] dobehla s chybami (typicky neplatné checksumy stránok v DB). Dole vidíš poslednú zálohu <strong>bez chýb</strong>.":
        "The latest backup[[ details.last_backup_type ? ' (' + details.last_backup_type.toUpperCase() + ')' : '' ]] finished with errors (typically invalid page checksums in the DB). Below is the last backup <strong>without errors</strong>.",
    'Posledná úspešná záloha':
        'Last successful backup',
    '⚡ Prebieha zálohovanie':
        '⚡ Backup in progress',
    'Pridať default plány (FULL/DIFF/INCR) s nekolidujúcimi minútami':
        'Add default schedules (FULL/DIFF/INCR) at minutes that do not collide',
    '🪄 Auto-naplánovať':
        '🪄 Auto-schedule',
    'Prejsť na detail →':
        'Go to details →',
    'Žiadne stanzy.':
        'No stanzas.',
    '📦 Detail zálohy — [[ backupDetail.label ]]':
        '📦 Backup details — [[ backupDetail.label ]]',
    'pgBackRest verzia':
        'pgBackRest version',
    'Šifrovanie':
        'Encryption',
    'Veľkosť (delta)':
        'Size (delta)',
    'Veľkosť (repo delta)':
        'Size (repo delta)',
    'Celková veľkosť':
        'Total size',
    'Kompresia / Úspora':
        'Compression / Savings',
    '([[ backupDetail.compression.saved_pct ]]% úspora)':
        '([[ backupDetail.compression.saved_pct ]]% saved)',
    'PostgreSQL verzia':
        'PostgreSQL version',
    'Prior (nadradená záloha)':
        'Prior (parent backup)',
    'Referencie (zálohy potrebné pre restore)':
        'References (backups needed for a restore)',
    'Databázy v zálohe':
        'Databases in the backup',
    'Chyby v zálohe':
        'Errors in the backup',
    'Záloha dobehla, ale pgBackRest v nej našiel chyby — typicky neplatné checksumy stránok (poškodené dáta v DB). Od pgBackRest 2.60 restore takej zálohy predvolene skončí chybou (<code>checksum-page-error</code>).':
        'The backup finished, but pgBackRest found errors in it — typically invalid page checksums (corrupted data in the DB). Since pgBackRest 2.60, restoring such a backup ends with an error by default (<code>checksum-page-error</code>).',
    '🛠 Údržba — [[ selectedStanza ]]':
        '🛠 Maintenance — [[ selectedStanza ]]',
    'Zavrieť':
        'Close',
    'Kým trvá, plánované zálohy a verify tejto stanzy sa nespúšťajú, v prehľade sa nepočíta medzi problémy a Zabbix triggery stanzy mlčia. Po termíne sa údržba ukončí sama.':
        'While it lasts, scheduled backups and verify for this stanza are not started, it is not counted among problems in the overview, and its Zabbix triggers are muted. Maintenance ends by itself when the time is up.',
    '2 hodiny':
        '2 hours',
    '8 hodín':
        '8 hours',
    '1 deň':
        '1 day',
    '3 dni':
        '3 days',
    '7 dní':
        '7 days',
    '30 dní (maximum)':
        '30 days (maximum)',
    'Dôvod':
        'Reason',
    'napr. migrácia DB na nový server':
        'e.g. DB migration to a new server',
    'Zrušiť':
        'Cancel',
    'Plánovač - pgBackRest':
        'Scheduler - pgBackRest',
    'Pridať nový plán':
        'Add a new schedule',
    '-- vyber stanzu --':
        '-- select a stanza --',
    'Typ zálohy':
        'Backup type',
    'Šablóny':
        'Templates',
    'platný':
        'valid',
    'neplatný':
        'invalid',
    'Pridať plán':
        'Add schedule',
    'Aktívne plány':
        'Active schedules',
    'Žiadne aktívne plány':
        'No active schedules',
    'Nasledujúci beh':
        'Next run',
    'Akcia':
        'Action',
    'Automatický plán — pri každom štarte sa vygeneruje znova. Zmeníš ho tak, že pre stanzu pridáš vlastný plán toho typu.':
        'Automatic schedule — generated again on every start. To change it, add your own schedule of that type for the stanza.',
    'Zmazať':
        'Delete',
    'Pridaj vlastný plán tohto typu — automatický sa pri ďalšom štarte už nevytvorí.':
        'Add your own schedule of this type — the automatic one will not be created on the next start.',
    'automatický':
        'automatic',
    'auto-refresh každých [[ refreshSec ]]s · posledné: [[ lastUpdate ]]':
        'auto-refresh every [[ refreshSec ]]s · last: [[ lastUpdate ]]',
    'Pamäť':
        'Memory',
    "dostupné: [[ memory.available_mb || '—' ]] MB":
        "available: [[ memory.available_mb || '—' ]] MB",
    'voľné: [[ disk.free ]] GB':
        'free: [[ disk.free ]] GB',
    '<code>[[ spool.path ]]</code> neexistuje':
        '<code>[[ spool.path ]]</code> does not exist',
    '(archive-async=y zrejme nie je zapnutý)':
        '(archive-async=y is probably not enabled)',
    '[[ spool.file_count ]] súborov · <code>[[ spool.path ]]</code>':
        '[[ spool.file_count ]] files · <code>[[ spool.path ]]</code>',
    '⚠ spool sa kopí — archive-push zaostáva':
        '⚠ the spool is filling up — archive-push is lagging',
    'Bežiace zálohy (z repo)':
        'Running backups (from the repo)',
    'Žiadne aktuálne bežiace zálohy.':
        'No backups are running.',
    'beží [[ fmtElapsed(b.age_s) ]] · [[ b.file_count ]] súborov':
        'running for [[ fmtElapsed(b.age_s) ]] · [[ b.file_count ]] files',
    'Detekcia podľa adresára v <code>repo/backup/&lt;stanza&gt;/</code> bez <code>backup.manifest</code> — vidí aj zálohy spustené mimo dashboardu (cron, CLI).':
        'Detected from a directory in <code>repo/backup/&lt;stanza&gt;/</code> without <code>backup.manifest</code> — this also shows backups started outside the dashboard (cron, CLI).',
    'Aktívne pgBackRest procesy':
        'Active pgBackRest processes',
    'Žiadne aktívne procesy.':
        'No active processes.',
    'Beží':
        'Running',
    'Príkaz':
        'Command',
    'Čas posledného archivovaného WAL segmentu (súbor v repozitári). Ak rastie, archive-push zaostáva alebo zlyháva — alebo je DB nečinná (neprodukčné stanzy bez zápisov WAL negenerujú).':
        'Time of the last archived WAL segment (a file in the repository). If it keeps growing, archive-push is lagging or failing — or the DB is idle (non-production stanzas without writes generate no WAL).',
    'Posledný push':
        'Last push',
    'Vek':
        'Age',
    'WAL súbor v repozitári sa nenašiel — čas je z pozorovania od štartu dashboardu':
        'The WAL file was not found in the repository — the time is what the dashboard has observed since it started',
    'odhad':
        'estimate',
    'neznámy':
        'unknown',
    'zaostáva':
        'lagging',
    'Neprodukčná DB — dlhá pauza môže byť len nečinnosť':
        'Non-production DB — a long pause may simply be inactivity',
    'bez nového WAL':
        'no new WAL',
    'kritické':
        'critical',
    '🔬 Automatické Verify Plány':
        '🔬 Automatic verify schedules',
    'Automatický verify je vypnutý (<code>AUTO_PLANS=0</code>) — spusti ho tlačidlom Verify.':
        'Automatic verify is off (<code>AUTO_PLANS=0</code>) — start it with the Verify button.',
    'Vypnuté. Zapneš ich nastavením <code>AUTO_PLANS=1</code> a reštartom služby.':
        'Off. Turn them on with <code>AUTO_PLANS=1</code> and a service restart.',
    'Automaticky vytvorené verify joby — každú nedeľu, rozložené po hodinách.':
        'Automatically created verify jobs — every Sunday, spread across the hours.',
    'Plán':
        'Schedule',
    'Žiadne verify joby.':
        'No verify jobs.',
    '📋 SLA report zálohovania':
        '📋 Backup SLA report',
    'obdobie [[ report.from ]] – [[ report.to ]] · vygenerované [[ pbr.ts(report.generated_at) ]]':
        'period [[ report.from ]] – [[ report.to ]] · generated [[ pbr.ts(report.generated_at) ]]',
    'Obdobie':
        'Period',
    '🖨 Tlač / PDF':
        '🖨 Print / PDF',
    'Stanzy vyhovujú':
        'Stanzas passing',
    'Nevyhovujú':
        'Failing',
    '+ [[ report.summary.nodata ]] bez záloh':
        '+ [[ report.summary.nodata ]] without backups',
    'Zlyhané behy záloh':
        'Failed backup runs',
    'Verify s chybou':
        'Verify errors',
    'Výsledok':
        'Result',
    '% dní s aspoň jednou úspešnou zálohou (bez dneška)':
        '% of days with at least one successful backup (excluding today)',
    'Pokrytie dní':
        'Days covered',
    'najdlhší čas bez úspešnej zálohy v období (aj po teraz) / limit z plánu':
        'longest time without a successful backup in the period (up to now) / limit from the schedule',
    'Najdlhšia medzera':
        'Longest gap',
    'Zálohy':
        'Backups',
    'Zlyhané behy':
        'Failed runs',
    'Verify v období':
        'Verify in the period',
    'Posledný verify':
        'Last verify',
    'zobraziť zlyhané behy a log':
        'show failed runs and the log',
    'nikdy':
        'never',
    '… a ďalšie ([[ r.failed_runs ]] spolu) —':
        '… and more ([[ r.failed_runs ]] in total) —',
    'všetky s logom':
        'all, with the log',
    '<strong>Vyhovuje</strong> = najdlhšia medzera medzi úspešnými zálohami neprekročila limit plánu (2× interval + 30 min, rovnako ako štítok ZASTARANÁ) a žiadny verify v období nezlyhal. Pokrytie sa počíta od najstaršej zálohy, ktorú repozitár ešte drží (staršie zmazala retencia). Zlyhané behy a výsledky verify sú v audite.':
        '<strong>Pass</strong> = the longest gap between successful backups did not exceed the schedule limit (2× interval + 30 min, the same as the STALE label) and no verify failed in the period. Coverage is counted from the oldest backup the repository still holds (older ones were removed by retention). Failed runs and verify results are in the audit log.',
    "Stanzy mimo pgbackrest.conf: [[ report.summary.not_in_conf.join(', ') ]].":
        "Stanzas not in pgbackrest.conf: [[ report.summary.not_in_conf.join(', ') ]].",
    'Audit log — kto, kedy a čo urobil (ľudia aj plánovač)':
        'Audit log — who did what and when (people and the scheduler)',
    'Hľadať':
        'Search',
    'Kto':
        'Who',
    'všetci':
        'all',
    'ľudia':
        'people',
    'systém':
        'system',
    'všetky':
        'all',
    'Používateľ':
        'User',
    '30 dní':
        '30 days',
    'všetko':
        'everything',
    'Obnoviť':
        'Refresh',
    'Žiadne záznamy pre zvolený filter.':
        'No records for the selected filter.',
    'Čas':
        'Time',
    'Podrobnosti':
        'Details',
    'IP klienta':
        'Client IP',
    'akcia plánovača (nie používateľa)':
        'scheduler action (not a user)',
    '⚙ systém':
        '⚙ system',
    'účet z Active Directory':
        'Active Directory account',
    'lokálny núdzový účet použitý pri zapnutom AD prihlásení':
        'local emergency account used while AD sign-in is enabled',
    'lokálny účet (AD prihlásenie vypnuté)':
        'local account (AD sign-in disabled)',
    'LOKÁLNY':
        'LOCAL',
    '← Novšie':
        '← Newer',
    'Staršie →':
        'Older →',
    'Záznamy sú v <code>data/audit.jsonl</code> (rotácia podľa veľkosti) a súčasne v journale služby (<code>journalctl -u pgbrdashboard | grep AUDIT</code>).':
        'Records are stored in <code>data/audit.jsonl</code> (rotated by size) and also in the service journal (<code>journalctl -u pgbrdashboard | grep AUDIT</code>).',
}

# hlášky servera: odpovede /api/*, dôvody v audite, hlavička CSV; {premenná} = ľubovoľný text
SERVER = {
    'Autentifikácia nie je nakonfigurovaná na serveri':
        'Authentication is not configured on the server',
    'Autentifikácia nie je nakonfigurovaná na serveri.':
        'Authentication is not configured on the server.',
    'Autentifikácia nie je nakonfigurovaná na serveri (chyba LDAP konfigurácia aj hash hesla).':
        'Authentication is not configured on the server (both the LDAP configuration and the password hash are missing).',
    'Prihlásenie je potrebné':
        'Sign-in is required',
    'Prístup bol ukončený — účet v AD je vypnutý, zamknutý alebo nemá oprávnenie.':
        'Access was ended — the AD account is disabled, locked or has no permission.',
    'Prihlásenie cez Microsoft vypršalo alebo bolo prerušené — skús to znova.':
        'Microsoft sign-in expired or was interrupted — try again.',
    'Microsoft prihlásenie nepovolil alebo bolo zrušené.':
        'Microsoft did not allow the sign-in or it was cancelled.',
    'Prihlásenie cez Microsoft sa nepodarilo overiť — podrobnosti sú v logu servera.':
        'Microsoft sign-in could not be verified — see the server log for details.',
    'Prihlásenie cez Microsoft je teraz nedostupné — použi meno a heslo.':
        'Microsoft sign-in is unavailable right now — use your username and password.',
    'Účet nemá prístup do dashboardu.':
        'This account has no access to the dashboard.',
    'Active Directory je nedostupné — skús neskôr (alebo núdzový lokálny účet).':
        'Active Directory is unavailable — try again later (or use the local emergency account).',
    'Nesprávne meno alebo heslo, alebo účet nemá prístup.':
        'Wrong username or password, or the account has no access.',
    'Nesprávne meno alebo heslo.':
        'Wrong username or password.',
    'Príliš veľa neúspešných pokusov o prihlásenie — skús to znova o minútu.':
        'Too many failed sign-in attempts — try again in a minute.',
    'Príliš veľa požiadaviek — skús to znova o minútu.':
        'Too many requests — try again in a minute.',
    'Príliš veľa požiadaviek — počkaj chvíľu':
        'Too many requests — wait a moment',
    'cross-origin request odmietnutý':
        'cross-origin request rejected',
    'AD nedostupné':
        'AD unavailable',
    'účet v AD vypnutý, zamknutý alebo mimo skupiny':
        'AD account disabled, locked or not in the group',
    'servisný účet sa nevie prihlásiť (heslo? zamknutý/vypnutý? expirované heslo?)':
        'the service account cannot sign in (password? locked/disabled? expired password?)',
    'strop záznamov 429 dosiahnutý — ďalšie len v journale':
        '429 record limit reached — further ones only in the journal',
    'Beh trval príliš dlho a dashboard ho po limite ukončil.':
        'The run took too long and the dashboard stopped it at the limit.',
    'Pozri log stanzy, na čom stál (veľká DB, pomalý disk alebo sieť).':
        'Check the stanza log to see where it was stuck (large DB, slow disk or network).',
    'Backup server sa nevedel spojiť s DB serverom (SSH).':
        'The backup server could not connect to the DB server (SSH).',
    'Beží DB server? Funguje SSH ako pgbackrest z backup servera (kľúč, host key, firewall)?':
        'Is the DB server running? Does SSH as pgbackrest work from the backup server (key, host key, firewall)?',
    'Stanzu práve zamykal iný beh pgbackrest (iná záloha, verify alebo expire), preto sa tento beh vôbec nespustil.':
        'The stanza was locked by another pgbackrest run (another backup, verify or expire), so this run did not start at all.',
    'Zvyčajne kolízia dvoch plánov v tej istej chvíli — dáta pokryl beh, ktorý bežal. Ak sa to opakuje, skontroluj časy v Plánovači.':
        'Usually two schedules colliding at the same moment — the data is covered by the run that was in progress. If it keeps happening, check the times in the Scheduler.',
    'pgbackrest sa nepripojil k PostgreSQL na DB serveri.':
        'pgbackrest could not connect to PostgreSQL on the DB server.',
    'Beží PostgreSQL? Sedí pg1-path, port a práva používateľa v pgbackrest.conf?':
        "Is PostgreSQL running? Are pg1-path, the port and the user's permissions correct in pgbackrest.conf?",
    'PostgreSQL neposlal WAL do archívu v časovom limite (archive-push).':
        'PostgreSQL did not send WAL to the archive within the time limit (archive-push).',
    'Na DB serveri skontroluj archive_command a log archive-push.':
        'On the DB server, check archive_command and the archive-push log.',
    'Verify našiel problém v zálohách alebo vo WAL archíve.':
        'Verify found a problem in the backups or the WAL archive.',
    'Pozri verify log stanzy (Logy → verify) — ktoré súbory sú poškodené alebo chýbajú.':
        "Check the stanza's verify log (Logs → verify) to see which files are corrupted or missing.",
    'Presné znenie je v riadku ERROR z logu stanzy.':
        'The exact message is in the ERROR line of the stanza log.',
    '{cause} pgbackrest hlási: {msg}':
        '{cause} pgbackrest reports: {msg}',
    '{what} sa nespustila: {reason}.':
        '{what} was not started: {reason}.',
    'Záloha':
        'Backup',
    'záloha':
        'backup',
    'ZÁLOHA':
        'BACKUP',
    'dôvod nie je zaznamenaný':
        'no reason recorded',
    'Plánovač to niekoľkokrát skúšal a vzdal — pozri, čo stanzu v tom čase blokovalo.':
        'The scheduler tried several times and gave up — check what was blocking the stanza at that time.',
    'pgbackrest skončil chybou (kód {rc}).':
        'pgbackrest ended with an error (code {rc}).',
    'Beh skončil chybou.':
        'The run ended with an error.',
    'neplatný názov stanzy':
        'invalid stanza name',
    'neplatný typ úlohy: {type}':
        'invalid job type: {type}',
    'neplatný typ: {type}':
        'invalid type: {type}',
    'neplatný label':
        'invalid label',
    'neplatný čas':
        'invalid time',
    'neplatný cron výraz: {error}':
        'invalid cron expression: {error}',
    'cron musí mať presne 5 častí':
        'cron must have exactly 5 parts',
    'krok musí byť >= 1':
        'the step must be >= 1',
    'neplatný deň v týždni: {day}':
        'invalid day of the week: {day}',
    'neplatný rozsah dní: {range}':
        'invalid day range: {range}',
    'očakávam JSON objekt':
        'expected a JSON object',
    'verify beží automaticky raz týždenne (nedeľa) a nedá sa plánovať':
        'verify runs automatically once a week (Sunday) and cannot be scheduled',
    "stanza '{stanza}' v pgBackRest neexistuje":
        "stanza '{stanza}' does not exist in pgBackRest",
    'stanza nie je v údržbe':
        'the stanza is not in maintenance',
    'stanza nie je v pgbackrest info':
        'the stanza is not in pgbackrest info',
    'Stanza nie je v pgbackrest info':
        'The stanza is not in pgbackrest info',
    'stanza nenájdená':
        'stanza not found',
    'záloha nenájdená':
        'backup not found',
    'pgBackRest info nedostupný':
        'pgBackRest info unavailable',
    'pgBackRest info nedostupný — nemažeme aby sme náhodou nezmazali platné plány':
        'pgBackRest info unavailable — nothing was deleted, so that valid schedules are not removed by accident',
    'pgBackRest info zlyhalo':
        'pgBackRest info failed',
    'pgbackrest info zlyhalo':
        'pgbackrest info failed',
    'neočakávaný formát pgBackRest info':
        'unexpected pgBackRest info format',
    'Interná chyba servera':
        'Internal server error',
    'koniec údržby musí byť v budúcnosti':
        'the end of maintenance must be in the future',
    'údržba najviac na {days} dní':
        'maintenance can last {days} days at most',
    'chýba stanza alebo type':
        'stanza or type is missing',
    'poznámka: najviac {n} znakov, bez riadkov a riadiacich znakov':
        'note: {n} characters at most, without line breaks or control characters',
    'Pre túto stanzu už beží iný pgBackRest proces.':
        'Another pgBackRest process is already running for this stanza.',
    'Pre túto stanzu už beží iný pgBackRest proces (zrejme naplánovaný verify alebo záloha).':
        'Another pgBackRest process is already running for this stanza (probably a scheduled verify or backup).',
    'Pre túto stanzu už beží pgBackRest proces alebo čaká verify.':
        'A pgBackRest process is already running or a verify is waiting for this stanza.',
    'Pre stanzu práve beží pgBackRest proces — skús o chvíľu.':
        'A pgBackRest process is running for this stanza — try again shortly.',
    'Záloha pre túto stanzu už čaká na spustenie.':
        'A backup of this stanza is already waiting to start.',
    'Verify pre túto stanzu už beží.':
        'Verify is already running for this stanza.',
    'Verify pre "{stanza}" spustený na pozadí…':
        'Verify for "{stanza}" started in the background…',
    'Verify pre "{stanza}" odoslaný plánovaču…':
        'Verify for "{stanza}" sent to the scheduler…',
    'Verify sa nespustil — pozri log plánovača.':
        'Verify did not start — check the scheduler log.',
    'Verify dokončený (kód {rc}).':
        'Verify finished (code {rc}).',
    'Nepodarilo sa spustiť verify.':
        'Could not start verify.',
    'Nepodarilo sa spustiť check.':
        'Could not start check.',
    'Check prebehol úspešne.':
        'Check completed successfully.',
    'Check zlyhal (kód {rc}), žiadny výstup.':
        'Check failed (code {rc}), no output.',
    'ERROR (kód {rc})':
        'ERROR (code {rc})',
    'Timeout po 60s':
        'Timed out after 60s',
    'retention_full musí byť 1–50':
        'retention_full must be 1–50',
    'limit/offset/days musia byť čísla':
        'limit/offset/days must be numbers',
    'pgbackrest skončil kódom {rc}':
        'pgbackrest exited with code {rc}',
    'expire --dry-run nedobehol do {n} s':
        'expire --dry-run did not finish within {n} s',
    'pgbackrest sa nedá spustiť: {error}':
        'pgbackrest cannot be started: {error}',
    'pgbackrest check trval viac ako {n}s':
        'pgbackrest check took longer than {n}s',
    'Chýba parameter target':
        'The target parameter is missing',
    'pgbackrest info neuvádza WAL archív':
        'pgbackrest info does not list a WAL archive',
    'v {dir} nie sú WAL segmenty (iný repozitár / repo2?)':
        'there are no WAL segments in {dir} (another repository / repo2?)',
    'Neplatný alebo chýbajúci cieľový čas.':
        'Invalid or missing target time.',
    'Archív nie je dostupný.':
        'The archive is not available.',
    'Žiadna záloha nemá súvislý rad WAL segmentov až po súčasnosť.':
        'No backup has a continuous series of WAL segments up to the present.',
    'Zvolený čas ({target}) je pred najstarším možným bodom obnovy ({from}).':
        'The selected time ({target}) is before the earliest possible recovery point ({from}).',
    'Zvolený čas ({target}) je novší ako posledný archivovaný WAL segment ({to}).':
        'The selected time ({target}) is newer than the last archived WAL segment ({to}).',
    'Zvolený čas ({target}) spadá do diery vo WAL archíve ({n} chýbajúcich segmentov medzi {after} a {before}).':
        'The selected time ({target}) falls into a gap in the WAL archive ({n} missing segments between {after} and {before}).',
    'Pre čas {target} neexistuje žiadna predchádzajúca záloha.':
        'There is no earlier backup for the time {target}.',
    'Medzi základnou zálohou ({label}) a cieľovým časom je diera vo WAL ({n} chýbajúcich segmentov).':
        'There is a WAL gap between the base backup ({label}) and the target time ({n} missing segments).',
    'zapísala {size}, bežne {usual} ({ratio}×) — veľký import alebo rast tabuľky?':
        'wrote {size}, usually {usual} ({ratio}×) — a large import or table growth?',
    'databáza má {size}, bežne {usual} — zmazané dáta alebo iná DB?':
        'the database is {size}, usually {usual} — deleted data or a different DB?',
    'trvala {time}, bežne {usual} ({ratio}×) — pomalý disk, sieť alebo záťaž DB?':
        'took {time}, usually {usual} ({ratio}×) — slow disk, network or DB load?',
    'nebeží ({age} s bez heartbeatu)':
        'not running ({age} s without a heartbeat)',
    'nebeží':
        'not running',
    'stará ({age} h)':
        'old ({age} h)',
    'kontrola nebeží':
        'check is not running',
    'chyba':
        'error',
    'Zastavené':
        'Stopped',
    'Nenastavené':
        'Not set',
    'čaká na plánovač':
        'waiting for the scheduler',
    'každú nedeľu o {time}':
        'every Sunday at {time}',
    '{reason}, vzdané po {n} pokusoch':
        '{reason}, gave up after {n} attempts',
    'limit {n} súbežných záloh':
        'limit of {n} concurrent backups',
    'stále beží {what}':
        '{what} is still running',
    'už beží iná záloha':
        'another backup is already running',
    'beží iný pgbackrest proces':
        'another pgbackrest process is running',
    'beží {what}':
        '{what} is running',
    'stanzu držal iný pgbackrest proces [050]':
        'the stanza was held by another pgbackrest process [050]',
    'údržba do {until}':
        'maintenance until {until}',
    'už beží {n} verify naraz':
        '{n} verify runs are already in progress',
    '2 h bez voľného slotu':
        '2 h without a free slot',
    'nepodarilo sa spustiť: {error}':
        'could not start: {error}',
    'timeout po 30 min':
        'timed out after 30 min',
    'Pre verify logy je potrebné zadať stanzu':
        'A stanza is required for verify logs',
    'Verify pre túto stanzu ešte nikdy nebežal.':
        'Verify has never run for this stanza.',
    'Súbor neexistuje: {path}':
        'The file does not exist: {path}',
    'Chyba: {error}':
        'Error: {error}',
    'stanza':
        'stanza',
    'prostredie':
        'environment',
    'výsledok':
        'result',
    'pokrytie dní %':
        'days covered %',
    'počítaných dní':
        'days counted',
    'najdlhšia medzera (h)':
        'longest gap (h)',
    'limit (h)':
        'limit (h)',
    'úspešných záloh':
        'successful backups',
    'zlyhaných behov':
        'failed runs',
    'záloh s chybou':
        'backups with errors',
    'verify OK':
        'verify OK',
    'verify chyba':
        'verify errors',
    'posledný verify':
        'last verify',
    'v údržbe':
        'in maintenance',
    'príčiny zlyhaní':
        'failure causes',
}
