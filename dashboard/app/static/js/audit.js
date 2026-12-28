const { createApp } = pbr;

const ACTIONS = {
    'auth.login': pbr.t('prihlásenie'), 'auth.logout': pbr.t('odhlásenie'), 'auth.revoked': pbr.t('prístup odobratý'),
    'backup.start': pbr.t('záloha'), 'verify.start': 'verify', 'check.run': 'check', 'export.csv': pbr.t('CSV export'),
    'schedule.add': pbr.t('plán pridaný'), 'schedule.delete': pbr.t('plán zmazaný'), 'schedule.auto': pbr.t('auto-plány'),
    'schedule.orphans_cleanup': pbr.t('sirotky zmazané'),
    // systémové akcie (plánovač)
    'backup.finished': pbr.t('záloha dobehla'), 'backup.skipped': pbr.t('záloha vynechaná'),
    'verify.finished': pbr.t('verify dobehol'), 'verify.skipped': pbr.t('verify vynechaný'),
    'scheduler.start': pbr.t('plánovač štart'), 'scheduler.restart': pbr.t('plánovač reštart'),
    'data_backup.run': pbr.t('záloha data/'), 'ldap.health': pbr.t('stav AD'),
    'maintenance.start': pbr.t('údržba zapnutá'), 'maintenance.stop': pbr.t('údržba ukončená'),
    'maintenance.expired': pbr.t('údržba vypršala'), 'export.report': pbr.t('SLA report (CSV)'),
};
const TRIGGERS = { plan: pbr.t('plán'), catchup: pbr.t('dobehnutie po výpadku'), retry: pbr.t('opakovanie'), manual: pbr.t('manuálne'), auto_reconcile: 'auto-reconcile' };

