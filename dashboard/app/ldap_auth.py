"""Prihlásenie cez Active Directory (LDAPS).

Postup pri prihlásení:
  1. servisný účet (LDAP_BIND_DN) nájde používateľa podľa UPN — v tom istom
     filtri musí byť aktívny (nie vypnutý ani po dátume platnosti) a členom
     LDAP_ADMIN_GROUP_DN (aj cez vnorené skupiny, LDAP_MATCHING_RULE_IN_CHAIN);
  2. bind pod DN používateľa s jeho heslom — heslo overí AD (zamknutý účet,
     expirované heslo, zlé heslo = bind zlyhá).

Počas session sa každých LDAP_RECHECK_S (default 10 min) znova overí, či je
účet stále aktívny, nezamknutý a v skupine — vypnutie, zamknutie alebo
uplynutie platnosti účtu v AD odhlási používateľa aj z dashboardu, nie až po
vypršaní session.

Len LDAPS s overeným certifikátom (plain LDAP by posielal heslá čitateľne).
"""
import logging
import os
import ssl
import time

log = logging.getLogger('app')


def _env(name, default=''):
    return os.environ.get(name, default).strip()


def _read_file(path):
    """Obsah súboru (heslo servisného účtu) bez bielych znakov; chyba = ''."""
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().strip()
    except OSError as e:
        log.warning("LDAP: nepodarilo sa načítať %s: %s", path, e)
        return ''


LDAP_URLS = _env('LDAP_URL').split()            # viac DC oddelených medzerou
LDAP_BASE_DN = _env('LDAP_BASE_DN')
LDAP_BIND_DN = _env('LDAP_BIND_DN')
# heslo radšej zo súboru (ako hash hesla) — v environment by bolo čitateľné
# pre každého, kto vidí `systemctl show`
LDAP_BIND_PASSWORD = (_read_file(_env('LDAP_BIND_PASSWORD_FILE')) if _env('LDAP_BIND_PASSWORD_FILE')
                      else _env('LDAP_BIND_PASSWORD'))
LDAP_ADMIN_GROUP_DN = _env('LDAP_ADMIN_GROUP_DN')
LDAP_CA_FILE = _env('LDAP_CA_FILE') or None     # None = systémové CA (update-ca-certificates)
LDAP_UPN_SUFFIX = _env('LDAP_UPN_SUFFIX')       # "jan.novak" -> "jan.novak@<suffix>"
LDAP_TIMEOUT = int(_env('LDAP_TIMEOUT', '5'))
LDAP_RECHECK_S = int(_env('LDAP_RECHECK_S', '600'))

ENABLED = bool(LDAP_URLS)

# Protokol pre SSLContext — LDAPS tu aj v ldap_health.py. Nie
# ssl.create_default_context: od Pythonu 3.13 zapína VERIFY_X509_STRICT a ten
# odmietne aj certifikáty interného CA, ktoré dovtedy platili (napr. bez AKI) —
# do dashboardu by sa neprihlásil nikto. Reťaz k CA aj hostname sa overujú ďalej.
TLS_PROTOCOL = ssl.PROTOCOL_TLS_CLIENT
# Šifry ako Python z Debianu (default OpenSSL). Python mimo distribúcie môže mať
# kratší zoznam bez CBC-SHA1 a RSA výmeny kľúča — starší DC by sa nedohodol.
TLS_CIPHERS = 'DEFAULT:@SECLEVEL=2'

# userAccountControl / msDS-User-Account-Control-Computed bity
_UAC_DISABLED = 0x2
_UAC_LOCKOUT = 0x10
_UAC_PASSWORD_EXPIRED = 0x800000
_FILETIME_EPOCH_S = 11644473600                # 1601-01-01 -> 1970-01-01 (accountExpires)
_IN_CHAIN = '1.2.840.113556.1.4.1941'          # LDAP_MATCHING_RULE_IN_CHAIN (vnorené skupiny)
_BIT_AND = '1.2.840.113556.1.4.803'            # LDAP_MATCHING_RULE_BIT_AND

MAX_USERNAME = 256
MAX_PASSWORD = 1024


class LdapUnavailable(Exception):
    """AD nedostupné / zlá konfigurácia — nie zlé heslo."""


