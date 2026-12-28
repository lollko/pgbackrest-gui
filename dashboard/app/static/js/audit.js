const { createApp } = Vue;

const ACTIONS = {
    'auth.login': 'prihlásenie', 'auth.logout': 'odhlásenie', 'auth.revoked': 'prístup odobratý',
    'backup.start': 'záloha', 'verify.start': 'verify', 'check.run': 'check', 'export.csv': 'CSV export',
    'schedule.add': 'plán pridaný', 'schedule.delete': 'plán zmazaný', 'schedule.auto': 'auto-plány',
    'schedule.orphans_cleanup': 'sirotky zmazané',
    // systémové akcie (plánovač)
    'backup.finished': 'záloha dobehla', 'backup.skipped': 'záloha vynechaná',
    'verify.finished': 'verify dobehol', 'verify.skipped': 'verify vynechaný',
    'scheduler.start': 'plánovač štart', 'scheduler.restart': 'plánovač reštart',
    'data_backup.run': 'záloha data/', 'ldap.health': 'stav AD',
    'maintenance.start': 'údržba zapnutá', 'maintenance.stop': 'údržba ukončená',
    'maintenance.expired': 'údržba vypršala', 'export.report': 'SLA report (CSV)',
};
const TRIGGERS = { plan: 'plán', catchup: 'dobehnutie po výpadku', retry: 'opakovanie', manual: 'manuálne', auto_reconcile: 'auto-reconcile' };

createApp({
    delimiters: ['[[', ']]'],
    data() {
        return {
            entries: [], hasMore: false, offset: 0, limit: 100, loading: false, error: '',
            f: { q: '', action: '', user: '', result: '', days: '7', actor: '' },
            actionGroups: { 'auth.': 'prihlásenia', 'backup.': 'zálohy', 'verify.': 'verify', 'check.': 'check',
                            'schedule.': 'plány', 'export.': 'exporty', 'scheduler.': 'plánovač',
                            'data_backup.': 'záloha data/', 'ldap.': 'stav AD', 'maintenance.': 'údržba' },
            results: { ok: { label: 'OK', cls: 'bg-success' }, denied: { label: 'odmietnuté', cls: 'bg-danger' },
                       rejected: { label: 'zamietnuté', cls: 'bg-warning text-dark' },
                       rate_limited: { label: 'rate limit', cls: 'bg-warning text-dark' },
                       skipped: { label: 'vynechané', cls: 'bg-secondary' },
                       error: { label: 'chyba', cls: 'bg-danger' } },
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
            else this.error = 'Audit log sa nepodarilo načítať: ' + pbr.apiError(res);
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
            if (e.until) parts.push('do ' + e.until);
            if (e.days) parts.push(`obdobie ${e.days} dní`);
            if (e.trigger) parts.push(TRIGGERS[e.trigger] || e.trigger);
            if (e.by) parts.push('od ' + e.by);
            if (e.duration_s != null) parts.push('trvanie ' + window.pbr.duration(e.duration_s));
            if (e.rc != null && e.rc !== 0) parts.push('kód ' + e.rc);
            if (e.mode) parts.push(e.mode + (e.version ? ' v' + e.version : ''));
            if (e.to_version) parts.push(`v${e.from_version} → v${e.to_version}`);
            if (e.file) parts.push(e.file + (e.size ? ' (' + window.pbr.bytes(e.size) + ')' : ''));
            if (e.cert_days_left != null) parts.push(`certifikát ešte ${e.cert_days_left} dní`);
            if (e.replaced_auto) parts.push('nahradil AUTO plán');
            if (Array.isArray(e.added)) parts.push('pridané: ' + e.added.map(x => x.type || x).join(', '));
            if (Array.isArray(e.removed)) parts.push('zmazané: ' + e.removed.map(x => x.stanza + ' ' + x.type).join(', '));
            if (e.suppressed) parts.push(`+${e.suppressed} ďalších 429 len v journale`);
            if (e.journal_suppressed) parts.push(`${e.journal_suppressed}× 429 nezapísaných ani do journalu (najviac 1 riadok/s)`);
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
