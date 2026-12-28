"""Spoločné pomôcky pre routy (parsovanie vstupu, chybové odpovede)."""
from flask import jsonify, request

from common import is_valid_stanza


def json_body():
    """JSON telo requestu ako dict ({} ak chyba alebo nie je objekt)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def stanza_arg(value):
    stanza = (value or '').strip()
    return stanza if is_valid_stanza(stanza) else None


def bad_stanza(as_output=False):
    """400 pre neplatnu stanzu. Endpointy s modalom v UI (check/verify) citaju
    {status, output}, ostatne {error}."""
    if as_output:
        return jsonify({"status": "ERROR", "output": "neplatný názov stanzy"}), 400
    return jsonify({"error": "neplatný názov stanzy"}), 400


def backup_repo_key(b):
    """Vráti repo kľúč zálohy. pgBackRest JSON nedáva na úroveň zálohy kľúč
    'repo' — repozitár je v b['database']['repo-key']. Starý kód čítal len
    b['repo'], takže stĺpec 'Repo' bol vždy prázdny."""
    repo = b.get("repo")
    key = repo.get("key") if isinstance(repo, dict) else repo
    if key is None:
        key = b.get("database", {}).get("repo-key")
    return key