createApp({
    delimiters: ['[[', ']]'],
    data() {
        return {
            entries: [], hasMore: false, offset: 0, limit: 100, loading: false, error: '',
            f: { q: '', action: '', user: '', result: '', days: '7', actor: '' },
            actionGroups: { 'auth.': pbr.t('prihlásenia'), 'backup.': pbr.t('zálohy'), 'verify.': 'verify', 'check.': 'check',
                            'schedule.': pbr.t('plány'), 'export.': pbr.t('exporty'), 'scheduler.': pbr.t('plánovač'),
                            'data_backup.': pbr.t('záloha data/'), 'ldap.': pbr.t('stav AD'), 'maintenance.': pbr.t('údržba') },
            results: { ok: { label: 'OK', cls: 'bg-success' }, denied: { label: pbr.t('odmietnuté'), cls: 'bg-danger' },
                       rejected: { label: pbr.t('zamietnuté'), cls: 'bg-warning text-dark' },
                       rate_limited: { label: 'rate limit', cls: 'bg-warning text-dark' },
                       skipped: { label: pbr.t('vynechané'), cls: 'bg-secondary' },
                       error: { label: pbr.t('chyba'), cls: 'bg-danger' } },
            pbr: window.pbr,
        };
    },
    methods: {
        // aktuálna strana auditu podľa filtrov
        async load() {
            this.loading = true;
            const p = new URLSearchParams({ limit: this.limit, offset: this.offset, days: this.f.days });
            for (const k of ['q', 'action', 'user', 'result', 'actor']) if (this.f[k]) p.set(k, this.f[k]);
            const res = await pbr.api('/api/audit?' + p);
            if (res.ok) { this.entries = res.data.entries; this.hasMore = res.data.has_more; this.error = ''; }
            else this.error = pbr.t('Audit log sa nepodarilo načítať: ') + pbr.apiError(res);
            this.loading = false;
        },
        reload() { this.offset = 0; this.load(); },
        filterSid(sid) { this.f.q = sid; this.f.days = '0'; this.reload(); },
        reloadDebounced() { clearTimeout(this._t); this._t = setTimeout(this.reload, 300); },
        page(dir) { this.offset = Math.max(0, this.offset + dir * this.limit); this.load(); },
        actionLabel(a) { return ACTIONS[a] || a; },
        // farba štítku akcie: prihlásenia sivé, zálohy modré, mazanie/vynechané žlté
        actionClass(a) {
            if (a.startsWith('auth.')) return a === 'auth.revoked' ? 'bg-danger' : 'bg-secondary';
            if (a === 'backup.start' || a === 'backup.finished') return 'bg-primary';
            if (a.endsWith('.skipped')) return 'bg-warning text-dark';
            if (a.startsWith('schedule.')) return a.endsWith('delete') || a.endsWith('cleanup') ? 'bg-warning text-dark' : 'bg-info text-dark';
            return 'bg-secondary';
        },
        // stĺpec Podrobnosti: zložený z polí záznamu, ktoré daná akcia má
        details(e) {
            const parts = [];
            if (e.stanza) parts.push(e.stanza);
            if (e.type) parts.push(String(e.type).toUpperCase());
            if (e.cron) parts.push('cron ' + e.cron);
            if (e.check) parts.push(e.check);
            if (e.until) parts.push(pbr.t('do {until}', { until: e.until }));
            if (e.days) parts.push(pbr.t('obdobie {n} dní', { n: e.days }));
            if (e.trigger) parts.push(TRIGGERS[e.trigger] || e.trigger);
            if (e.by) parts.push(pbr.t('od {user}', { user: e.by }));
            if (e.duration_s != null) parts.push(pbr.t('trvanie {duration}', { duration: pbr.duration(e.duration_s) }));
            if (e.rc != null && e.rc !== 0) parts.push(pbr.t('kód {rc}', { rc: e.rc }));
            if (e.mode) parts.push(e.mode + (e.version ? ' v' + e.version : ''));
            if (e.to_version) parts.push(`v${e.from_version} → v${e.to_version}`);
            if (e.file) parts.push(e.file + (e.size ? ' (' + window.pbr.bytes(e.size) + ')' : ''));
            if (e.cert_days_left != null) parts.push(pbr.t('certifikát ešte {n} dní', { n: e.cert_days_left }));
            if (e.replaced_auto) parts.push(pbr.t('nahradil AUTO plán'));
            if (Array.isArray(e.added)) parts.push(pbr.t('pridané: ') + e.added.map(x => x.type || x).join(', '));
            if (Array.isArray(e.removed)) parts.push(pbr.t('zmazané: ') + e.removed.map(x => x.stanza + ' ' + x.type).join(', '));
            if (e.suppressed) parts.push(pbr.t('+{n} ďalších 429 len v journale', { n: e.suppressed }));
            if (e.journal_suppressed) parts.push(pbr.t('{n}× 429 nezapísaných ani do journalu (najviac 1 riadok/s)', { n: e.journal_suppressed }));
            if (e.reason) parts.push(e.reason);
            if (e.message) parts.push('„' + e.message + '“');
            if (!parts.length && e.id) parts.push(e.id);
            return parts.join(' · ') || '—';
        },
        // `client` počíta server (verí X-Forwarded-For len od TRUSTED_PROXIES).
        // Staršie záznamy: posledná položka X-Forwarded-For (tú pripísala HAProxy;
        // prvú vie podvrhnúť klient), inak IP spojenia.
        clientIp(e) {
            if (e.client) return e.client;
            if (e.xff) return e.xff.split(',').pop().trim();
            return e.ip || (e.auth === 'system' ? 'backup server' : '—');
        },
        ago(ts) { return window.pbr.ago(ts); },
    },
    mounted() {
        // odkaz z detailu stanzy (Chyby -> audit →): /audit?q=…&result=error&days=30
        const u = new URLSearchParams(location.search);
        for (const k of Object.keys(this.f)) if (u.get(k) !== null) this.f[k] = u.get(k);
        this.load();
        // prvá strana sa obnovuje sama (nové akcie navrchu)
        this._timer = setInterval(() => { if (this.offset === 0 && !document.hidden) this.load(); }, 30000);
    },
    beforeUnmount() { clearInterval(this._timer); },
}).mount('#app');
