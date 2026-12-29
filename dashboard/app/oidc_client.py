"""Prihlásenie cez Microsoft (Entra ID) — OpenID Connect, Authorization Code + PKCE.

Entra ID povie len KTO sa prihlásil (vrátane MFA a Conditional Access). Či má
prístup a akú rolu, rozhoduje ako pri hesle AD skupina: volajúci dohľadá UPN cez
ldap_auth.authenticate_sso(). Bez funkčného LDAP preto SSO nejde.

  1. begin()    — adresa prihlásenia u Microsoftu + hodnota cookie so state,
                  nonce a PKCE verifierom;
  2. Microsoft vráti prehliadač na OIDC_REDIRECT_URI s ?code=&state=;
  3. complete() — overí state proti cookie, vymení code za id_token, overí jeho
                  podpis (JWKS), aud, iss, exp, nonce a tenant -> UPN.

Cookie viaže prihlásenie na prehliadač, ktorý ho začal: cudzí odkaz s code
útočníka neprejde. Predpona __Host- nedovolí podvrhnúť ju zo sesterskej
subdomény, preto netreba podpis ani stav na serveri (prežije reštart).

Token od Microsoftu sa nikam neukladá a do logu nejde. Konfigurácia je v súbore
OIDC_CONFIG_FILE (KEY=VALUE, vzor deploy/oidc.env.example); číta sa pri každej
zmene, reštart netreba. Zapína ho OIDC_ENABLED=1, bez neho je SSO vypnuté.
"""
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import NamedTuple
from urllib.parse import urlencode, urlsplit

import jwt
import requests

log = logging.getLogger('app')

AUTHORITY = "https://login.microsoftonline.com"
OIDC_CONFIG_FILE = os.environ.get("OIDC_CONFIG_FILE", "/etc/pgbrdashboard/oidc.env").strip()
OIDC_TIMEOUT = (3, 10)          # s: spojenie, odpoveď

FLOW_COOKIE = "__Host-oidc_flow"
FLOW_TTL_S = 600                 # toľko má človek na prihlásenie u Microsoftu
_CACHE_TTL_S = 6 * 3600          # metadata a kľúče tenantu (menia sa zriedka)
_GUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)

_lock = threading.Lock()
# na Microsoft čaká naraz najviac toľko vlákien webu — jeho výpadok nesmie zastaviť
# celú appku; ostatní dostanú hneď "unavailable"
_slots = threading.BoundedSemaphore(3)
# (podpis súboru, Config); naposledy zalogovaný stav; naposledy zalogovaná chyba čítania
_state = {"conf": (None, None), "logged": None, "unreadable": None}
_cache = {}                      # url -> (kedy, dokument)

# najčastejšie chyby Entra -> čo s nimi (len do logu)
_HINTS = {
    "AADSTS700016": "OIDC_CLIENT_ID v tenante neexistuje",
    "AADSTS7000215": "neplatný client secret (patrí tam Value, nie Secret ID)",
    "AADSTS7000222": "client secret expiroval, treba vygenerovať nový",
    "AADSTS50011": "OIDC_REDIRECT_URI sa nezhoduje s App registration",
    "AADSTS50105": "účet nie je aplikácii pridelený (Users and groups)",
    "AADSTS53003": "zablokovala to Conditional Access politika",
    "AADSTS65001": "chýba súhlas s oprávneniami aplikácie (admin consent)",
}


class OidcError(Exception):
    """kind = kód hlášky pre človeka (state | entra | token | unavailable);
    text výnimky je podrobnosť do logu, do prehliadača nejde."""

    def __init__(self, kind, detail):
        super().__init__(re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(detail))[:400])
        self.kind = kind


class Config(NamedTuple):
    enabled: str = ""            # prepínač: 1 = zapnuté
    tenant_id: str = ""          # Directory (tenant) ID — GUID
    client_id: str = ""          # Application (client) ID
    client_secret: str = ""
    # verejná adresa callbacku, znak po znaku ako v App registration (appka je za
    # proxy, z požiadavky sa spoľahlivo odvodiť nedá)
    redirect_uri: str = ""
    prompt: str = ""             # napr. select_account; prázdne = bez pýtania
    proxy: str = ""              # keď server ide na internet cez proxy

    @property
    def on(self):
        """Prepínač OIDC_ENABLED."""
        return self.enabled.lower() in ("1", "true", "yes", "on")


def cfg():
    """Aktuálna konfigurácia. Nečitateľný súbor = vypnuté, do logu ide raz pri zmene."""
    problem = None
    try:
        conf = _read_cfg()
    except FileNotFoundError:
        conf = Config()
    except (OSError, ValueError) as e:
        conf, problem = Config(), type(e).__name__
    if problem and problem != _state["unreadable"]:
        log.warning("SSO: nepodarilo sa načítať %s: %s", OIDC_CONFIG_FILE, problem)
    _state["unreadable"] = problem
    return conf


