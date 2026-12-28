// Sysadmin Príručka / Runbook Vue komponent
const { createApp } = pbr;

createApp({
    delimiters: ['[[', ']]'],
    data() {
        return {
            activeSection: 'all',
            copiedKey: null
        };
    },
    methods: {
        copyFromBlock(event, key) {
            const container = event?.currentTarget?.closest('.code-box');
            const codeEl = container?.querySelector('code');
            const text = (codeEl?.innerText || codeEl?.textContent || '').trim();
            if (!text) {
                pbr.toast(pbr.t('Nebol nájdený text na skopírovanie'), 'error');
                return;
            }
            if (!navigator.clipboard) {
                pbr.toast(pbr.t('Schránka nie je v tomto prehliadači podporovaná'), 'error');
                return;
            }
            navigator.clipboard.writeText(text).then(() => {
                this.copiedKey = key;
                pbr.toast(pbr.t('Príkaz bol skopírovaný do schránky'), 'ok', 2000);
                setTimeout(() => {
                    if (this.copiedKey === key) {
                        this.copiedKey = null;
                    }
                }, 2000);
            }).catch(() => {
                pbr.toast(pbr.t('Kopírovanie zlyhalo'), 'error');
            });
        }
    }
}).mount('#app');