def config_errors():
    """Chýbajúca konfigurácia (prázdny zoznam = OK)."""
    if not ENABLED:
        return []
    missing = [n for n, v in (('LDAP_BASE_DN', LDAP_BASE_DN), ('LDAP_BIND_DN', LDAP_BIND_DN),
                              ('LDAP_BIND_PASSWORD(_FILE)', LDAP_BIND_PASSWORD),
                              ('LDAP_ADMIN_GROUP_DN', LDAP_ADMIN_GROUP_DN)) if not v]
    missing += [f'LDAP_URL {u} (len ldaps://)' for u in LDAP_URLS if not u.lower().startswith('ldaps://')]
    return missing


def escape_filter(value):
    """RFC 4515 — `*`, `(`, `)`, `\\`, NUL v hodnote filtra (inak LDAP injection)."""
    out = []
    for ch in value:
        if ch in '*()\\\x00':
            out.append(f'\\{ord(ch):02x}')
        else:
            out.append(ch)
    return ''.join(out)


def normalize_username(username):
    """UPN s malými písmenami; bez '@' doplní LDAP_UPN_SUFFIX. None = neplatné."""
    u = (username or '').strip().lower()
    if not u or len(u) > MAX_USERNAME or any(ord(c) < 32 for c in u):
        return None
    if '@' not in u:
        if not LDAP_UPN_SUFFIX:
            return None
        u = f'{u}@{LDAP_UPN_SUFFIX.lower()}'
    return u


def _active_admin_filter(extra):
    """LDAP filter: osoba, člen admin skupiny (aj vnorene) a účet nie je
    vypnutý ani po dátume platnosti; extra = ďalšia podmienka (napr. UPN).
    """
    # accountExpires: FILETIME (100 ns od roku 1601); chýba, 0 alebo 2^63-1 = nikdy
    now = (int(time.time()) + _FILETIME_EPOCH_S) * 10**7
    return (f'(&(objectCategory=person)(objectClass=user){extra}'
            f'(memberOf:{_IN_CHAIN}:={escape_filter(LDAP_ADMIN_GROUP_DN)})'
            f'(!(userAccountControl:{_BIT_AND}:={_UAC_DISABLED}))'
            f'(|(!(accountExpires=*))(accountExpires=0)(accountExpires>={now})))')


# --- ldap3 (izolované, v testoch sa nahrádza) ---
def tls_context():
    """Kontext pre vlastné TLS spojenie s DC — overuje rovnako ako _bind()."""
    ctx = ssl.SSLContext(TLS_PROTOCOL)          # CERT_REQUIRED + check_hostname
    ctx.set_ciphers(TLS_CIPHERS)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if LDAP_CA_FILE:
        ctx.load_verify_locations(LDAP_CA_FILE)
    else:
        ctx.load_default_certs()
    return ctx


def _bind(user, password):
    """Bind k prvému dostupnému DC -> (Connection alebo None pri zlých
    prihlasovacích údajoch). LdapUnavailable, keď nie je dostupný žiadny DC.

    Vlastný prechod DC namiesto ldap3 ServerPool — ten medzi kolami čaká
    POOLING_LOOP_TIMEOUT (10 s), takže pri výpadku AD by login visel ~11 s
    aj pri jedinom DC.
    """
    from ldap3 import Connection, Server, Tls  # noqa: PLC0415 -- ldap3 len keď je LDAP zapnuté
    from ldap3.core.exceptions import LDAPException  # noqa: PLC0415
    # TLS 1.2+ (Python z Debianu 12 by pustil aj 1.0); hostname certifikátu overí ldap3 po handshake
    # (check_hostname), CERT_REQUIRED = overená reťaz k CA
    tls = Tls(validate=ssl.CERT_REQUIRED, version=TLS_PROTOCOL, ciphers=TLS_CIPHERS, ca_certs_file=LDAP_CA_FILE,
              ssl_options=[ssl.OP_NO_TLSv1, ssl.OP_NO_TLSv1_1])
    errors = []
    for url in LDAP_URLS:
        try:
            c = Connection(Server(url, use_ssl=True, tls=tls, connect_timeout=LDAP_TIMEOUT),
                           user=user, password=password, receive_timeout=LDAP_TIMEOUT, read_only=True)
            if c.bind():
                return c
            c.unbind()
            return None                    # DC odpovedal: zlé meno/heslo, zamknutý, expirovaný
        except LDAPException as e:
            errors.append(f'{url}: {type(e).__name__}: {e}')
    raise LdapUnavailable('; '.join(errors) or 'LDAP_URL nie je nastavené')


