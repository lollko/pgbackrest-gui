const { createApp } = pbr;
createApp({
    delimiters: ['[[', ']]'],
    data() {
        return {
            loadavg: {}, memory: {}, disk: {}, wal_lag: {}, verifyJobs: [], processes: [], active_backups: [], spool: {},
            loadError: '', lastUpdate: '—', refreshSec: 8,
        };
    },
    methods: {
        // všetky údaje stránky Server jedným volaním
        async load() {
            const res = await pbr.api('/api/server/health');
            if (!res.ok) { this.loadError = pbr.t('Nepodarilo sa načítať: ') + pbr.apiError(res); return; }
            const d = res.data;
            this.loadavg = d.loadavg || {};
            this.memory = d.memory || {};
            this.disk = d.disk || {};
            this.wal_lag = d.wal_lag || {};
            this.verifyJobs = d.verify_jobs || [];
            this.processes = d.processes || [];
            this.active_backups = d.active_backups || [];
            this.spool = d.spool || {};
            this.lastUpdate = new Date().toLocaleTimeString('sk-SK');
            this.loadError = '';
        },
        fmtNum(n) { return n == null ? '—' : n.toFixed(2); },
        fmtBytes(b) { return pbr.bytes(b, 1); },
        fmtElapsed(s) { return pbr.duration(s); },
        fmtTs(ts) { return pbr.ts(ts); },
        // farba load average relatívne voči počtu vCPU (> 0.85 žltá, > 1.25 červená)
        loadColor(v) {
            if (v == null) return 'text-muted';
            const cores = this.loadavg.cores || 1;
            const ratio = v / cores;
            if (ratio > 1.25) return 'text-danger';
            if (ratio > 0.85) return 'text-warning';
            return 'text-success';
        },
        // farba veku WAL: < 5 min OK, < 1 h varovanie, staršie červené len pre prod
        walAgeClass(s, env) {
            if (s == null) return 'bg-secondary';
            if (s < 300) return 'bg-success';
            if (s < 3600) return 'bg-warning text-dark';
            return env === 'prod' ? 'bg-danger' : 'bg-secondary';
        },
    },
    mounted() {
        this.load();
        // skrytá karta nič nenačítava, po návrate hneď obnoví (ako prehľad)
        setInterval(() => { if (!document.hidden) this.load(); }, this.refreshSec * 1000);
        document.addEventListener('visibilitychange', () => { if (!document.hidden) this.load(); });
    }
}).mount('#app');
