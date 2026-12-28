// SLA report: dáta z /api/report, obdobie 7/30/90 dní (pamätá sa v prehliadači).
const { createApp } = pbr;

const STATUS = {
    ok:     { label: pbr.t('vyhovuje'), cls: 'bg-success' },
    fail:   { label: pbr.t('nevyhovuje'), cls: 'bg-danger' },
    nodata: { label: pbr.t('bez záloh'), cls: 'bg-warning text-dark' },
};

createApp({
    delimiters: ['[[', ']]'],
    data() {
        let days = 30;
        try { days = +localStorage.getItem('pgbr_report_days') || 30; } catch { /* private mode */ }
        return { days, report: null, error: '', pbr: window.pbr };
    },
    methods: {
        async load() {
            this.report = null;
            const res = await pbr.api(`/api/report?days=${this.days}`);
            if (res.ok) { this.report = res.data; this.error = ''; }
            else this.error = pbr.t('Report sa nepodarilo načítať: ') + pbr.apiError(res);
        },
        setDays(n) {
            this.days = n;
            try { localStorage.setItem('pgbr_report_days', String(n)); } catch { /* private mode */ }
            this.load();
        },
        statusLabel(s) { return (STATUS[s] || {}).label || s; },
        statusCls(s) { return (STATUS[s] || {}).cls || 'bg-secondary'; },
        // pokrytie dní: 100 % zelené, ≥ 95 % žlté, menej červené
        pctCls(p) { return p == null ? 'text-muted' : p >= 100 ? 'text-success' : p >= 95 ? 'text-warning' : 'text-danger fw-bold'; },
        when(ts) { return new Date(ts * 1000).toLocaleString('sk-SK', { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' }); },
        print() { window.print(); },
    },
    mounted() { this.load(); },
}).mount('#app');