def _read_cfg():
    """Súbor sa číta znova, len keď sa zmenil."""
    st = os.stat(OIDC_CONFIG_FILE)
    sig = (OIDC_CONFIG_FILE, st.st_ino, st.st_mtime_ns, st.st_size)
    known, conf = _state["conf"]
    if known == sig:
        return conf
    with open(OIDC_CONFIG_FILE, encoding="utf-8") as f:
        pairs = dict(line.strip().split("=", 1) for line in f if line.startswith("OIDC_") and "=" in line)
    values = {k: pairs.get("OIDC_" + k.upper(), "").strip().strip("\"'") for k in Config._fields}
    values["tenant_id"] = values["tenant_id"].lower()
    conf = Config(**values)
    _state["conf"] = (sig, conf)
    return conf


def config_errors():
    """Čo v konfigurácii chýba alebo je zle (prázdny zoznam = OK alebo vypnuté)."""
    c = cfg()
    if not c.on:
        return []
    errors = []
    # len konkrétny tenant: "common"/"organizations" by pustili účty cudzích firiem
    if not _GUID.fullmatch(c.tenant_id):
        errors.append("OIDC_TENANT_ID (GUID tenantu)")
    if not c.client_id:
        errors.append("OIDC_CLIENT_ID")
    if not c.client_secret:
        errors.append("OIDC_CLIENT_SECRET")
    if not c.redirect_uri.startswith("https://") or not c.redirect_uri.endswith("/callback"):
        errors.append("OIDC_REDIRECT_URI (https://…/callback)")
    return errors


def active(ldap_on):
    """Dá sa prihlásiť cez Microsoft? Stav ide do logu len pri zmene."""
    c, errors = cfg(), config_errors()
    if c.on and not ldap_on:
        errors.append("funkčné LDAP prihlásenie")
    state = (c.on, tuple(errors), c.tenant_id, c.redirect_uri)
    if state != _state["logged"]:
        if errors:
            log.error("Prihlásenie cez Microsoft VYPNUTÉ — chýba/zlá konfigurácia: %s", ", ".join(errors))
        elif c.on:
            log.info("Prihlásenie cez Microsoft zapnuté (tenant %s, %s)", c.tenant_id, c.redirect_uri)
        elif _state["logged"]:
            log.info("Prihlásenie cez Microsoft vypnuté")
        _state["logged"] = state
    return c.on and not errors


def start_url():
    """Adresa začiatku prihlásenia na tom istom hoste ako callback — cookie by sa
    inak pri GUI otvorenom cez IP alebo iný port k callbacku nedostala."""
    return cfg().redirect_uri.removesuffix("/callback") + "/start"


# --- sieť (izolované, v testoch sa nahrádza) ---
def _http(method, url, data=None):
    """-> (HTTP status, JSON dict). Nedostupné / nie JSON / obsadené = OidcError."""
    if not _slots.acquire(blocking=False):
        raise OidcError("unavailable", f"{urlsplit(url).netloc}: priveľa súbežných požiadaviek")
    try:
        r = requests.request(method, url, data=data, timeout=OIDC_TIMEOUT, allow_redirects=False,
                             proxies={"https": cfg().proxy} if cfg().proxy else None)
        body = r.json()
    except (requests.RequestException, ValueError) as e:
        raise OidcError("unavailable", f"{urlsplit(url).netloc}: {type(e).__name__}: {e}") from e
    finally:
        _slots.release()
    if not isinstance(body, dict):
        raise OidcError("unavailable", f"{urlsplit(url).netloc}: neočakávaná odpoveď")
    return r.status_code, body


def _get_cached(url, refresh=False):
    with _lock:
        hit = _cache.get(url)
    if hit and not refresh and time.time() - hit[0] < _CACHE_TTL_S:
        return hit[1]
    status, body = _http("GET", url)
    if status != 200:
        raise OidcError("unavailable", _entra_error(body) or f"{url}: HTTP {status}")
    with _lock:
        _cache[url] = (time.time(), body)
    return body


def _metadata(key):
    value = _get_cached(f"{AUTHORITY}/{cfg().tenant_id}/v2.0/.well-known/openid-configuration").get(key)
    if not value:
        raise OidcError("unavailable", f"metadata tenantu neobsahujú {key}")
    return value


def _entra_error(body):
    text = " ".join(str(body.get(k) or "") for k in ("error", "error_description")).strip()
    hint = next((h for code, h in _HINTS.items() if re.search(rf"{code}\b", text)), "")
    return f"{hint} — {text}" if hint else text


