// Prehľad: časová os záloh (heatmapa) a kapacita repozitára — Vue mixin pre
// index.js (načítava sa pred ním). Používa z hlavnej appky overviewList,
// selectedStanza a selectStanza; dáta ťahá z /api/timeline a /api/capacity.
window.pbrOverviewMixin = {
    data() {
        return { timeline: null, heatDays: 30, capacity: null, capacityDays: 30 };
    },
    computed: {
        // heatmapa: riadky = stanzy v poradí prehľadu (s filtrom), bunky = dni
        heatRows() {
            if (!this.timeline) return [];
            const days = this.timeline.days, today = days[days.length - 1];
            return this.overviewList.filter(([n]) => this.timeline.stanzas[n]).map(([name, d]) => {
                const oldest = this.timeline.oldest[name];
                const oldestDay = oldest ? this.isoDay(oldest) : null;
                const daily = d.expected_interval_s && d.expected_interval_s <= 86400;
                const cells = this.timeline.stanzas[name].map(([f, df, i, err, failed], k) => {
                    const day = days[k];
                    let cls = 'hm-none', label = pbr.t('bez zálohy');
                    if (f) { cls = 'hm-full'; label = 'FULL'; }
                    else if (df) { cls = 'hm-diff'; label = 'DIFF'; }
                    else if (i) { cls = 'hm-incr'; label = 'INCR'; }
                    else if (failed || err) { cls = 'hm-fail'; label = pbr.t('zlyhala'); }
                    else if (oldestDay && day < oldestDay) { cls = 'hm-na'; label = pbr.t('mimo retencie (zálohy už expirovali)'); }
                    else if (daily && day < today) { cls = 'hm-miss'; label = pbr.t('CHÝBA — plán čaká zálohu každý deň'); }
                    const parts = [f && `full ${f}`, df && `diff ${df}`, i && `incr ${i}`].filter(Boolean);
                    const title = `${name} · ${this.dayLabel(day)}\n${parts.length ? parts.join(' · ') : label}`
                        + (err ? '\n✖ ' + pbr.t('{n}× záloha s chybou', { n: err }) : '') + (failed ? '\n✖ ' + pbr.t('{n}× zlyhaný beh (audit)', { n: failed }) : '');
                    return { day, cls, bad: !!(failed || err) && cls !== 'hm-fail', title };
                });
                return { name, cells };
            });
        },
        // hlavička heatmapy: číslo dňa, nedeľa a 1. v mesiaci zvýraznené
        heatDaysHeader() {
            return (this.timeline ? this.timeline.days : []).map(day => {
                const d = new Date(day + 'T12:00:00');
                return { day, num: d.getDate(), sunday: d.getDay() === 0, first: d.getDate() === 1 };
            });
        },
        // stanza v kapacite (veľkosť záloh v repozitári, rast za 7 dní)
        currentCapacity() {
            return this.capacity && this.capacity.stanzas
                ? this.capacity.stanzas.find(s => s.name === this.selectedStanza) : null;
        },
        capacityTop() { return this.capacity && this.capacity.stanzas ? this.capacity.stanzas.slice(0, 8) : []; },
    },
    methods: {
        isoDay(ts) {
            const d = new Date(ts * 1000), p = n => String(n).padStart(2, '0');
            return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
        },
        dayLabel(day) {
            const d = new Date(day + 'T12:00:00');
            return `${d.toLocaleDateString(pbr.locale, { weekday: 'short' })} ${d.toLocaleDateString('sk-SK', { day: 'numeric', month: 'numeric' })}`;
        },
        // dáta heatmapy pre zvolený počet dní
        async loadTimeline() {
            const res = await pbr.api(`/api/timeline?days=${this.heatDays}`);
            if (res.ok) this.timeline = res.data;
            else console.error('timeline:', pbr.apiError(res));
        },
        // história kapacity pre zvolený rozsah; graf sa prekreslí po vykreslení DOM
        async loadCapacity() {
            const res = await pbr.api(`/api/capacity?days=${this.capacityDays}`);
            if (res.ok) this.capacity = res.data;
            else console.error('capacity:', pbr.apiError(res));
            this.$nextTick(() => this.renderCapacityChart());
        },
        growthText(v) {
            if (v == null) return '—';
            return v === 0 ? '±0' : (v > 0 ? '+' : '−') + pbr.bytes(Math.abs(v), 2);
        },
        setHeatDays(n) { this.heatDays = n; this.loadTimeline(); },
        setCapacityDays(n) { this.capacityDays = n; this.loadCapacity(); },
        capacityDaysText(f) {
            if (!f || f.days_left == null) return f && f.per_day != null && f.per_day <= 0 ? pbr.t('miesto neubúda') : '—';
            return f.days_left > 3650 ? pbr.t('> 10 rokov') : pbr.t('~{n} dní', { n: Math.round(f.days_left) });
        },
        capacityLevel(f) {
            if (!f || f.days_left == null) return 'text-success';
            return f.days_left < 14 ? 'text-danger' : f.days_left < 30 ? 'text-warning' : 'text-success';
        },
        // graf obsadenosti: história, čiara kapacity disku a projekcia trendu
        renderCapacityChart() {
            const canvas = this.$refs.capacityChart;
            if (this._capChart) { this._capChart.destroy(); this._capChart = null; }
            const c = this.capacity;
            if (!canvas || !c || !c.samples || c.samples.length < 2) return;
            const GB = 1024 ** 3;
            const used = c.samples.map(([ts, u]) => ({ x: ts * 1000, y: +(u / GB).toFixed(1) }));
            const totalGb = +(c.disk.total / GB).toFixed(1);
            const last = c.samples[c.samples.length - 1];
            const f = c.forecast || {};
            // projekcia: od poslednej vzorky podľa trendu, najviac do plného disku
            // a najviac o tretinu zobrazeného rozsahu dopredu
            const proj = [];
            if (f.per_day > 0) {
                const span = (last[0] - c.samples[0][0]) / 3;
                const toFull = (c.disk.total - last[1]) / f.per_day * 86400;
                const end = last[0] + Math.min(span, toFull);
                proj.push({ x: last[0] * 1000, y: +(last[1] / GB).toFixed(1) },
                          { x: end * 1000, y: +((last[1] + f.per_day * (end - last[0]) / 86400) / GB).toFixed(1) });
            }
            const xs = [...used.map(p => p.x), ...proj.map(p => p.x)];
            this._capChart = new Chart(canvas, {
                type: 'line',
                data: {
                    datasets: [
                        { label: pbr.t('Obsadené (GB)'), data: used, borderColor: '#00d4ff', backgroundColor: 'rgba(0,212,255,0.08)',
                          fill: true, pointRadius: 0, borderWidth: 2, tension: 0.2 },
                        { label: 'Trend', data: proj, borderColor: '#ffbe00', borderDash: [6, 4], pointRadius: 0, borderWidth: 2, fill: false },
                        { label: pbr.t('Kapacita disku'), data: [{ x: Math.min(...xs), y: totalGb }, { x: Math.max(...xs), y: totalGb }],
                          borderColor: '#ff3b55', borderWidth: 1, pointRadius: 0, fill: false },
                    ]
                },
                options: {
                    responsive: true, parsing: false, animation: false,
                    interaction: { mode: 'nearest', intersect: false, axis: 'x' },
                    plugins: {
                        legend: { labels: { color: '#8895a7', boxWidth: 12 } },
                        tooltip: {
                            callbacks: {
                                title: items => new Date(items[0].parsed.x).toLocaleString('sk-SK'),
                                label: ctx => `${ctx.dataset.label}: ${ctx.parsed.y} GB`,
                            }
                        }
                    },
                    scales: {
                        x: { type: 'linear', ticks: { color: '#8895a7', maxTicksLimit: 8,
                                 callback: v => new Date(v).toLocaleDateString('sk-SK', { day: 'numeric', month: 'numeric' }) } },
                        y: { beginAtZero: true, suggestedMax: totalGb, ticks: { color: '#8895a7' },
                             title: { display: true, text: 'GB', color: '#8895a7' } },
                    }
                }
            });
        },
    },
};
