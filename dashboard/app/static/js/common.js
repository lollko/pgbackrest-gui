// Spolocne formatovacie helpery pre vsetky stranky (predtym kazda
// stranka mala vlastnu kopiu formatSize/fmtBytes, formatTime/fmtTs a
// 4 rozne implementacie formatovania trvania).
//
// Jazyk stránky (<html lang>): slovenský text je kľúč, anglický preklad je v
// i18n-en.js (načíta sa len pri angličtine). pbr.t('Vek: {n} h', { n: 5 });
// v šablónach Vue to isté ako $t (pridáva pbr.createApp).
const PBR_LANG = document.documentElement.lang === 'en' ? 'en' : 'sk';
const translate = (text, params = {}) => ((window.PBR_I18N || {})[text] ?? text)
    .replace(/\{(\w+)\}/g, (m, k) => (k in params ? params[k] : m));

window.pbr = {
    t: translate,
    // len názvy dní; čísla dátumu sú v oboch jazykoch „28. 12. 2026“ (sk-SK), rovnako
    // ako ich posiela server — 05/12/2026 by v angličtine nebolo jednoznačné
    locale: PBR_LANG === 'en' ? 'en-GB' : 'sk-SK',
    createApp(options) {
        const app = Vue.createApp(options);
        app.config.globalProperties.$t = translate;
        return app;
    },
    bytes(b, digits = 1) {
        if (!b || b < 1) return '0 B';
        const i = Math.min(4, Math.floor(Math.log(b) / Math.log(1024)));
        return (b / Math.pow(1024, i)).toFixed(digits) + ' ' + ['B', 'KB', 'MB', 'GB', 'TB'][i];
    },
    duration(sec) {
        if (sec == null) return '—';
        const s = Math.max(0, Math.floor(sec));
        const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600),
              m = Math.floor((s % 3600) / 60), r = s % 60;
        if (d > 0) return `${d}d ${h}h`;
        if (h > 0) return `${h}h ${m}m`;
        if (m > 0) return `${m}m ${r}s`;
        return `${r}s`;
    },
    ts(ts, empty = '—') {
        return ts ? new Date(ts * 1000).toLocaleString('sk-SK') : empty;
    },
    // „pred 3h 5m“ — relatívny čas (presný patrí do title cez pbr.ts)
    ago(ts, empty = translate('Nikdy')) {
        if (!ts) return empty;
        const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
        const age = s < 60 ? `${s}s`
            : s < 3600 ? `${Math.floor(s / 60)}m`
            : s < 86400 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
            : `${Math.floor(s / 86400)}d`;
        return translate('pred {age}', { age });
    },
};

// Volanie API: JSON telo, odpoveď vždy ako {ok, status, data}. Proxy (502/504)
// vracia HTML — data je potom {} a volajúci dostane aspoň HTTP kód; sieťová
// chyba = {ok: false, status: 0, data: {error}}. Predtým mal každý POST vlastnú
// kópiu fetch + r.json().catch() a niektoré (mazanie plánu) chybu nehlásili.
window.pbr.api = async function (url, { method = 'GET', body } = {}) {
    const opts = { method };
    if (body !== undefined) {
        opts.headers = { 'Content-Type': 'application/json' };
        opts.body = JSON.stringify(body);
    }
    let r;
    try { r = await fetch(url, opts); }
    catch (e) { return { ok: false, status: 0, data: { error: String(e) } }; }
    const text = await r.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { /* HTML z proxy */ }
    return { ok: r.ok, status: r.status, data };
};
// chybová hláška z odpovede pbr.api pre toast
window.pbr.apiError = res => res.data.error || res.data.message || (res.status ? 'HTTP ' + res.status : translate('sieť nedostupná'));

// Toast notifikácia namiesto alert() — neblokuje stránku (polling a
// progress bežia ďalej), v štýle appky. kind: ok | error | info
window.pbr.toast = function (msg, kind = 'info', ms = 6000) {
    let box = document.getElementById('pbr-toasts');
    if (!box) {
        box = document.createElement('div');
        box.id = 'pbr-toasts';
        box.setAttribute('aria-live', 'polite');
        document.body.appendChild(box);
    }
    const el = document.createElement('div');
    el.className = `pbr-toast pbr-toast-${kind}`;
    el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    const text = document.createElement('span');
    text.textContent = msg;               // textContent — žiadne HTML z chybovej hlášky
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'btn-close btn-close-white btn-sm ms-2';
    close.setAttribute('aria-label', translate('Zavrieť'));
    close.onclick = () => el.remove();
    el.append(text, close);
    box.appendChild(el);
    if (ms) setTimeout(() => el.remove(), kind === 'error' ? ms * 2 : ms);
};