def _service_search(base, flt, scope, attributes):
    """Hľadanie pod servisným účtom -> [dict(dn, attributes)]."""
    from ldap3 import BASE, SUBTREE  # noqa: PLC0415
    from ldap3.core.exceptions import LDAPException  # noqa: PLC0415
    c = _bind(LDAP_BIND_DN, LDAP_BIND_PASSWORD)
    if c is None:
        raise LdapUnavailable('servisný účet LDAP_BIND_DN sa nevie prihlásiť (heslo? zamknutý?)')
    try:
        c.search(base, flt, search_scope=BASE if scope == 'base' else SUBTREE,
                 attributes=attributes, size_limit=2)
        return [{'dn': e['dn'], 'attributes': e.get('attributes', {})}
                for e in c.response or [] if e.get('type') == 'searchResEntry']
    except LDAPException as e:
        raise LdapUnavailable(f'{type(e).__name__}: {e}') from e
    finally:
        c.unbind()


def _user_bind(dn, password):
    """True = heslo sedí; False = zlé heslo / zamknutý / expirovaný účet."""
    c = _bind(dn, password)
    if c is None:
        return False
    c.unbind()
    return True


# --- verejné API ---
def _find_member(upn):
    """Aktívny člen skupiny podľa UPN -> dict(user, dn, name), inak None."""
    found = _service_search(LDAP_BASE_DN, _active_admin_filter(f'(userPrincipalName={escape_filter(upn)})'),
                            'subtree', ['displayName', 'sAMAccountName'])
    if len(found) != 1:                    # neexistuje / vypnutý / po platnosti / nie je admin (neprezrádzame ktoré)
        return None
    attrs = found[0]['attributes']
    name = attrs.get('displayName') or attrs.get('sAMAccountName') or upn
    return {'user': upn, 'dn': found[0]['dn'], 'name': name if isinstance(name, str) else str(name)}


def authenticate(username, password):
    """-> dict(user, dn, name) pri úspechu, None pri zlom mene/hesle/nečlenovi.
    LdapUnavailable, keď AD nie je dostupné."""
    upn = normalize_username(username)
    # Prázdne heslo: AD berie bind s DN a bez hesla ako "unauthenticated bind"
    # a vráti ÚSPECH — bez tejto kontroly by sa dalo prihlásiť bez hesla.
    if not upn or not password or len(password) > MAX_PASSWORD:
        return None
    who = _find_member(upn)
    return who if who and _user_bind(who['dn'], password) else None


def authenticate_sso(upn):
    """Účet, ktorého totožnosť už overil Microsoft (oidc_client) — bez hesla, inak
    rovnaké podmienky ako authenticate(). Zámok a expirované heslo tu neodhalí
    bind, preto still_allowed()."""
    upn = normalize_username(upn)
    who = _find_member(upn) if upn else None
    if not who:
        return None
    allowed = still_allowed(who['dn'])
    if allowed is None:
        raise LdapUnavailable('kontrola účtu v AD zlyhala')
    return who if allowed else None


def still_allowed(dn):
    """Účet stále aktívny, v platnosti, nezamknutý, s platným heslom a v skupine?
    True / False; None = AD nedostupné (rozhodne volajúci)."""
    try:
        # base scope: msDS-User-Account-Control-Computed (zámok, expirované
        # heslo) AD počíta len pri base search
        found = _service_search(dn, _active_admin_filter(''), 'base', ['msDS-User-Account-Control-Computed'])
    except LdapUnavailable as e:
        log.warning("LDAP: kontrola účtu %s zlyhala: %s", dn, e)
        return None
    if len(found) != 1:
        return False
    computed = found[0]['attributes'].get('msDS-User-Account-Control-Computed') or 0
    try:
        computed = int(computed)
    except (TypeError, ValueError):
        computed = 0
    return not computed & (_UAC_LOCKOUT | _UAC_PASSWORD_EXPIRED)


def recheck_due(checked_at, now=None):
    return (now or time.time()) - (checked_at or 0) >= LDAP_RECHECK_S
