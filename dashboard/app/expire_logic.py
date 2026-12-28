"""Náhľad expire: čo by pgbackrest pri retencii zmazal — bez mazania.

`pgbackrest expire --dry-run` vypíše zálohy a rozsahy WAL, ktoré by expire
odstránil, a nič nezmaže. S retention_full sa dá vyskúšať aj iná hodnota
(--repo1-retention-full) — „čo by sa stalo, keby sme retenciu znížili“.
Zvýšenie retencie nič nemaže, náhľad je potom prázdny.

dry-run na chvíľu drží zámok stanzy ako bežný expire — preto len pri voľnej
stanze (volajúci kontroluje is_stanza_busy).
"""
import subprocess

from log_logic import _RE_ERROR, _RE_EXPIRE_ARCHIVE, _RE_EXPIRE_SET

TIMEOUT_S = 120


def preview(stanza, retention_full=None):
    """-> {ok, retention_full, expired: [{type, labels}], archive: [{archive_id, start, stop}], error, lines}."""
    cmd = ['pgbackrest', f'--stanza={stanza}', '--log-level-console=detail', 'expire', '--dry-run']
    if retention_full:
        cmd.append(f'--repo1-retention-full={int(retention_full)}')
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': f'expire --dry-run nedobehol do {TIMEOUT_S} s', 'expired': [], 'archive': [],
                'lines': [], 'retention_full': retention_full}
    except OSError as e:
        return {'ok': False, 'error': f'pgbackrest sa nedá spustiť: {e}', 'expired': [], 'archive': [],
                'lines': [], 'retention_full': retention_full}
    lines = (res.stdout + res.stderr).splitlines()
    out = {'ok': res.returncode == 0, 'retention_full': retention_full, 'expired': [], 'archive': [],
           'error': None, 'lines': [ln.strip() for ln in lines if 'DRY-RUN' in ln or _RE_ERROR.search(ln)][:100]}
    for ln in lines:
        m = _RE_EXPIRE_SET.search(ln)
        if m:
            out['expired'].append({'type': m.group(1),
                                   'labels': [x.strip() for x in m.group(2).split(',') if x.strip()]})
            continue
        m = _RE_EXPIRE_ARCHIVE.search(ln)
        if m:
            out['archive'].append({'archive_id': m.group(1), 'start': m.group(2), 'stop': m.group(3)})
        elif out['error'] is None and _RE_ERROR.search(ln):
            out['error'] = ln.strip()
    if res.returncode and not out['error']:
        out['error'] = f'pgbackrest skončil kódom {res.returncode}'
    return out
