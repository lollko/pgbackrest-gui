"""„Čo je nové“ — záznam nasadenej verzie z CHANGELOG.md pre banner po deployi.

CHANGELOG.md ide v balíčku z CI a deploy.sh ho uloží do /opt/pgbrdashboard/deploy/
vedľa VERSION; v checkoute repa sa číta z koreňa repa. Banner ukáže UI raz
(common.js si pamätá videnú verziu v prehliadači).
"""
import os
import re

from version import APP_VERSION, _BASE

_CANDIDATES = (os.path.join(_BASE, 'deploy', 'CHANGELOG.md'),         # server
               os.path.join(os.path.dirname(_BASE), 'CHANGELOG.md'))   # repo checkout
_ITEM = re.compile(r'^- \*\*([A-Z]+)(?: \([^)]*\))?\*\*\s+—\s+(.*)$')
_cache = {}


def _plain(md):
    """Markdown z changelogu -> čistý text (UI ho vkladá ako text, nie HTML)."""
    return re.sub(r'\*\*(.+?)\*\*|`([^`]+)`|(?<!\w)\*(\S.*?\S|\S)\*(?!\w)',
                  lambda m: next(g for g in m.groups() if g is not None), md)


def parse_entry(md, version):
    """Záznam `## v<version> — názov` z CHANGELOG.md -> {version, title, date, items} alebo None."""
    lines = md.splitlines()
    head = re.compile(rf'^## v{re.escape(version)}\b(?:\s+—\s+(.*))?$')
    start = next((i for i, ln in enumerate(lines) if head.match(ln)), None)
    if start is None:
        return None
    entry = {'version': version, 'title': head.match(lines[start]).group(1) or '', 'date': None, 'items': []}
    for ln in lines[start + 1:]:
        if ln.startswith('## '):
            break
        m = re.match(r'^\*\*([^*]+)\*\*\s+—', ln)
        if m and entry['date'] is None:
            entry['date'] = m.group(1)
            continue
        m = _ITEM.match(ln)
        if m:
            entry['items'].append({'tag': m.group(1), 'text': m.group(2)})
        elif ln.startswith('  ') and ln.strip() and entry['items']:
            entry['items'][-1]['text'] += ' ' + ln.strip()
    # markdown až po spojení riadkov položky — **tučné** cez zalomenie riadku
    # inak ostalo v banneri s hviezdičkami
    for it in entry['items']:
        it['text'] = _plain(it['text'])
    return entry


def current():
    """Záznam nasadenej verzie (cache — súbor sa mení len pri deployi)."""
    if 'entry' not in _cache:
        entry = None
        for path in _CANDIDATES:
            try:
                with open(path, encoding='utf-8') as f:
                    entry = parse_entry(f.read(), APP_VERSION)
            except OSError:
                continue
            if entry:
                break
        _cache['entry'] = entry
    return _cache['entry']
