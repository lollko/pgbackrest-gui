const { createApp } = pbr;
// /stanza/<meno> otvorí rovno detail (šablóna dá meno do data-stanza)
const INITIAL_STANZA = document.getElementById('pbr-initial')?.dataset.stanza || '';
const STANZA_URL = name => '/stanza/' + encodeURIComponent(name);
const SLOW_REFRESH_MS = 5 * 60 * 1000;     // heatmapa + kapacita (menia sa pomaly)

createApp({
    delimiters: ['[[', ']]'],
    // heatmapa a kapacita repozitára: index-overview.js
    mixins: [window.pbrOverviewMixin],
    data() {
        return {
            stanzas: [], metrics: { stanzas: {} }, metricsLoaded: false,
            selectedStanza: null, logLines: [], logTotal: 0,
            backupStatus: {}, storage: null, health: {}, logFilter: '', backupDetail: {}, autoScroll: true, stanzaIps: {}, stanzaEnvs: {}, logType: 'backup',
            backupTypeFilter: 'all', backupPage: 1, backupPageSize: 50,
            checkResult: '', loadError: '', orphans: [], backupNotice: '', retention: null,
            sidebarFilter: '', overviewFilter: '', overviewState: 'all', viewMode: null,
            schedules: [],
            paused: false,
            pbr: window.pbr,                                // formátovanie v šablóne (pbr.duration…)
            recovery: null,                                 // okno obnovy (PITR) otvorenej stanzy
            pitrTarget: '', pitrAction: 'pause', pitrDelta: true, pitrCalc: null, pitrLoading: false, pitrCopied: false,
            failures: null,                                 // zlyhané behy z auditu (História → Chyby)
            expirePreview: null, expireRetention: null, expireLoading: false,   // náhľad expire (--dry-run)
            maintForm: { hours: 8, reason: '' },            // modal Údržba
        }
    },
    watch: {
        // Návrat na Prehľad: canvas sa vytvorí nanovo (v-if), grafy treba
        // vykresliť hneď — predtým ostal prázdny až do najbližšieho refreshu.
        selectedStanza(v) {
            if (!v) this.$nextTick(() => { this.renderOverviewChart(); this.renderCapacityChart(); });
        },
        backupTypeFilter() { this.$nextTick(() => this.renderChart()); },
    },
    computed: {
        schedulerAge() {
            return window.pbr.duration((this.metrics.scheduler || {}).heartbeat_age_s);
        },
        // zoznam stanz v bočnom paneli s filtrom podľa mena alebo IP
        filteredStanzas() {
            const f = this.sidebarFilter.trim().toLowerCase();
            if (!f) return this.stanzas;
            return this.stanzas.filter(s => s.name.toLowerCase().includes(f)
                || (this.stanzaIps[s.name] || '').includes(f));
        },
        // Prehľad: problémy navrchu (chyba > zastaraná > zlyhal posledný
        // pokus > OK), v rámci stavu najstaršia záloha prvá; filter podľa textu a stavu
        overviewList() {
            const f = this.overviewFilter.trim().toLowerCase();
            const rank = d => (d.status !== 'OK' ? 0 : d.stale ? 1 : d.last_backup_failed ? 2
                               : (d.version_check && !d.version_check.ok) ? 2 : 3);
            const test = this.stateFilters[this.overviewState].test;
            return Object.entries(this.metrics.stanzas || {})
                .filter(([n]) => !f || n.toLowerCase().includes(f) || (this.stanzaEnvs[n] || '').includes(f))
                .filter(([n, d]) => test(d, n))
                .sort(([na, a], [nb, b]) => rank(a) - rank(b)
                    || (a.last_success_timestamp || 0) - (b.last_success_timestamp || 0)   // najstaršia navrch
                    || na.localeCompare(nb));
        },
        // rýchle filtre nad prehľadom (štítok, test, počet)
        stateFilters() {
            const bs = this.backupStatus;
            // stanza v údržbe sa nepočíta medzi problémy (zálohy sa vtedy zámerne nespúšťajú)
            const live = d => !d.maintenance;
            const defs = {
                all:      { label: pbr.t('Všetky'), test: () => true },
                problems: { label: pbr.t('Problémy'), cls: 'bg-danger', test: d => live(d) && this.hasProblem(d) },
                error:    { label: 'ERROR', cls: 'bg-danger', test: d => live(d) && d.status !== 'OK' },
                stale:    { label: pbr.t('ZASTARANÁ'), cls: 'bg-warning text-dark', test: d => d.status === 'OK' && d.stale },
                failed:   { label: pbr.t('Zlyhala posledná'), cls: 'bg-danger', test: d => live(d) && d.last_backup_failed },
                noplan:   { label: pbr.t('Bez plánu'), cls: 'bg-warning text-dark', test: d => !d.has_schedule },
                running:  { label: pbr.t('Beží'), cls: 'bg-info text-dark', test: (d, n) => !!(bs[n] && (bs[n].running || bs[n].verify_running)) },
                maintenance: { label: pbr.t('Údržba'), cls: 'bg-secondary', test: d => !!d.maintenance },
            };
            const all = Object.entries(this.metrics.stanzas || {});
            for (const def of Object.values(defs)) def.count = all.filter(([n, d]) => def.test(d, n)).length;
            return defs;
        },
        problemCount() { return this.stateFilters.problems.count; },
        kpiOkCount() {
            return Object.values(this.metrics.stanzas || {}).filter(d => d.status === 'OK' && !d.stale).length;
        },
        kpiStaleCount() {
            return (this.stateFilters && this.stateFilters.stale) ? this.stateFilters.stale.count : 0;
        },
        kpiErrorCount() {
            return (this.stateFilters && this.stateFilters.error) ? this.stateFilters.error.count : 0;
        },
        runningEntries() {
            const bs = this.backupStatus || {};
            return Object.entries(bs).filter(([, s]) => s && (s.running || s.verify_running));
        },
        kpiRunningCount() {
            return this.runningEntries.length;
        },
        kpiRunningNames() {
            return this.runningEntries.map(([name, s]) => {
                const type = s.verify_running ? 'verify' : (s.type || 'backup');
                return `${name} (${type})`;
            }).join(', ');
        },
        kpiNextJob() {
            let best = null;
            for (const [stanza, m] of Object.entries(this.metrics.stanzas || {})) {
                if (!m || !m.next_run_ts) continue;
                if (!best || m.next_run_ts < best.ts) {
                    best = { stanza, type: m.next_type, next_run: m.next_run, ts: m.next_run_ts };
                }
            }
            if (best) return best;
            if (Array.isArray(this.schedules)) {
                for (const s of this.schedules) {
                    if (!s.next_run_ts) continue;
                    if (!best || s.next_run_ts < best.ts) {
                        best = { stanza: s.stanza, type: s.type, next_run: s.next_run_str || s.next_run, ts: s.next_run_ts };
                    }
                }
            }
            return best;
        },
        currentMaintenance() { return this.currentMetrics ? this.currentMetrics.maintenance : null; },
        // pás okna obnovy: pozície (v %) úsekov WAL, dier a záloh medzi najstarším bodom a teraz
        recoveryBar() {
            const r = this.recovery;
            if (!r || !r.available) return null;
            const now = Date.now() / 1000;
            const starts = [...r.runs.map(x => x.from_ts), ...r.backups.map(b => b.stop)].filter(Boolean);
            const t0 = Math.min(...starts), span = Math.max(1, now - t0);
            const pos = ts => Math.min(100, Math.max(0, (ts - t0) / span * 100));
            return {
                t0, now,
                runs: r.runs.filter(x => x.from_ts && x.to_ts).map(x => ({ left: pos(x.from_ts), width: Math.max(0.4, pos(x.to_ts) - pos(x.from_ts)), x })),
                gaps: r.gaps.filter(g => g.from_ts && g.to_ts).map(g => ({ left: pos(g.from_ts), width: Math.max(0.6, pos(g.to_ts) - pos(g.from_ts)), g })),
                backups: r.backups.filter(b => b.stop).map(b => ({ left: pos(b.stop), b })),
                pitrLeft: r.pitr_from_ts ? pos(r.pitr_from_ts) : null,
                pitrWidth: r.pitr_from_ts && r.pitr_to_ts ? Math.max(0.4, pos(r.pitr_to_ts) - pos(r.pitr_from_ts)) : 0,
            };
        },
        pitrMarkerLeft() {
            if (!this.recoveryBar || !this.pitrTarget) return null;
            const ts = new Date(this.pitrTarget).getTime() / 1000;
            if (isNaN(ts)) return null;
            const bar = this.recoveryBar;
            const span = bar.now - bar.t0;
            if (span <= 0) return null;
            const pct = (ts - bar.t0) / span * 100;
            return (pct >= 0 && pct <= 100) ? pct : null;
        },
        // Karty sú čitateľné pre pár stanz; nad 12 default tabuľka (voľba sa pamätá)
        overviewView() {
            return this.viewMode || (Object.keys(this.metrics.stanzas || {}).length > 12 ? 'table' : 'cards');
        },
        currentStanza() { return this.stanzas.find(s => s.name === this.selectedStanza); },
        // náhľad expire bežnou rečou: koľko záloh ktorého typu, odkiaľ pokiaľ,
        // kam sa posunie najskorší bod obnovy (štítok YYYYMMDD-HHMMSS[F|_…D|_…I])
        expireSummary() {
            const p = this.expirePreview;
            if (!p || p.error || !p.expired.length) return null;
            const labels = p.expired.flatMap(e => e.labels);
            const gone = new Set(labels);
            const n = { F: 0, D: 0, I: 0 };
            for (const l of labels) n[l.slice(-1)] = (n[l.slice(-1)] || 0) + 1;
            const names = { F: 'full', D: 'diff', I: 'incr' };
            const day = l => { const m = l.split('_').pop().match(/^(\d{4})(\d{2})(\d{2})/); return m ? `${+m[3]}. ${+m[2]}. ${m[1]}` : l; };
            const sorted = [...labels].sort((a, b) => a.split('_').pop().localeCompare(b.split('_').pop()));
            const left = ((this.currentStanza || {}).backup || []).filter(b => !b.error && !gone.has(b.label));
            return {
                total: labels.length,
                counts: Object.entries(n).filter(([, c]) => c).map(([k, c]) => `${c} ${names[k]}`).join(', '),
                from: day(sorted[0]), to: day(sorted[sorted.length - 1]),
                newOldest: left.length ? Math.min(...left.map(b => b.timestamp.stop)) : null,
            };
        },
        currentMetrics() { return this.selectedStanza && this.metrics.stanzas ? this.metrics.stanzas[this.selectedStanza] : null; },
        // plány otvorenej stanzy v poradí FULL, DIFF, INCR
        currentSchedules() {
            const order = { full: 0, diff: 1, incr: 2 };
            return this.schedules.filter(s => s.stanza === this.selectedStanza)
                .sort((a, b) => (order[a.type] ?? 9) - (order[b.type] ?? 9));
        },
        // história záloh otvorenej stanzy podľa filtra typu, najnovšie hore
        filteredBackups() {
            if (!this.currentStanza) return [];
            const all = this.currentStanza.backup || [];
            let f = all;
            if (this.backupTypeFilter === 'error') {
                f = all.filter(b => b.error);
            } else if (this.backupTypeFilter !== 'all') {
                f = all.filter(b => b.type === this.backupTypeFilter);
            }
            // Najnovsie hore
            return [...f].sort((a, b) => b.timestamp.start - a.timestamp.start);
        },
        backupTotalPages() {
            return Math.max(1, Math.ceil(this.filteredBackups.length / this.backupPageSize));
        },
        paginatedBackups() {
            const start = (this.backupPage - 1) * this.backupPageSize;
            return this.filteredBackups.slice(start, start + this.backupPageSize);
        },
        isBackupRunning() {
            const bs = this.backupStatus[this.selectedStanza];
            return !!(bs && bs.running);
        },
        isVerifyRunning() {
            const bs = this.backupStatus[this.selectedStanza];
            return !!(bs && bs.verify_running);
        },
        verifyRunningAge() {
            const bs = this.backupStatus[this.selectedStanza];
            return (bs && bs.verify_age_s) ? pbr.duration(bs.verify_age_s) : null;
        },
        backupProgress() {
            const bs = this.backupStatus[this.selectedStanza];
            return (bs && bs.percent != null) ? bs.percent : 0;
        },
        // riadky logu podľa filtra (error / warn / ľubovoľný text)
        filteredLogLines() {
            if (!this.logFilter.trim()) return this.logLines;
            const f = this.logFilter.toLowerCase();
            if (f === 'error') return this.logLines.filter(l => /ERROR|FATAL/i.test(l));
            if (f === 'warn')  return this.logLines.filter(l => /WARN/i.test(l));
            return this.logLines.filter(l => l.toLowerCase().includes(f));
        },
        backupLastLine() {
            const bs = this.backupStatus[this.selectedStanza];
            return (bs && bs.last_line) ? bs.last_line : '';
        },
        isStalled() {
            const bs = this.backupStatus[this.selectedStanza];
            return bs && bs.stalled;
        },
        // posledný beh v logu skončil chybou (aborted / chyba pred kopírovaním)
        backupFailed() {
            const bs = this.backupStatus[this.selectedStanza];
            return (bs && bs.failed && !bs.running) ? bs : null;
        },
        backupEta() {
            const bs = this.backupStatus[this.selectedStanza];
            return (bs && bs.eta_s) ? pbr.duration(bs.eta_s) : null;
        },
        backupDone() {
            const bs = this.backupStatus[this.selectedStanza];
            return (bs && bs.done_mb) ? pbr.bytes(bs.done_mb * 1024 * 1024) : null;
        },
        expiredCount() {
            const e = this.retention && this.retention.last_expire;
            return e ? e.expired.reduce((n, x) => n + x.labels.length, 0) : 0;
        },
        // rýchlosť bežiacej zálohy v čitateľnej jednotke (KB/s, MB/s, GB/s)
        backupSpeed() {
            const bs = this.backupStatus[this.selectedStanza];
            if (!bs || !bs.speed_mb_s) return null;
            const mb = bs.speed_mb_s;
            if (mb >= 1000) return (mb / 1024).toFixed(1) + ' GB/s';
            if (mb >= 1) return mb.toFixed(1) + ' MB/s';
            return (mb * 1024).toFixed(0) + ' KB/s';
        }
    },
    methods: {
        calcDuration(start, stop) {
            return (start && stop) ? pbr.duration(stop - start) : "N/A";
        },
        formatTime(ts) { return pbr.ts(ts, pbr.t('Nikdy')); },
        // Stav karty/štítku: ERROR > zastaraná (OK, ale stará) > OK
        stanzaState(d) { return d.status !== 'OK' ? 'error' : (d.stale ? 'stale' : 'ok'); },
        stateBg(d) { return { ok: 'bg-success', stale: 'bg-warning', error: 'bg-danger' }[this.stanzaState(d)]; },
        stateText(d) { return { ok: 'text-success', stale: 'text-warning', error: 'text-danger' }[this.stanzaState(d)]; },
        stateLabel(d) { return this.stanzaState(d) === 'stale' ? pbr.t('ZASTARANÁ') : d.status.toUpperCase(); },
        // vysvetlenie štítku ZASTARANÁ (vek zálohy vs. interval plánu)
        staleTitle(d) {
            if (!d.stale) return '';
            return pbr.t('Posledná úspešná záloha je stará {age} — plán ju očakáva každých {interval}. Skontroluj log a Plánovač.',
                { age: pbr.duration(Date.now() / 1000 - d.last_success_timestamp), interval: pbr.duration(d.expected_interval_s) });
        },
        timeAgo(ts) { return pbr.ago(ts); },
        hasProblem(d) {
            return d.status !== 'OK' || d.stale || d.last_backup_failed || (d.version_check && !d.version_check.ok);
        },
        // okno obnovy otvorenej stanzy (server ho drží v cache 10 min)
        async fetchRecovery() {
            const stanza = this.selectedStanza;
            const res = await pbr.api(`/api/recovery?stanza=${encodeURIComponent(stanza)}`);
            if (stanza === this.selectedStanza) {
                this.recovery = res.ok ? res.data : { available: false, reason: pbr.apiError(res) };
                if (this.recovery && this.recovery.available && !this.pitrTarget) {
                    const targetTs = this.recovery.pitr_to_ts ? Math.max(this.recovery.pitr_from_ts || 0, this.recovery.pitr_to_ts - 3600) : (Date.now() / 1000 - 3600);
                    this.setPitrTarget(targetTs);
                }
            }
        },
        formatDateTimeLocal(ts) {
            const pad = n => String(n).padStart(2, '0');
            const d = new Date(ts * 1000);
            return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
        },
        setPitrTarget(ts) {
            this.pitrTarget = this.formatDateTimeLocal(ts);
            this.evaluatePitr();
        },
        setPitrQuick(type) {
            const now = Math.floor(Date.now() / 1000);
            const r = this.recovery;
            if (type === '1h') this.setPitrTarget(now - 3600);
            else if (type === '4h') this.setPitrTarget(now - 4 * 3600);
            else if (type === '24h') this.setPitrTarget(now - 24 * 3600);
            else if (type === 'earliest' && r && r.pitr_from_ts) this.setPitrTarget(Math.ceil(r.pitr_from_ts));
            else if (type === 'latest' && r && r.pitr_to_ts) this.setPitrTarget(r.pitr_to_ts);
            else this.setPitrTarget(now);
        },
        onPitrBarClick(event) {
            const bar = this.recoveryBar;
            if (!bar) return;
            const rect = event.currentTarget.getBoundingClientRect();
            const pct = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
            const ts = Math.round(bar.t0 + pct * (bar.now - bar.t0));
            this.setPitrTarget(ts);
        },
        async evaluatePitr() {
            const stanza = this.selectedStanza;
            if (!stanza || !this.pitrTarget) return;
            this.pitrLoading = true;
            const params = new URLSearchParams({
                stanza,
                target: this.pitrTarget,
                action: this.pitrAction,
                delta: this.pitrDelta ? '1' : '0',
            });
            const res = await pbr.api(`/api/recovery/evaluate?${params}`);
            this.pitrLoading = false;
            if (stanza !== this.selectedStanza) return;
            this.pitrCalc = res.ok ? res.data : { valid: false, reason: pbr.apiError(res) };
        },
        async copyPitrCommand() {
            if (!this.pitrCalc || !this.pitrCalc.command) return;
            try {
                await navigator.clipboard.writeText(this.pitrCalc.command);
                this.pitrCopied = true;
                setTimeout(() => { this.pitrCopied = false; }, 2500);
            } catch (e) {
                console.error('Clipboard copy failed', e);
            }
        },
        // náhľad expire (pgbackrest expire --dry-run), voliteľne pri inej retention-full
        async loadExpirePreview() {
            const stanza = this.selectedStanza;
            this.expireLoading = true;
            const n = this.expireRetention ? `&retention_full=${this.expireRetention}` : '';
            const res = await pbr.api(`/api/expire-preview?stanza=${encodeURIComponent(stanza)}${n}`);
            this.expireLoading = false;
            if (stanza !== this.selectedStanza) return;
            this.expirePreview = res.ok ? res.data : { error: pbr.apiError(res), expired: [], archive: [] };
        },
        // zlyhané behy (audit + výťah z logu) — pgbackrest info ich neobsahuje
        async fetchFailures() {
            const stanza = this.selectedStanza;
            const res = await pbr.api(`/api/failures?stanza=${encodeURIComponent(stanza)}&days=30`);
            if (stanza === this.selectedStanza) this.failures = res.ok ? res.data.runs : [];
        },
        failureLineCls(l) { return / (ERROR|FATAL):/.test(l) ? 'text-danger' : (/ WARN:/.test(l) ? 'text-warning' : ''); },
        // nezvyčajná záloha (anomaly_logic) — ⚠ v histórii
        anomalyOf(b) { return ((this.currentMetrics || {}).anomalies || {})[b.label] || null; },
        triggerLabel(t) { return { plan: pbr.t('podľa plánu'), catchup: pbr.t('dobehnutie po výpadku'), retry: pbr.t('opakovanie'), manual: pbr.t('manuálne') }[t] || t; },
        failureTitle(r) {
            const what = r.action.startsWith('verify.') ? 'VERIFY' : (r.type || '').toUpperCase();
            return `${what} ${r.action.endsWith('.skipped') ? pbr.t('nespustený') : pbr.t('zlyhal')}`;
        },
        // ---- režim údržby ----
        openMaintenance() {
            const m = this.currentMaintenance;
            this.maintForm = { hours: 8, reason: m ? m.reason : '' };
            bootstrap.Modal.getOrCreateInstance(document.getElementById('maintenanceModal')).show();
        },
        async startMaintenance() {
            const res = await pbr.api('/api/maintenance', { method: 'POST',
                body: { stanza: this.selectedStanza, hours: +this.maintForm.hours, reason: this.maintForm.reason } });
            if (!res.ok) { pbr.toast(pbr.t('Údržba sa nezapla: ') + pbr.apiError(res), 'error'); return; }
            bootstrap.Modal.getOrCreateInstance(document.getElementById('maintenanceModal')).hide();
            pbr.toast(pbr.t('{stanza} v údržbe do {until}.', { stanza: this.selectedStanza, until: pbr.ts(res.data.until) }), 'ok');
            this.load();
        },
        async stopMaintenance() {
            if (!confirm(pbr.t('Ukončiť údržbu stanzy {stanza}? Plánované zálohy sa znova spustia.', { stanza: this.selectedStanza }))) return;
            const res = await pbr.api(`/api/maintenance/${encodeURIComponent(this.selectedStanza)}`, { method: 'DELETE' });
            if (!res.ok) { pbr.toast(pbr.t('Chyba: ') + pbr.apiError(res), 'error'); return; }
            pbr.toast(pbr.t('Údržba ukončená.'), 'ok');
            this.load();
        },
        maintTitle(m) {
            return m ? pbr.t('V údržbe do {until}', { until: pbr.ts(m.until) }) + (m.reason ? ` — ${m.reason}` : '') + (m.by ? ` (${m.by})` : '') : '';
        },
        formatSize(b) { return pbr.bytes(b, 2); },
        // Všetko pre prehľad jedným volaním /api/dashboard — predtým
        // 5 samostatných požiadaviek každých 30 s. Pri chybe ostanú posledné
        // dáta a zobrazí sa banner (nie nekonečný spinner).
        async load() {
            this._countdownVal = 30;
            const res = await pbr.api('/api/dashboard');
            if (!res.ok) {
                this.loadError = pbr.t('Nepodarilo sa načítať dáta ({error}) — pgBackRest alebo dashboard je možno nedostupný.', { error: pbr.apiError(res) });
                this.metricsLoaded = true;
                return;
            }
            const d = res.data;
            if (Array.isArray(d.info)) this.stanzas = d.info;
            const m = d.metrics || {};
            this.metrics = m.stanzas ? m : { stanzas: {} };
            this.stanzaIps = m.stanza_ips || {};
            this.stanzaEnvs = m.stanza_envs || {};
            this.loadError = m.error ? (pbr.t('Načítanie metrík zlyhalo: ') + m.error)
                : (d.info === null ? pbr.t('pgBackRest info zlyhalo — zoznam záloh nie je aktuálny.') : '');
            this.metricsLoaded = true;
            this.storage = d.storage || null;
            this.health = d.health || {};
            this.orphans = Array.isArray(d.orphans) ? d.orphans : [];
            this.backupStatus = { ...this.backupStatus, ...(d.backup_status || {}) };

            if (this.selectedStanza) { this.renderChart(); this.fetchRetention(); }
            else this.$nextTick(() => this.renderOverviewChart());
            if (Date.now() - (this._slowAt || 0) > SLOW_REFRESH_MS) this.loadSlow();

            // ikona v tabe: stanzy v údržbe sa nepočítajú
            const live = Object.values(this.metrics.stanzas || {}).filter(s => !s.maintenance);
            const anyError = this.metrics.error || live.some(s => s.status !== 'OK');
            window.updateTitleBadge(anyError ? 'ERROR' : (live.some(s => s.stale) ? 'STALE' : 'OK'));
        },
        // heatmapa, kapacita a plány — každých 5 min (a pri zmene rozsahu)
        loadSlow() {
            this._slowAt = Date.now();
            this.loadTimeline(); this.loadCapacity(); this.fetchSchedules();
        },
        async fetchSchedules() {
            const res = await pbr.api('/api/schedules');
            if (res.ok && Array.isArray(res.data)) this.schedules = res.data;
        },
        // pridá default plány FULL/DIFF/INCR stanze bez plánu
        async autoSchedule(stanza) {
            if (!confirm(pbr.t('Pridať default plány (FULL/DIFF/INCR) pre stanzu "{stanza}"?', { stanza }))) return;
            const res = await pbr.api(`/api/schedules/auto/${encodeURIComponent(stanza)}`, { method: 'POST' });
            if (!res.ok) { pbr.toast(pbr.t('Chyba: ') + pbr.apiError(res), 'error'); return; }
            pbr.toast(pbr.t('Pridaných plánov: {n}.', { n: (res.data.added || []).length }), 'ok');
            this.load();
            this.fetchSchedules();
        },
        // zmaže plány pre stanzy, ktoré už v pgBackRest nie sú
        async cleanupOrphans() {
            if (!confirm(pbr.t('Odstrániť plány pre neexistujúce stanzy ({n})?', { n: this.orphans.length }))) return;
            const res = await pbr.api('/api/schedules/orphans/cleanup', { method: 'POST' });
            if (!res.ok) { pbr.toast(pbr.t('Chyba: ') + pbr.apiError(res), 'error'); return; }
            pbr.toast(pbr.t('Odstránených: {n}', { n: res.data.removed }), 'ok');
            this.load();
        },
        // otvorí modal s detailom zálohy (pgbackrest info --set)
        async showBackupDetail(label) {
            this.backupDetail = {};
            bootstrap.Modal.getOrCreateInstance(document.getElementById('backupDetailModal')).show();
            const res = await pbr.api(`/api/backup-detail?stanza=${encodeURIComponent(this.selectedStanza)}&label=${encodeURIComponent(label)}`);
            this.backupDetail = res.ok ? res.data : { label: pbr.t('Chyba'), error: true };
        },
        // priebeh zálohy otvorenej stanzy; po jej skončení obnoví prehľad a logy
        async updateBackupStatus() {
            const stanza = this.selectedStanza;
            if (!stanza) return;
            const res = await pbr.api(`/api/backup-status?stanza=${encodeURIComponent(stanza)}`);
            if (!res.ok) return;                  // napr. 401 po vypršaní session — nechať posledný stav
            const wasRunning = this.backupStatus[stanza]?.running;
            this.backupStatus = { ...this.backupStatus, [stanza]: res.data };
            if (wasRunning && !res.data.running) { this.load(); this.fetchLogs(); }
        },
        // pre polling všetkých stanz (badge v sidebari)
        async updateAllBackupStatuses() {
            // jedno volanie pre všetky stanzy (predtým 1 request na stanzu)
            const res = await pbr.api('/api/backup-status/all');
            if (res.ok) this.backupStatus = { ...this.backupStatus, ...res.data };
        },
        setOverviewView(v) {
            this.viewMode = v;
            try { localStorage.setItem('pgbr_overview_view', v); } catch { /* private mode */ }
        },
        // karta Retencia & expire otvorenej stanzy
        async fetchRetention() {
            const stanza = this.selectedStanza;
            if (!stanza) { this.retention = null; return; }
            const res = await pbr.api(`/api/retention?stanza=${encodeURIComponent(stanza)}`);
            if (res.ok && stanza === this.selectedStanza) this.retention = res.data;
        },
        // Detail má vlastnú URL /stanza/<meno> (záložka, odkaz, Späť v prehliadači).
        // push=false pri popstate / prvom otvorení z URL.
        selectStanza(name, push = true) {
            if (push && location.pathname !== STANZA_URL(name)) history.pushState({ stanza: name }, '', STANZA_URL(name));
            this.selectedStanza = name;
            this.retention = null;
            this.recovery = null;
            this.pitrTarget = '';
            this.pitrCalc = null;
            this.pitrCopied = false;
            this.failures = null;
            this.expirePreview = null;
            this.expireRetention = null;
            this.fetchRetention();
            this.fetchRecovery();
            this.fetchFailures();
            this.logLines = [];
            this.logFilter = '';
            this.logType = 'backup';
            this.backupTypeFilter = 'all';
            this.backupPage = 1;
            this._stanzaTick = 0;
            this.fetchLogs();
            this.updateBackupStatus();
            if (!this.schedules.length) this.fetchSchedules();
            if (!this.capacity) this.loadCapacity();
            window.scrollTo({ top: 0 });
            this.$nextTick(() => this.renderChart());
        },
        showOverview(push = true) {
            if (push && location.pathname !== '/') history.pushState({}, '', '/');
            this.selectedStanza = null;
        },
        // stanza z URL (prvé načítanie a tlačidlá Späť/Ďalej)
        routeFromLocation() {
            const m = location.pathname.match(/^\/stanza\/([^/]+)$/);
            const name = m ? decodeURIComponent(m[1]) : '';
            if (name && this.stanzas.find(s => s.name === name)) {
                if (name !== this.selectedStanza) this.selectStanza(name, false);
                if (new URLSearchParams(location.search).get('f') === 'error') this.backupTypeFilter = 'error';
            }
            else if (this.selectedStanza) this.showOverview(false);
        },
        // Jeden 1 s časovač namiesto troch setInterval. Skrytá karta (iný tab,
        // minimalizované okno) nerobí žiadne požiadavky — po návrate sa hneď
        // obnoví. Detail stanzy: logy + stav každých 5 s len keď niečo beží,
        // inak 15 s (predtým vždy 5 s = 24 požiadaviek/min na otvorenú kartu).
        tick() {
            this.paused = document.hidden;
            if (document.hidden) return;
            this._countdownVal = Math.max(0, (this._countdownVal ?? 30) - 1);
            const el = this.$refs.countdown;
            if (el) el.textContent = this._countdownVal;
            if (this._countdownVal === 0) this.load();
            if (this.selectedStanza) {
                const busy = this.isBackupRunning || this.isVerifyRunning || !!this.backupNotice;
                this._stanzaTick = (this._stanzaTick || 0) + 1;
                if (this._stanzaTick >= (busy ? 5 : 15)) {
                    this._stanzaTick = 0;
                    this.fetchLogs();
                    this.updateBackupStatus();
                }
            }
            // štítky RUNNING v zozname: kým niečo beží, v prehľade každých 5 s,
            // v detaile 15 s (tam priebeh nesie backup-status stanzy); inak ich nesie /api/dashboard
            const anyRunning = Object.values(this.backupStatus).some(s => s && (s.running || s.verify_running));
            this._allTick = (this._allTick || 0) + 1;
            if (anyRunning && this._allTick >= (this.selectedStanza ? 15 : 5)) { this._allTick = 0; this.updateAllBackupStatuses(); }
        },
        // graf veku poslednej úspešnej zálohy (log os, čiarka = limit podľa plánu)
        renderOverviewChart() {
            if (!this.metrics.stanzas) return;
            const canvas = this.$refs.overviewChart;
            if (!canvas) return;
            if (this._overviewChart) { this._overviewChart.destroy(); this._overviewChart = null; }
            // Vek poslednej úspešnej zálohy (h) — predtým veľkosť poslednej
            // zálohy, čo miešalo full (GB) s incr (MB) a nič nehovorilo o stave.
            const now     = Date.now() / 1000;
            // pri veľa stanzách len 30 s najstaršou zálohou (stĺpce by boli nečitateľné)
            const ageOf   = n => now - (this.metrics.stanzas[n].last_success_timestamp || 0);
            const names   = Object.keys(this.metrics.stanzas).sort((a, b) => ageOf(b) - ageOf(a)).slice(0, 30);
            const ages    = names.map(n => {
                const ts = this.metrics.stanzas[n].last_success_timestamp;
                // log os: 0 by sa nevykreslilo -> min 0.1 h
                return ts ? Math.max(0.1, +((now - ts) / 3600).toFixed(1)) : null;
            });
            const limits  = names.map(n => {
                const iv = this.metrics.stanzas[n].expected_interval_s;
                return iv ? +((2 * iv + 1800) / 3600).toFixed(1) : null;
            });
            const colors  = names.map(n => ({ ok: '#00e676', stale: '#ffbe00', error: '#ff3b55' })[this.stanzaState(this.metrics.stanzas[n])]);
            this._overviewChart = new Chart(canvas, {
                type: 'bar',
                data: {
                    labels: names,
                    datasets: [{
                        label: pbr.t('Vek (h)'),
                        data: ages,
                        backgroundColor: colors,
                        borderRadius: 6,
                        order: 2,
                    }, {
                        label: 'Limit (h)',
                        data: limits,
                        type: 'line',
                        showLine: false,
                        pointStyle: 'line',
                        pointRadius: 18,
                        pointBorderWidth: 2,
                        borderColor: '#8895a7',
                        order: 1,
                    }]
                },
                options: {
                    responsive: true,
                    plugins: {
                        legend: { display: false },
                        tooltip: {
                            callbacks: {
                                label: ctx => {
                                    const n = names[ctx.dataIndex];
                                    const s = this.metrics.stanzas[n];
                                    if (ctx.datasetIndex === 1) return `Limit: ${ctx.parsed.y} h`;
                                    return [
                                        pbr.t('Vek: {n} h', { n: ctx.parsed.y }),
                                        pbr.t('Typ: {type}', { type: s.type || 'N/A' }),
                                        pbr.t('Čas: {time}', { time: this.formatTime(s.last_success_timestamp) }),
                                        pbr.t('Plán: každých {interval}', { interval: s.expected_interval_s ? pbr.duration(s.expected_interval_s) : '—' }),
                                    ];
                                }
                            }
                        }
                    },
                    // logaritmicky: 40 min aj 12 dní v jednom grafe (lineárne
                    // jedna stará stanza splácla ostatné na nulu)
                    scales: { y: { type: 'logarithmic', min: 0.1, title: { display: true, text: pbr.t('hodín (log)') } } }
                }
            });
        },
        // Trend stanzy: veľkosť (stĺpce, farba = typ) a trvanie (čiara, pravá os)
        // posledných 30 záloh — podľa filtra histórie (napr. len FULL).
        renderChart() {
            const canvas = this.$refs.backupChart;
            if (this._chartInstance) { this._chartInstance.destroy(); this._chartInstance = null; }
            const backups = this.filteredBackups.slice(0, 30).reverse();
            if (!canvas || !backups.length) return;
            const labels = backups.map(b => new Date(b.timestamp.start * 1000)
                .toLocaleString('sk-SK', { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' }));
            const sizes  = backups.map(b => b.info.delta ? +(b.info.delta / 1024 ** 3).toFixed(3) : 0);
            const mins   = backups.map(b => (b.timestamp.stop && b.timestamp.start)
                ? +((b.timestamp.stop - b.timestamp.start) / 60).toFixed(1) : null);
            const colors = backups.map(b => b.error ? '#ff3b55' : b.type === 'full' ? '#00e676' : b.type === 'diff' ? '#ffbe00' : '#00d4ff');
            this._chartInstance = new Chart(canvas, {
                data: {
                    labels,
                    datasets: [{
                        type: 'bar', label: pbr.t('Veľkosť (GB)'), data: sizes, backgroundColor: colors,
                        borderRadius: 4, yAxisID: 'y', order: 2,
                    }, {
                        type: 'line', label: pbr.t('Trvanie (min)'), data: mins, borderColor: '#d2a8ff',
                        backgroundColor: '#d2a8ff', pointRadius: 2, borderWidth: 2, tension: 0.2, yAxisID: 'y1', order: 1,
                    }]
                },
                options: {
                    responsive: true,
                    interaction: { mode: 'index', intersect: false },
                    plugins: {
                        legend: { labels: { color: '#8895a7', boxWidth: 12 } },
                        tooltip: {
                            callbacks: {
                                title: items => {
                                    const b = backups[items[0].dataIndex];
                                    return `${b.type.toUpperCase()} · ${b.label}${b.error ? pbr.t(' · ✖ chyba') : ''}`;
                                },
                                label: ctx => {
                                    const b = backups[ctx.dataIndex];
                                    if (ctx.datasetIndex === 0) {
                                        let txt = pbr.t('Veľkosť: {size}', { size: pbr.bytes(b.info.delta, 2) });
                                        if (b.ratio) txt += pbr.t(' (kompresia {ratio}×, -{saved}%)', { ratio: b.ratio, saved: b.saved_pct });
                                        return txt;
                                    }
                                    return pbr.t('Trvanie: {duration}', { duration: this.calcDuration(b.timestamp.start, b.timestamp.stop) });
                                },
                            }
                        }
                    },
                    scales: {
                        x: { ticks: { color: '#8895a7', maxRotation: 0, autoSkip: true, maxTicksLimit: 10 } },
                        y: { position: 'left', beginAtZero: true, ticks: { color: '#8895a7' }, title: { display: true, text: 'GB', color: '#8895a7' } },
                        y1: { position: 'right', beginAtZero: true, grid: { drawOnChartArea: false }, ticks: { color: '#8895a7' },
                              title: { display: true, text: 'min', color: '#8895a7' } },
                    }
                }
            });
        },
        // manuálna záloha po potvrdení (s voliteľnou poznámkou, ktorá sa uloží
        // k záloze — napr. „pred upgradom“); priebeh sa ukáže o pár sekúnd
        async runBackup(stanza, type) {
            const note = prompt(pbr.t('Spustiť {type} zálohu pre {stanza}?', { type: type.toUpperCase(), stanza }) + '\n\n'
                + pbr.t('Voliteľná poznámka k záloze (napr. „pred upgradom PG“), najviac 120 znakov:'), '');
            if (note === null) return;
            const res = await pbr.api('/api/backup', { method: 'POST', body: { stanza, type, note: note.trim() } });
            if (!res.ok) { pbr.toast(pbr.t('Záloha sa nespustila: ') + pbr.apiError(res), 'error'); return; }
            // bez spätnej väzby to vyzeralo, že klik nič neurobil, kým pgbackrest
            // nezapíše prvý riadok logu
            this.backupNotice = pbr.t('{type} záloha pre {stanza} spustená — priebeh sa zobrazí o pár sekúnd.', { type: type.toUpperCase(), stanza });
            clearTimeout(this._noticeTimer);
            this._noticeTimer = setTimeout(() => { this.backupNotice = ''; }, 30000);
            setTimeout(() => this.updateBackupStatus(), 2000);
        },
        // check/verify odpovedajú {status, output}; HTML z proxy (502/504) alebo
        // výpadok siete -> ERROR s čitateľnou hláškou
        async _runOutput(url, body) {
            const res = await pbr.api(url, body ? { method: 'POST', body } : {});
            if (res.data.status) return res.data;
            return { status: 'ERROR', output: res.status ? pbr.t('Server vrátil neočakávanú odpoveď (HTTP {status}).', { status: res.status })
                                                         : pbr.t('Chyba: ') + pbr.apiError(res) };
        },
        // modal pre výstup check/verify (zastaví predošlé sledovanie verify)
        _openOutputModal(title, text) {
            document.getElementById('checkModalTitle').textContent = title;
            this.checkResult = text;
            if (this._verifyTimer) { clearInterval(this._verifyTimer); this._verifyTimer = null; }
            bootstrap.Modal.getOrCreateInstance(document.getElementById('checkModal')).show();
        },
        // pgbackrest check — výsledok hneď v modale
        async runCheck(stanza) {
            this._openOutputModal('🔍 pgBackRest Check', pbr.t('Spúšťam check pre "{stanza}"...', { stanza }));
            const d = await this._runOutput('/api/check', { stanza });
            this.checkResult = d.output || pbr.t('Žiaden výstup.');
        },
        // verify beží na pozadí — modal ukazuje log, kým nedobehne (polling 3 s)
        async runVerify(stanza) {
            this._openOutputModal('🔬 pgBackRest Verify', pbr.t('Spúšťam verify pre "{stanza}"...', { stanza }));
            const d = await this._runOutput('/api/verify', { stanza });
            if (d.status === 'ERROR') { this.checkResult = d.output || pbr.t('Verify zlyhal.'); return; }
            this.checkResult = (d.output || pbr.t('Verify beží…'));
            // Verify beží na pozadí — polujeme stav kým nedobehne.
            this._verifyTimer = setInterval(async () => {
                const res = await pbr.api(`/api/verify-status?stanza=${encodeURIComponent(stanza)}`);
                const sd = res.data;
                if (sd.status === 'RUNNING') {
                    this.checkResult = (sd.output || '') + '\n⏳ ' + pbr.t('Verify beží…') + ` (${sd.elapsed_s || 0}s)`;
                    return;
                }
                clearInterval(this._verifyTimer); this._verifyTimer = null;
                if (!sd.status) {                  // stav sa nedal zistiť (nie výsledok verify)
                    this.checkResult += '\n' + pbr.t('Chyba pri zisťovaní stavu: ') + pbr.apiError(res);
                    return;
                }
                const tag = sd.status === 'OK' ? '\n\n✅ Verify OK' : (sd.status === 'IDLE' ? '' : '\n\n❌ Verify ERROR');
                this.checkResult = (sd.output || pbr.t('Žiaden výstup.')) + tag;
            }, 3000);
        },
        // dátum posledného verify + vek (h / d / týždne / mesiace)
        verifyAge(ts) {
            if (!ts) return pbr.t('nikdy');
            const d = new Date(ts * 1000);
            const pad = n => String(n).padStart(2, '0');
            const dateStr = `${d.getDate()}.${d.getMonth()+1}.${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
            const ageH = (Date.now() / 1000 - ts) / 3600;
            if (ageH < 24) return `${dateStr} (${Math.floor(ageH)}h)`;
            const days = Math.floor(ageH / 24);
            if (days < 7)  return `${dateStr} (${days}d)`;
            if (days < 60) return `${dateStr} (${Math.floor(days/7)}${pbr.t('t')})`;
            return `${dateStr} (${Math.floor(days/30)}${pbr.t('mes')})`;
        },
        // 'ok' | 'warn' (starsi ako 14 dni) | 'bad' (nikdy / posledny zlyhal)
        verifyLevel(ts, ok) {
            if (!ts || ok === false) return 'bad';
            return (Date.now() / 1000 - ts) / 86400 > 14 ? 'warn' : 'ok';
        },
        verifyBadgeClass(ts, ok) {
            return {ok: 'bg-success', warn: 'bg-warning text-dark', bad: 'bg-danger'}[this.verifyLevel(ts, ok)];
        },
        verifyDotClass(ts, ok) {
            return {ok: 'bg-success', warn: 'bg-warning', bad: 'bg-danger'}[this.verifyLevel(ts, ok)];
        },
        verifyIcon(ts, ok) {
            return {ok: '✓', warn: '⚠', bad: '✖'}[this.verifyLevel(ts, ok)];
        },
        exportCsv(stanza) {
            window.location.href = `/api/export/csv?stanza=${encodeURIComponent(stanza)}`;
        },
        // posledných 200 riadkov backup/verify logu otvorenej stanzy
        async fetchLogs() {
            if (!this.selectedStanza) return;
            const res = await pbr.api(`/api/logs?stanza=${encodeURIComponent(this.selectedStanza)}&lines=200&log_type=${this.logType}`);
            if (!res.ok) return;
            const d = res.data;
            this.logLines = Array.isArray(d.lines) ? d.lines : [];
            this.logTotal = d.total || 0;
            if (this.autoScroll) {
                this.$nextTick(() => { const b = this.$refs.logBox; if (b) b.scrollTop = b.scrollHeight; });
            }
        },
        setLogType(type) {
            this.logType = type;
            this.fetchLogs();
        },
        // pozadie riadku logu podľa závažnosti
        logStyle(line) {
            if (/ERROR|FATAL/i.test(line)) return { background: 'rgba(248,81,73,0.15)' };
            if (/WARN/i.test(line)) return { background: 'rgba(255,193,7,0.08)' };
            return {};
        },
        // farbenie riadku logu (čas, ERROR/WARN, proces P01…) — text je najprv escapovaný
        colorLine(line) {
            let e = line.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
            e = e.replace(/(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})/g, '<span style="color:#79c0ff">$1</span>');
            e = e.replace(/\b(ERROR|FATAL)\b/g, '<span style="color:#ff7b72;font-weight:bold;">$1</span>');
            e = e.replace(/\b(WARN)\b/g, '<span style="color:#e3b341;font-weight:bold;">$1</span>');
            e = e.replace(/\b(INFO)\b/g, '<span style="color:#8b949e;">$1</span>');
            e = e.replace(/\b(DETAIL)\b/g, '<span style="color:#a5d6ff;font-style:italic;">$1</span>');
            e = e.replace(/\b(P\d{2})\b/g, '<span style="color:#d2a8ff">$1</span>');
            return e;
        }
    },
    mounted() {
        try { this.viewMode = localStorage.getItem('pgbr_overview_view'); } catch { /* private mode */ }
        // Detail sa otvára podľa URL (/stanza/<meno>); predtým si prehľad
        // pamätal poslednú stanzu v localStorage a „Dashboard“ otvoril jej detail.
        try { localStorage.removeItem('pgbr_selected_stanza'); } catch { /* private mode */ }
        this.load().then(() => {
            if (INITIAL_STANZA && !this.stanzas.find(s => s.name === INITIAL_STANZA) && !this.loadError) {
                pbr.toast(pbr.t('Stanza „{stanza}“ neexistuje — zobrazený prehľad.', { stanza: INITIAL_STANZA }), 'error');
                history.replaceState({}, '', '/');
            }
            this.routeFromLocation();
        });
        window.addEventListener('popstate', () => this.routeFromLocation());
        this._countdownVal = 30;
        setInterval(() => this.tick(), 1000);
        // návrat na kartu: hneď čerstvé dáta (počas skrytia sa nič nenačítavalo)
        document.addEventListener('visibilitychange', () => {
            if (document.hidden) return;
            this.paused = false;
            this.load();
            if (this.selectedStanza) { this.fetchLogs(); this.updateBackupStatus(); }
        });
    }
}).mount('#app')
