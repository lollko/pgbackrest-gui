"""Neúspešné a zablokované (429) prihlásenia: počítadlá pre Zabbix a audit
zablokovaných pokusov bez zaplavenia audit.jsonl.

Stav je v pamäti procesu — gunicorn beží s 1 workerom (8 vlákien), preto
zámok. Reštart webu počítadlá vynuluje.

Zablokovaný pokus (limit /login) ide do audit.jsonl najviac raz za
FILE_EVERY_S na klienta a spolu najviac FILE_CAP_PER_H-krát za hodinu
(útočník s mnohými IP by inak rotáciou vytlačil históriu auditu); ostatné
len do journalu, ďalší záznam v súbore nesie počet vynechaných. Prvé
dosiahnutie stropu v hodine zapíše do súboru jednu značku. Do journalu ide
najviac 1 riadok za sekundu (inak by brute force narazil na RateLimitBurst
journald a ten by zahodil aj BREAK-GLASS či chyby AD); ďalší riadok nesie
počet preskočených.

Okná a strop rátajú time.monotonic() — krok hodín (NTP) ich nerozbije.
"""
import threading
import time
from collections import deque

import audit
from extensions import client_ip

WINDOW_S = 300            # okno pre Zabbix (login_failed_5m, login_blocked_5m)
FILE_EVERY_S = 600        # najviac 1 záznam v súbore na klienta za 10 min
FILE_CAP_PER_H = 30       # spolu najviac 30 záznamov v súbore za hodinu
_CLIENT_KEEP_S = 3600     # počet vynechaných sa drží hodinu od záznamu v súbore
_MAX_EVENTS = 20000       # strop počítadiel (pamäť); Zabbixu stačí „veľa“
JOURNAL_EVERY_S = 1       # najviac 1 riadok 429 v journale za sekundu (globálne)
CAP_MESSAGE = 'strop záznamov 429 dosiahnutý — ďalšie len v journale'

_lock = threading.Lock()
_failed = deque(maxlen=_MAX_EVENTS)      # časy neúspešných prihlásení
_blocked = deque(maxlen=_MAX_EVENTS)     # časy odpovedí 429 na /login
_file_times = deque()                    # časy záznamov 429 v súbore (posledná hodina)
_clients = {}                            # klient -> [čas záznamu v súbore, vynechané odvtedy]
_state = {'cap_marked': None, 'journal_at': None, 'journal_skipped': 0}


def _trim(q, now, age):
    while q and now - q[0] >= age:
        q.popleft()


def failed():
    """Neúspešné prihlásenie (zlé meno/heslo) — pre login_failed_5m."""
    with _lock:
        _failed.append(time.monotonic())


def blocked(username):
    """POST /login odmietnutý limitom (429): počítadlo + audit s obmedzením."""
    client = client_ip()
    with _lock:
        now = time.monotonic()
        _blocked.append(now)
        # _clients vznikajú len so záznamom v súbore (≤ FILE_CAP_PER_H za hodinu)
        for c in [c for c, (t, _n) in _clients.items() if now - t >= _CLIENT_KEEP_S]:
            del _clients[c]
        st = _clients.get(client)
        suppressed = st[1] if st else 0
        _trim(_file_times, now, 3600)
        due = not st or now - st[0] >= FILE_EVERY_S
        to_file = due and len(_file_times) < FILE_CAP_PER_H
        # značka stropu: najviac raz za hodinu, keď strop zahodil záznam klienta
        cap_mark = (due and not to_file and
                    (_state['cap_marked'] is None or now - _state['cap_marked'] >= 3600))
        if to_file:
            _file_times.append(now)
            _clients[client] = [now, 0]
        elif st:
            st[1] += 1
        if cap_mark:
            _state['cap_marked'] = now
        journal = to_file or cap_mark or (
            _state['journal_at'] is None or now - _state['journal_at'] >= JOURNAL_EVERY_S)
        if not journal:
            _state['journal_skipped'] += 1
            return
        skipped, _state['journal_skipped'] = _state['journal_skipped'], 0
        _state['journal_at'] = now
    audit.record('auth.login', 'rate_limited', user=username[:64], auth='', status=429,
                 suppressed=(suppressed or None) if to_file else None,
                 message=CAP_MESSAGE if cap_mark else None,
                 journal_suppressed=skipped or None, to_file=to_file or cap_mark)


def counts():
    """Kľúče pre /api/zabbix: pokusy za posledných 5 min."""
    with _lock:
        now = time.monotonic()
        _trim(_failed, now, WINDOW_S)
        _trim(_blocked, now, WINDOW_S)
        return {'login_failed_5m': len(_failed), 'login_blocked_5m': len(_blocked)}


def reset():
    """Vynuluje stav (testy)."""
    with _lock:
        _failed.clear()
        _blocked.clear()
        _file_times.clear()
        _clients.clear()
        _state.update(cap_marked=None, journal_at=None, journal_skipped=0)