def _signing_key(id_token):
    kid = jwt.get_unverified_header(id_token).get("kid")
    for refresh in (False, True):          # druhý pokus: kľúče sa mohli práve vymeniť
        for key in _get_cached(_metadata("jwks_uri"), refresh).get("keys", []):
            if kid and key.get("kid") == kid:
                return jwt.PyJWK.from_dict(key, algorithm="RS256").key
    raise OidcError("token", "podpisový kľúč id_tokenu nie je medzi kľúčmi tenantu")


# --- verejné API ---
def begin(next_url=""):
    """-> (adresa prihlásenia u Microsoftu, hodnota cookie FLOW_COOKIE)."""
    c = cfg()
    flow = {"state": secrets.token_urlsafe(32), "nonce": secrets.token_urlsafe(32),
            "verifier": secrets.token_urlsafe(64), "next": next_url[:1000]}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow["verifier"].encode()).digest()).decode().rstrip("=")
    params = {"client_id": c.client_id, "response_type": "code", "response_mode": "query",
              "redirect_uri": c.redirect_uri, "scope": "openid profile",
              "state": flow["state"], "nonce": flow["nonce"],
              "code_challenge": challenge, "code_challenge_method": "S256"}
    if c.prompt:
        params["prompt"] = c.prompt
    cookie = base64.urlsafe_b64encode(json.dumps(flow).encode()).decode().rstrip("=")
    return f"{_metadata('authorization_endpoint')}?{urlencode(params)}", cookie


def _read_flow(cookie):
    try:
        flow = json.loads(base64.urlsafe_b64decode(cookie + "=" * (-len(cookie) % 4)))
        if (all(isinstance(flow[k], str) for k in ("state", "nonce", "verifier", "next")) and flow["nonce"]
                and all(flow[k].isascii() for k in ("state", "nonce", "verifier"))):
            return flow
    except (ValueError, KeyError, TypeError, RecursionError, binascii.Error):
        pass
    raise OidcError("state", "chýbajúca alebo poškodená cookie prihlásenia")


def complete(cookie, state, code, error="", error_description=""):
    """Návrat od Microsoftu -> (UPN malými písmenami, next_url). Inak OidcError."""
    flow = _read_flow(cookie or "")
    if not state or not state.isascii() or not hmac.compare_digest(flow["state"], state):
        raise OidcError("state", "state sa nezhoduje s cookie")
    if error:                              # zrušené človekom, nepridelený účet, Conditional Access…
        raise OidcError("entra", _entra_error({"error": error, "error_description": error_description}))
    if not code:
        raise OidcError("state", "chýba code")
    c = cfg()
    status, body = _http("POST", _metadata("token_endpoint"), {
        "client_id": c.client_id, "client_secret": c.client_secret,
        "grant_type": "authorization_code", "code": code,
        "redirect_uri": c.redirect_uri, "code_verifier": flow["verifier"]})
    if status != 200 or not body.get("id_token"):
        raise OidcError("token", _entra_error(body) or f"token endpoint: HTTP {status}")
    return _verified_upn(body["id_token"], flow["nonce"]), flow["next"]


def _verified_upn(id_token, nonce):
    """Overí id_token a vráti UPN."""
    c = cfg()
    try:
        claims = jwt.decode(id_token, _signing_key(id_token), algorithms=["RS256"],
                            audience=c.client_id, issuer=_metadata("issuer"), leeway=60,
                            options={"require": ["exp", "iat", "aud", "iss", "sub"]})
    except jwt.PyJWTError as e:
        raise OidcError("token", f"id_token neprešiel overením: {type(e).__name__}: {e}") from e
    tid = str(claims.get("tid") or "").lower()
    if tid != c.tenant_id:
        raise OidcError("token", "id_token je z iného tenantu")
    if not hmac.compare_digest(str(claims.get("nonce") or "").encode(), nonce.encode()):
        raise OidcError("token", "nonce sa nezhoduje")
    # hosť v tenante (idp = jeho domovský tenant alebo live.com): meno mu nepridelila
    # naša firma, nesmie sa párovať s AD
    idp = str(claims.get("idp") or "").lower()
    if idp and tid not in idp:
        raise OidcError("token", "hosťovský účet (B2B) nemá prístup")
    # len preferred_username (UPN); claim email si v niektorých tenantoch nastaví
    # používateľ sám. Bez '@' by ldap_auth doplnil firemnú doménu.
    upn = str(claims.get("preferred_username") or "").strip().lower()
    if "@" not in upn:
        raise OidcError("token", "id_token neobsahuje UPN (preferred_username)")
    return upn
