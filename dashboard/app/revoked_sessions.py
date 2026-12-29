"""Odhlásené session: {sid: dokedy by platila} v data/revoked_sessions.json.

Session je podpísaná cookie u klienta — jej zmazanie v prehliadači nezneplatní
skopírovanú cookie. Preto si server odhlásené sid pamätá, kým by session
neskončila sama. Web beží v jednom procese, takže stačí pamäť; súbor je len na
prežitie reštartu.
"""
import logging
import os
import threading
import time

import scheduler_ipc as ipc

log = logging.getLogger('app')
REVOKED_FILE = os.path.join(ipc.DATA_DIR, 'revoked_sessions.json')
_lock = threading.Lock()
_state = {'revoked': None}   # None = súbor ešte nenačítaný


def _load():
    from scheduler_logic import _load_json  # noqa: PLC0415 -- cyklický import
    if _state['revoked'] is None:
        # čas, ktorý nie je číslo (poškodený súbor), by zhodil každé odhlásenie
        _state['revoked'] = {s: t for s, t in _load_json(REVOKED_FILE, dict).items()
                             if isinstance(t, (int, float))}
    return _state['revoked']


def revoke(sid, until):
    """Zneplatní session `sid`; záznam sa drží do `until` (ts)."""
    from scheduler_logic import _write_json_atomic  # noqa: PLC0415
    with _lock:
        now = time.time()
        _state['revoked'] = {s: t for s, t in _load().items() if t > now} | {sid: int(until) + 1}
        try:
            _write_json_atomic(REVOKED_FILE, _state['revoked'])
        except OSError as e:           # v pamäti platí aj tak, stratí sa až reštartom
            log.error("Zápis %s zlyhal: %s", REVOKED_FILE, e)


def is_revoked(sid):
    """True, ak sa session `sid` odhlásila."""
    with _lock:
        return sid in _load()