// „Čo je nové“ — po nasadení novej verzie raz banner nad obsahom stránky so
// záznamom z CHANGELOG.md (/api/whatsnew). Videná verzia sa pamätá v
// prehliadači; DOM sa skladá cez textContent (žiadne HTML z odpovede).
const WHATSNEW_TAG_CLS = { FEATURE: 'bg-info', FIX: 'bg-warning', SECURITY: 'bg-danger', BREAKING: 'bg-danger',
                           THEME: 'bg-primary', DEPLOY: 'bg-success', CHORE: 'bg-secondary', BASE: 'bg-secondary' };
window.pbr.showWhatsNew = async function () {
    const app = document.getElementById('app');
    if (!app) return;
    const res = await window.pbr.api('/api/whatsnew');
    const e = res.data;
    if (!res.ok || !e.version) return;
    let seen = null;
    try { seen = localStorage.getItem('pbr_seen_version'); } catch { /* private mode */ }
    if (seen === e.version) return;

    const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; };
    const box = el('div', 'container-fluid px-4');
    box.id = 'pbr-whatsnew';
    const alert = el('div', 'alert whatsnew mb-3');
    const head = el('div', 'd-flex justify-content-between align-items-start gap-3');
    const title = el('div');
    title.append(el('strong', '', translate('🎉 Nové vo v{version}', { version: e.version })), document.createTextNode(e.title ? ` — ${e.title}` : ''));
    if (e.date) title.append(el('span', 'text-muted small ms-2', e.date));
    // CHANGELOG sa vedie len po slovensky
    if (PBR_LANG === 'en') title.append(el('span', 'text-muted small ms-2', '(release notes are in Slovak)'));
    const ok = el('button', 'btn btn-sm btn-outline-secondary flex-shrink-0', translate('Rozumiem'));
    ok.type = 'button';
    ok.onclick = () => {
        try { localStorage.setItem('pbr_seen_version', e.version); } catch { /* private mode */ }
        box.remove();
    };
    head.append(title, ok);
    const list = el('ul', 'whatsnew-list mb-0 mt-2');
    for (const it of e.items) {
        const li = el('li');
        li.append(el('span', `badge me-2 ${WHATSNEW_TAG_CLS[it.tag] || 'bg-secondary'}`, it.tag), document.createTextNode(it.text));
        list.append(li);
    }
    alert.append(head, list);
    box.append(alert);
    app.before(box);
};
window.pbr.showWhatsNew();

// prepínač jazyka: vráti sa na stránku, ktorá je práve otvorená (detail stanzy
// mení URL cez history.pushState, odkaz zo servera by viedol inam)
document.querySelectorAll('a[data-lang]').forEach(a => a.addEventListener('click', () => {
    a.href = `/lang/${a.dataset.lang}?next=` + encodeURIComponent(location.pathname + location.search);
}));

// Title badge — aktualizuje tab title podla stavu (zaklad = titulok stranky
// z <title>, predtym natvrdo "pbrDash" nezhodne so zvyskom UI)
const baseTitle = document.title;
window.updateTitleBadge = function (status) {
    const base = baseTitle;
    const icon = document.querySelector('link[rel="icon"]');
    if (status === 'ERROR') {
        document.title = '🔴 ' + base;
        if (icon) icon.href = "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><circle cx='50' cy='50' r='50' fill='%23dc3545'/><text x='50' y='72' text-anchor='middle' font-size='55' fill='white'>✕</text></svg>";
    } else if (status === 'STALE') {
        document.title = '⚠️ ' + base;
        if (icon) icon.href = "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><circle cx='50' cy='50' r='50' fill='%23dc3545'/><text x='50' y='72' text-anchor='middle' font-size='55' fill='white'>!</text></svg>";
    } else if (status === 'OK') {
        document.title = '✅ ' + base;
        if (icon) icon.href = "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>🐘</text></svg>";
    } else {
        document.title = base;
    }
};
