"""Zdielane konstanty a validacia vstupov (bez zavislosti na Flasku)."""
import os
import re

# Stanza je nazov sekcie v pgbackrest.conf -- povolujeme len [A-Za-z0-9_-].
# Rovnaka whitelist validacia ako doteraz, len na jednom mieste (predtym
# 13x skopirovane `replace('-','').replace('_','').isalnum()`).
# fullmatch, nie match s `$`: `$` v Pythone pustí aj koncový '\n' ("abc\n").
_STANZA_RE = re.compile(r'[A-Za-z0-9_-]+')
_LABEL_RE = re.compile(r'[A-Za-z0-9_-]+')

BACKUP_TYPES = ('full', 'diff', 'incr')
SCHEDULE_TYPES = (*BACKUP_TYPES, 'verify')

# Format casu zobrazovany v UI (next_run a pod.)
UI_DATETIME_FMT = '%d. %m. %Y %H:%M:%S'


def is_valid_stanza(stanza):
    return isinstance(stanza, str) and bool(_STANZA_RE.fullmatch(stanza))


def is_valid_label(label):
    return isinstance(label, str) and bool(_LABEL_RE.fullmatch(label))


# Poznámka k manuálnej zálohe (pgbackrest --annotation=note=…): krátky text
# na jeden riadok. Ide ako jeden argument Popen (nie shell), ale do pgbackrest
# info a logov nemá čo pridávať nové riadky ani riadiace znaky.
NOTE_MAX = 120
_NOTE_BAD = re.compile(r'[\x00-\x1f\x7f]')


def clean_note(note):
    """Orezaná poznámka, '' ak žiadna, False ak je neplatná."""
    if note is None:
        return ''
    if not isinstance(note, str):
        return False
    note = note.strip()
    if len(note) > NOTE_MAX or _NOTE_BAD.search(note):
        return False
    return note


# ===== Prostredie stanzy =====
NONPROD_ENVS = ('test', 'devl', 'qa', 'ta')


# časť názvu (medzi - _ alebo číslicami) -> prostredie
_ENV_WORDS = {
    'p': 'prod', 'prod': 'prod', 'prd': 'prod', 'production': 'prod',
    't': 'test', 'test': 'test', 'tst': 'test',
    'd': 'devl', 'dev': 'devl', 'devl': 'devl',
    'q': 'qa', 'qa': 'qa', 'a': 'ta', 'ta': 'ta',
}


def detect_stanza_env(stanza):
    """Prostredie z názvu stanzy: prod / test / devl / qa / ta, inak 'nonprod'.

    Predvolene podľa slova v názve (prod-pg01, billing_test). Vlastná
    konvencia: STANZA_ENV_REGEX so skupinou, ktorej text je kľúč _ENV_WORDS
    (napr. `^srv([ptdqa])db`)."""
    pattern = os.environ.get('STANZA_ENV_REGEX', '').strip()
    if pattern:
        try:
            m = re.search(pattern, stanza, re.IGNORECASE)
            return _ENV_WORDS.get((m.group(1) or '').lower(), 'nonprod') if m else 'nonprod'
        except (re.error, IndexError):      # chybný regex alebo bez skupiny
            return 'nonprod'
    for word in re.split(r'[-_0-9]+', stanza.lower()):
        if len(word) > 1 and word in _ENV_WORDS:
            return _ENV_WORDS[word]
    return 'nonprod'
