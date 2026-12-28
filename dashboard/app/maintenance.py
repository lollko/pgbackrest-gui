"""Režim údržby stanzy — migrácia, odstávka DB, plánovaná práca na serveri.

Stanza v údržbe:
  * plánovač jej nespúšťa plánované, dobiehané ani opakované zálohy a verify
    (manuálna záloha z UI ide — admin ju spúšťa vedome),
  * v UI má štítok ÚDRŽBA a nepočíta sa medzi problémy ani do ikony v tabe,
  * /api/zabbix má per stanza maintenance=1 — triggery stanzy vtedy mlčia.

Údržba má vždy koniec (najviac MAX_DAYS). Plánovač ju po ňom sám ukončí a
zapíše do auditu, takže zabudnutá údržba nevypne zálohovanie natrvalo.

Súbor data/maintenance.json: {stanza: {since, until, reason, by}}. Zapisuje
web (zapnutie/vypnutie) aj plánovač (vypršanie) — preto pod flockom.
"""
import os
import time

import scheduler_ipc as ipc

MAINTENANCE_FILE = os.path.join(ipc.DATA_DIR, 'maintenance.json')
MAX_DAYS = 30
MAX_REASON = 200


def load():
    """Všetky záznamy vrátane vypršaných (tie odstraňuje expire())."""
    from scheduler_logic import _load_json  # noqa: PLC0415 -- cyklický import
    return _load_json(MAINTENANCE_FILE, dict)


def _save(data):
    from scheduler_logic import _write_json_atomic  # noqa: PLC0415
    _write_json_atomic(MAINTENANCE_FILE, data, indent=2)


def active(now=None):
    """{stanza: záznam} stanz, ktorým údržba práve platí."""
    now = now or time.time()
    return {s: e for s, e in load().items() if isinstance(e, dict) and (e.get('until') or 0) > now}


def get(stanza, now=None):
    """Záznam údržby stanzy, ak práve platí, inak None."""
    return active(now).get(stanza)


def start(stanza, until, reason='', user='', now=None):
    """Zapne (alebo predĺži/zmení) údržbu do `until` (ts). ValueError pri zlom čase."""
    now = now or time.time()
    if not until or until <= now:
        raise ValueError('koniec údržby musí byť v budúcnosti')
    if until > now + MAX_DAYS * 86400:
        raise ValueError(f'údržba najviac na {MAX_DAYS} dní')
    with ipc.locked(MAINTENANCE_FILE):
        data = load()
        prev = data.get(stanza) or {}
        data[stanza] = {'since': prev.get('since') if (prev.get('until') or 0) > now else int(now),
                        'until': int(until), 'reason': (reason or '').strip()[:MAX_REASON], 'by': user or ''}
        _save(data)
    return data[stanza]


def stop(stanza):
    """Ukončí údržbu stanzy. -> pôvodný záznam alebo None, ak v údržbe nebola."""
    with ipc.locked(MAINTENANCE_FILE):
        data = load()
        old = data.pop(stanza, None)
        if old is not None:
            _save(data)
    return old


def expire(now=None):
    """Job plánovača: odstráni vypršané údržby a zapíše ich do auditu."""
    import audit  # noqa: PLC0415
    now = now or time.time()
    with ipc.locked(MAINTENANCE_FILE):
        data = load()
        gone = {s: e for s, e in data.items() if not isinstance(e, dict) or (e.get('until') or 0) <= now}
        if not gone:
            return []
        for s in gone:
            data.pop(s)
        _save(data)
    for s, e in gone.items():
        audit.system('maintenance.expired', stanza=s, reason=(e or {}).get('reason') or None,
                     by=(e or {}).get('by') or None)
    return sorted(gone)


def register_job():
    """Kontrola vypršania každých 5 min."""
    from scheduler_logic import scheduler  # noqa: PLC0415
    scheduler.add_job(id='_maintenance_expire', func=expire, trigger='interval', minutes=5,
                      replace_existing=True, coalesce=True, max_instances=1)
