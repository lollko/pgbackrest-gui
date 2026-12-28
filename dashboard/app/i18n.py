"""Jazyk rozhrania (SK/EN).

Zdrojový jazyk je slovenčina — slovenský text je zároveň kľúč prekladu.
Preklady: i18n_en.py (šablóny a hlášky servera) a static/js/i18n-en.js (JS a
výrazy Vue, `$t(…)` / `pbr.t(…)`). Úplnosť oboch stráži tests/test_i18n.py.

Jazyk si používateľ volí prepínačom, pamätá sa v cookie `pbr_lang`. Bez nej
(aj v odpovediach pre Zabbix a skripty) platí UI_LANG, predvolene angličtina.

Server logika (plánovač, audit, cache metrík) o jazyku nevie a píše slovensky;
do angličtiny sa preloží až odpoveď /api/* (`localize_response`). Audit a logy
tak ostávajú v jednom jazyku bez ohľadu na to, kto akciu spustil.
"""
import os
import re

from flask import has_request_context, request

from i18n_en import SERVER, TEMPLATES

LANGS = {'sk': 'SK', 'en': 'ENG'}       # kód -> popis v prepínači
COOKIE = 'pbr_lang'
# polia odpovedí /api/*, v ktorých server posiela slovenský text pre človeka
_FIELDS = {'error', 'output', 'message', 'reason', 'reasons', 'cause', 'hint', 'what',
           'next_run', 'next_run_str', 'cron', 'checks'}
# text od používateľa (dôvod údržby, poznámka k zálohe) sa neprekladá
_USER_TEXT = {'maintenance', 'annotation'}
_MAX_TEXT = 2000        # dlhší text je výstup pgbackrest (check/verify), nie hláška


def default_lang():
    """UI_LANG (sk | en); prázdna alebo neznáma hodnota = angličtina."""
    code = os.environ.get('UI_LANG', '').strip().lower()
    return code if code in LANGS else 'en'


def lang():
    """Jazyk aktuálnej požiadavky; mimo nej (plánovač) slovenčina."""
    if not has_request_context():
        return 'sk'
    code = request.cookies.get(COOKIE)
    return code if code in LANGS else default_lang()


def gettext(text):
    """Preklad textu šablóny ({% trans %} a {{ _('…') }}) do jazyka požiadavky."""
    return TEMPLATES.get(text, text) if lang() == 'en' else text


def _pattern(key):
    """Kľúč s {premennými} -> regex, ktorý ich z hotového textu vytiahne."""
    parts = re.split(r'\{(\w+)\}', key)
    return re.compile(''.join(re.escape(p) if i % 2 == 0 else f'(?P<{p}>.+?)' for i, p in enumerate(parts)), re.S)


# najviac pevného textu prvé — „{x}, vzdané po {n} pokusoch“ až po konkrétnejších
_PATTERNS = sorted(((_pattern(k), v) for k, v in SERVER.items() if '{' in k),
                   key=lambda p: -len(re.sub(r'\(\?P<\w+>\.\+\?\)', '', p[0].pattern)))


def to_english(text):
    """Hotová slovenská hláška servera po anglicky (neznáma ostane, ako je)."""
    if text in SERVER or len(text) > _MAX_TEXT:
        return SERVER.get(text, text)
    for rx, english in _PATTERNS:
        m = rx.fullmatch(text)
        if m:
            # premenná môže byť sama hláška (napr. dôvod vo „vzdané po … pokusoch“)
            values = {k: to_english(v) for k, v in m.groupdict().items()}
            return re.sub(r'\{(\w+)\}', lambda p, v=values: v[p[1]], english)
    return text


def localize(text):
    """Hláška servera v jazyku požiadavky."""
    return to_english(text) if text and lang() == 'en' else text


def _walk(node, translate=False):
    if isinstance(node, dict):
        # okno logu: jediný riadok býva hláška dashboardu („Súbor neexistuje: …“), nie log
        return {k: v if k in _USER_TEXT
                else _walk(v, translate or k in _FIELDS or (k == 'lines' and isinstance(v, list) and len(v) == 1))
                for k, v in node.items()}
    if isinstance(node, list):
        return [_walk(v, translate) for v in node]
    return to_english(node) if translate and isinstance(node, str) else node


def localize_response(response):
    """after_request: hlášky v JSON odpovedi /api/* do angličtiny."""
    if lang() == 'en' and request.path.startswith('/api/') and response.is_json:
        response.set_data(response.json_module.dumps(_walk(response.get_json())))
    return response
