const { createApp } = pbr
createApp({
    delimiters: ['[[', ']]'],
    data() {
        return {
            stanzas: [],
            schedules: [],
            newSched: { stanza: '', type: 'incr' },
            activeTemplate: '',
            cronParts: [
                { label: pbr.t('minúta (0-59)'),      placeholder: '0',  value: '0',  range: [0,59],  error: '' },
                { label: pbr.t('hodina (0-23)'),       placeholder: '*',  value: '*',  range: [0,23],  error: '' },
                { label: pbr.t('deň (1-31)'),          placeholder: '*',  value: '*',  range: [1,31],  error: '' },
                { label: pbr.t('mesiac (1-12)'),       placeholder: '*',  value: '*',  range: [1,12],  error: '' },
                { label: pbr.t('deň týždňa (0-7, 0/7 = ne)'), placeholder: '*', value: '*', range: [0,7], error: '' },
            ],
            templates: [
                { label: pbr.t('každú hodinu'),   cron: ['0','*','*','*','*'] },
                { label: pbr.t('každý deň 2:00'), cron: ['0','2','*','*','*'] },
                { label: pbr.t('každú nedeľu'),   cron: ['0','2','*','*','0'] },
                { label: pbr.t('1. v mesiaci'),   cron: ['0','2','1','*','*'] },
                { label: pbr.t('každý pracovný deň'), cron: ['0','2','*','*','1-5'] },
            ],
            nextRuns: [],
            previewError: '',
            loadError: '',
        }
    },
    computed: {
        cronString() {
            return this.cronParts.map(p => p.value || '*').join(' ')
        },
        cronValid() {
            return this.cronParts.every(p => !p.error) && this.nextRuns.length > 0
        },
        // upozornenie pred pridaním: rovnaký plán už existuje / nahradí AUTO plán
        duplicateWarning() {
            if (!this.newSched.stanza) return ''
            if (this.exactDuplicate()) return pbr.t('Plán pre {stanza} ({type}) s týmto cronom už existuje.', this.newSched)

            // rovnaka stanza+typ s inym cronom - len info
            const sameType = this.schedules.filter(s =>
                s.stanza === this.newSched.stanza && s.type === this.newSched.type
            )
            const names = { stanza: this.newSched.stanza, type: this.newSched.type.toUpperCase(), cron: (sameType[0] || {}).cron }
            if (sameType.length > 0 && sameType.every(s => this.isAuto(s)))
                return pbr.t('{stanza} má automatický {type} plán ({cron}) — nový plán ho nahradí.', names)
            if (sameType.length > 0)
                return pbr.t('{stanza} už má {type} plán ({cron}). Naozaj chceš pridať ďalší?', names)
            return ''
        }
    },
    methods: {
        // šablóna (každú hodinu, nedeľa…) vyplní polia cronu
        applyTemplate(t) {
            this.activeTemplate = t.label
            t.cron.forEach((v, i) => { this.cronParts[i].value = v })
            this.validateAndPreview()
        },
        onCronInput() {
            this.activeTemplate = pbr.t('vlastný')
            this.validateAndPreview()
        },
        // kontrola každého poľa cronu (*, čísla, rozsahy, kroky, zoznamy) voči jeho rozsahu
        validateParts() {
            let valid = true
            this.cronParts.forEach(part => {
                const v = part.value.trim()
                if (v === '*' || v === '') { part.error = ''; return }

                // povolene: cislo, rozsah (1-5), krok (*/2), zoznam (1,2,3), kombinacie
                const [min, max] = part.range
                // jednoducha validacia - cislo v rozsahu
                if (/^\d+$/.test(v)) {
                    const n = parseInt(v)
                    if (n < min || n > max) {
                        part.error = `${min}–${max}`
                        valid = false
                    } else {
                        part.error = ''
                    }
                } else if (/^\d+-\d+$/.test(v)) {
                    // rozsah napr. 1-5
                    const [a, b] = v.split('-').map(Number)
                    if (a < min || b > max || a > b) {
                        part.error = `${min}–${max}`
                        valid = false
                    } else {
                        part.error = ''
                    }
                } else if (/^\*\/\d+$/.test(v)) {
                    part.error = ''
                } else if (/^[\d,]+$/.test(v)) {
                    // zoznam napr. 1,3,5
                    const nums = v.split(',').map(Number)
                    if (nums.some(n => n < min || n > max)) {
                        part.error = `${min}–${max}`
                        valid = false
                    } else {
                        part.error = ''
                    }
                } else {
                    part.error = pbr.t('neplatný formát')
                    valid = false
                }
            })
            return valid
        },
        // po platnom výraze náhľad 5 najbližších spustení zo servera
        async validateAndPreview() {
            if (!this.validateParts()) {
                this.nextRuns = []
                this.previewError = pbr.t('Oprav chyby vo výraze')
                return
            }
            const res = await pbr.api('/api/cron-preview', { method: 'POST', body: { cron: this.cronString } })
            const d = res.data
            if (d.status === 'OK') {
                this.nextRuns = d.next_runs
                this.previewError = ''
            } else {
                this.nextRuns = []
                this.previewError = d.message || pbr.t('Chyba pri náhľade')
            }
        },
        // stanzy a plány (obnovuje sa každých 30 s)
        async load() {
            const [info, sch] = await Promise.all([pbr.api('/api/info'), pbr.api('/api/schedules')])
            if (info.ok && Array.isArray(info.data)) this.stanzas = info.data
            if (sch.ok && Array.isArray(sch.data)) this.schedules = sch.data
            // chyba načítania nesmie vyzerať ako „Žiadne aktívne plány“
            const bad = [info, sch].find(r => !r.ok)
            this.loadError = bad ? pbr.t('Nepodarilo sa načítať: ') + pbr.apiError(bad) : ''
        },
        // plán s rovnakou stanzou, typom aj cronom (taký sa nepridá)
        exactDuplicate() {
            return this.schedules.find(s =>
                s.stanza === this.newSched.stanza &&
                s.type === this.newSched.type &&
                s.cron === this.cronString
            )
        },
        // uloží nový plán; pri varovaní sa najprv opýta
        async add() {
            if (!this.newSched.stanza || !this.cronValid) return
            if (this.duplicateWarning) {
                if (this.exactDuplicate()) return  // presny duplikat - blokovat
                // len varovanie (ina cron hodnota pre rovnaku stanzu+typ) - pyta sa;
                // predtym bolo tlacidlo pri varovani disabled, takze sem sa nedalo
                // dostat a vlastny plan namiesto AUTO sa nedal pridat vobec
                if (!confirm(this.duplicateWarning + '\n\n' + pbr.t('Pokračovať?'))) return
            }
            const res = await pbr.api('/api/schedules', { method: 'POST', body: { ...this.newSched, cron: this.cronString } })
            const d = res.data
            if (!res.ok) {
                pbr.toast(pbr.t('Plán sa neuložil: ') + pbr.apiError(res), 'error')
            } else {
                pbr.toast(pbr.t('Plán {type} pre {stanza} pridaný', { type: d.type.toUpperCase(), stanza: d.stanza })
                          + (d.replaced_auto ? pbr.t(' — nahradil automatický plán.') : '.'), 'ok')
            }
            this.load()
        },
        // auto_* plány generuje appka pri štarte (scheduler_logic._auto_verify_jobs)
        // — zmazanie by prežilo len do reštartu
        isAuto(sch) { return (sch.id || '').startsWith('auto_'); },
        // zmaže plán po potvrdení
        async deleteSchedule(id) {
            if (!confirm(pbr.t('Zmazať tento plán?'))) return
            const res = await pbr.api(`/api/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' })
            if (!res.ok) pbr.toast(pbr.t('Plán sa nezmazal: ') + pbr.apiError(res), 'error')
            this.load()
        }
    },
    mounted() {
        this.load()
        this.validateAndPreview()
        // Auto-refresh zoznamu plánov — inak "Nasledujúci beh" postupne zostarne.
        this._refreshTimer = setInterval(this.load, 30000)
    },
    beforeUnmount() {
        if (this._refreshTimer) clearInterval(this._refreshTimer)
    }
}).mount('#app')
