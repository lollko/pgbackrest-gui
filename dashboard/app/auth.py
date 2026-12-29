"""Prihlásenie (Microsoft, session formulár: AD cez LDAPS + núdzový lokálny účet),
Zabbix token a dekorátory pre routy."""
import functools
import hmac
import logging
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from flask import Blueprint, Response, current_app, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

import audit
import i18n
import ldap_auth
import login_guard
import oidc_client
import revoked_sessions
from extensions import client_ip, failed_login, limiter, login_rate_key

log = logging.getLogger('app')
bp = Blueprint('auth', __name__)


def _read_secret_file(path):
    """Obsah súboru s tajomstvom (hash hesla, token) bez bielych znakov; chyba = ''."""
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().strip()
    except OSError as e:
        log.warning("Nepodarilo sa nacitat secret subor %s: %s", path, e)
        return ''


DASHBOARD_USER = os.environ.get('DASHBOARD_USER', 'admin')

# Hash hesla -- preferuje sa SUBOR (DASHBOARD_PASSWORD_HASH_FILE): scrypt hash
# obsahuje '$', ktoré v env premennej ľahko niečo zinterpoluje (kedysi Docker
# Compose, dnes napr. shell pri ručnom exporte).
_hash_file = os.environ.get('DASHBOARD_PASSWORD_HASH_FILE', '').strip()
DASHBOARD_PASSWORD_HASH = (_read_secret_file(_hash_file) if _hash_file
                           else os.environ.get('DASHBOARD_PASSWORD_HASH', '').strip())

# AD (LDAP_URL) je hlavné prihlásenie; lokálny DASHBOARD_USER + hash ostáva ako
# núdzový účet (break-glass), keď AD nie je dostupné — každé použitie sa loguje.
# Vypnutie: zmazať dashboard_pass.hash (resp. DASHBOARD_PASSWORD_HASH_FILE).
_LDAP_ERRORS = ldap_auth.config_errors()
LDAP_ON = ldap_auth.ENABLED and not _LDAP_ERRORS
if _LDAP_ERRORS:
    log.error("LDAP prihlásenie VYPNUTÉ — chýba/zlá konfigurácia: %s", ', '.join(_LDAP_ERRORS))
elif LDAP_ON:
    log.info("LDAP prihlásenie zapnuté (%s, skupina %s)", ' '.join(ldap_auth.LDAP_URLS),
             ldap_auth.LDAP_ADMIN_GROUP_DN)


# Prihlásenie cez Microsoft: Entra ID overí totožnosť, prístup dáva tá
# istá AD skupina ako pri hesle — bez LDAP preto SSO nejde.
def sso_on():
    """Prihlásenie cez Microsoft zapnuté? Prepínač OIDC_ENABLED, mení sa bez reštartu."""
    return oidc_client.active(LDAP_ON)


AUTH_CONFIGURED = LDAP_ON or bool(DASHBOARD_PASSWORD_HASH)
if not AUTH_CONFIGURED:
    log.warning(
        "Nie je nastavené LDAP ani DASHBOARD_PASSWORD_HASH -- VSETKY prihlasenia budu "
        "odmietnute (503). Nastav LDAP_* alebo hash v dashboard_pass.hash a restartuj."
    )

ZABBIX_API_TOKEN = os.environ.get('ZABBIX_API_TOKEN', '')
# ?token= v URL končí v access logoch HAProxy/gunicornu, preto je predvolene
# vypnutý. Template posiela hlavičku X-Auth-Token.
ZABBIX_ALLOW_QUERY_TOKEN = os.environ.get('ZABBIX_ALLOW_QUERY_TOKEN', '0').strip().lower() in ('1', 'true', 'yes')


def _ct_equal(a, b):
    """Konstantny cas aj pre ne-ASCII vstup (hmac.compare_digest na str s
    ne-ASCII znakmi vyhodi TypeError -> predtym HTTP 500)."""
    return hmac.compare_digest(a.encode('utf-8'), b.encode('utf-8'))


def _session_end():
    """Čas (ts), keď session skončí: SESSION_LIFETIME_H od prihlásenia, nie od
    poslednej požiadavky — otvorená karta by ju inak predlžovala donekonečna."""
    return session.get('login_at', 0) + current_app.permanent_session_lifetime.total_seconds()


def _local_hash_mark():
    """Odtlačok hashu lokálneho hesla v session — zmena hesla ukončí staré session."""
    key = str(current_app.secret_key).encode()
    return hmac.new(key, DASHBOARD_PASSWORD_HASH.encode(), 'sha256').hexdigest()[:16]


def _session_alive():
    """Prihlásená, neodhlásená a nevypršaná (bez kontroly účtu)."""
    return bool(session.get('authenticated') and time.time() < _session_end()
                and not revoked_sessions.is_revoked(session.get('sid')))


def _session_valid():
    """Session platí a účet tiež. AD účet sa každých LDAP_RECHECK_S znova overí
    (vypnutý / zamknutý / mimo skupiny v AD = odhlásenie, nie až po vypršaní
    session)."""
    if not _session_alive():
        return False
    if session.get('auth') == 'ldap':
        if not LDAP_ON:
            return False
        if ldap_auth.recheck_due(session.get('checked_at')):
            ok = ldap_auth.still_allowed(session.get('dn', ''))
            if ok is False:
                log.warning("Odhlásený %s — účet v AD vypnutý, zamknutý alebo mimo skupiny", session.get('user'))
                audit.record('auth.revoked', 'denied', reason='účet v AD vypnutý, zamknutý alebo mimo skupiny')
                return False
            # None = AD nedostupné: session ostáva, ďalší pokus o 60 s
            # (nie pri každej požiadavke — každá by čakala na timeout)
            session['checked_at'] = time.time() if ok else time.time() - ldap_auth.LDAP_RECHECK_S + 60
        return True
    # lokálny účet — len kým je nastavený ten istý hash ako pri prihlásení
    return bool(DASHBOARD_PASSWORD_HASH) and session.get('hash_mark') == _local_hash_mark()


def login_required(f):
    """Session-based prihlasenie (formular + cookie).
    Pre HTML stranky presmeruje na /login, pre /api/* vracia 401 JSON."""
    @functools.wraps(f)
    def decorated_function(*args, **kwargs):
        """Neprihlásený: /api/* dostane 401 JSON, stránka presmerovanie na /login."""
        if not AUTH_CONFIGURED:
            if request.path.startswith('/api/'):
                return jsonify({"error": "Autentifikácia nie je nakonfigurovaná na serveri"}), 503
            return Response(i18n.localize('Autentifikácia nie je nakonfigurovaná na serveri '
                                          '(chyba LDAP konfigurácia aj hash hesla).'), 503,
                            {'Content-Type': 'text/plain; charset=utf-8'})
        if not _session_valid():
            # hláška o zrušenom prístupe len pri AD účte, nie po vypršaní/odhlásení
            revoked = session.get('auth') == 'ldap' and _session_alive()
            session.clear()
            if request.path.startswith('/api/'):
                return jsonify({"error": "Prihlásenie je potrebné"}), 401
            return redirect(url_for('auth.login_page', next=request.path, **({'expired': 1} if revoked else {})))
        return f(*args, **kwargs)
    return decorated_function


def _zabbix_token_valid():
    """Token v hlavičke X-Auth-Token (s ZABBIX_ALLOW_QUERY_TOKEN=1 aj ?token=), konštantný čas."""
    supplied = request.headers.get('X-Auth-Token') or (
        request.args.get('token', '') if ZABBIX_ALLOW_QUERY_TOKEN else '')
    return bool(ZABBIX_API_TOKEN and supplied and _ct_equal(supplied, ZABBIX_API_TOKEN))


def may_see_details():
    """Prihlásený používateľ alebo platný token — pre endpointy, ktoré ostatným
    vrátia len stručnú odpoveď (/api/health)."""
    return _zabbix_token_valid() or (AUTH_CONFIGURED and _session_valid())


def zabbix_token_required(f):
    """Token pre monitoring endpointy (_zabbix_token_valid)."""
    @functools.wraps(f)
    def decorated_function(*args, **kwargs):
        """Bez platného tokenu 401; token sa porovnáva v konštantnom čase."""
        if not ZABBIX_API_TOKEN:
            return jsonify({"error": "ZABBIX_API_TOKEN nie je nastavený na serveri"}), 503
        if not _zabbix_token_valid():
            return jsonify({"error": "neplatný alebo chýbajúci token"}), 401
        return f(*args, **kwargs)
    return decorated_function


def safe_next(target):
    """Len relativna cesta v ramci appky. Predtym stacilo startswith('/'),
    takze //evil.example (protocol-relative URL) presmeroval na cudziu domenu.
    Riadiace znaky do hlavicky Location nepatria (redirect by spadol)."""
    if not target or not target.startswith('/') or target.startswith(('//', '/\\')) \
            or re.search(r'[\x00-\x1f\x7f-\x9f]', target):
        return url_for('index')
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return url_for('index')
    return target


def _local_login(username, password):
    """Overí lokálny (núdzový) účet z DASHBOARD_USER / hash hesla."""
    # Obe kontroly vzdy (bez short-circuit) -> cas odpovede neprezradi, ci sedelo meno.
    user_ok = _ct_equal(username, DASHBOARD_USER)
    pass_ok = bool(DASHBOARD_PASSWORD_HASH) and check_password_hash(DASHBOARD_PASSWORD_HASH, password)
    return user_ok and pass_ok


def _start_session(**fields):
    """Nová session po úspešnom prihlásení (fields: user, auth, name, …)."""
    # Nova session po prihlaseni (ochrana proti session fixation)
    session.clear()
    # sid: krátke ID session v každom zázname auditu (prihlásenie -> akcie ->
    # odhlásenie sa dajú spárovať)
    session.update(authenticated=True, sid=secrets.token_hex(8), login_at=time.time(), **fields)
    session.permanent = True


def _try_login(username, password):
    """-> (presmerovanie alebo None, chybová hláška)."""
    ip = client_ip()
    if not AUTH_CONFIGURED:
        return None, 'Autentifikácia nie je nakonfigurovaná na serveri.'
    if DASHBOARD_PASSWORD_HASH and _ct_equal(username, DASHBOARD_USER):
        if not _local_login(username, password):
            return None, None
        # break_glass v session -> príznak dostane každý záznam auditu tejto
        # session (predtým len samotné prihlásenie)
        _start_session(auth='local', user=DASHBOARD_USER, name=DASHBOARD_USER, break_glass=LDAP_ON,
                       hash_mark=_local_hash_mark())
        if LDAP_ON:
            log.warning("BREAK-GLASS: prihlásenie lokálnym účtom %s z %s", DASHBOARD_USER, ip)
        else:
            log.info("Prihlásenie %s (lokálny účet) z %s", DASHBOARD_USER, ip)
        audit.record('auth.login', 'ok')
        return redirect(safe_next(request.args.get('next'))), None
    if not LDAP_ON:
        _local_login(username, password)          # rovnaký čas odpovede aj pre zlé meno
        return None, None
    try:
        who = ldap_auth.authenticate(username, password)
    except ldap_auth.LdapUnavailable as e:
        log.error("LDAP nedostupné pri prihlásení %r: %s", username[:64], e)
        audit.record('auth.login', 'error', user=username[:64], auth='ldap', message='AD nedostupné')
        return None, 'Active Directory je nedostupné — skús neskôr (alebo núdzový lokálny účet).'
    if not who:
        return None, None
    _start_session(auth='ldap', user=who['user'], name=who['name'], dn=who['dn'], checked_at=time.time())
    log.info("Prihlásenie %s (AD) z %s", who['user'], ip)
    audit.record('auth.login', 'ok')
    return redirect(safe_next(request.args.get('next'))), None


@bp.route('/login', methods=['GET', 'POST'])
# rátajú sa len neúspešné pokusy; kľúč = skutočná IP klienta (TRUSTED_PROXIES)
@limiter.limit('10 per minute', methods=['POST'], key_func=login_rate_key, deduct_when=failed_login)
@limiter.limit('30 per minute', methods=['POST'], key_func=client_ip, deduct_when=failed_login)
def login_page():
    """GET = prihlasovací formulár, POST = pokus o prihlásenie (AD alebo lokálny účet)."""
    error = None
    if request.method == 'POST':
        username = request.form.get('username', '')
        resp, error = _try_login(username, request.form.get('password', ''))
        if resp:
            return resp
        if error is None:
            current_app.logger.warning("Neuspesne prihlasenie (user=%r) z %s",
                                       username[:64], client_ip())
            audit.record('auth.login', 'denied', user=username[:64], auth='')
            login_guard.failed()
            error = ('Nesprávne meno alebo heslo, alebo účet nemá prístup.' if LDAP_ON
                     else 'Nesprávne meno alebo heslo.')
    elif request.args.get('expired'):
        error = 'Prístup bol ukončený — účet v AD je vypnutý, zamknutý alebo nemá oprávnenie.'
    elif request.args.get('sso'):
        error = _SSO_ERRORS.get(request.args['sso'], _SSO_ERRORS['token'])
    return render_login(error)


def render_login(error=None):
    """Prihlasovací formulár s chybou — aj pre odpoveď 429 (app.ratelimit_handler)."""
    return render_template('login.html', error=error, ldap_on=LDAP_ON,
                           upn_suffix=ldap_auth.LDAP_UPN_SUFFIX,
                           sso_url=oidc_client.start_url() if sso_on() else None)


# --- prihlásenie cez Microsoft (Entra ID) — postup v oidc_client.py ---

# kód výsledku -> hláška na /login; podrobnosť je len v logu a audite
_SSO_ERRORS = {
    'state': 'Prihlásenie cez Microsoft vypršalo alebo bolo prerušené — skús to znova.',
    'entra': 'Microsoft prihlásenie nepovolil alebo bolo zrušené.',
    'token': 'Prihlásenie cez Microsoft sa nepodarilo overiť — podrobnosti sú v logu servera.',
    'unavailable': 'Prihlásenie cez Microsoft je teraz nedostupné — použi meno a heslo.',
    'ad': 'Active Directory je nedostupné — skús neskôr (alebo núdzový lokálny účet).',
    'denied': 'Účet nemá prístup do dashboardu.',
}


def _sso_redirect(target):
    resp = redirect(target)
    resp.delete_cookie(oidc_client.FLOW_COOKIE, secure=True, httponly=True, samesite='Lax')
    return resp


def _sso_failed(kind):
    return _sso_redirect(url_for('auth.login_page', sso=kind))


@bp.route('/oidc/start')
@limiter.limit('20 per minute', key_func=client_ip)
def oidc_start():
    """Presmeruje na prihlásenie u Microsoftu."""
    if not sso_on():
        return _sso_failed('unavailable')
    try:
        url, flow = oidc_client.begin(safe_next(request.args.get('next')))
    except oidc_client.OidcError as e:
        log.error("SSO: začiatok prihlásenia zlyhal: %s", e)
        return _sso_failed(e.kind)
    resp = redirect(url)
    # vlastná cookie, nie session: tú by zmazala iná karta s vypršaným prihlásením
    resp.set_cookie(oidc_client.FLOW_COOKIE, flow, max_age=oidc_client.FLOW_TTL_S,
                    secure=True, httponly=True, samesite='Lax')
    return resp


@bp.route('/oidc/callback')
@limiter.limit('20 per minute', key_func=client_ip)
def oidc_callback():
    """Návrat od Microsoftu: overí totožnosť, prístup dá členstvo v AD skupine.
    Session je rovnaká ako pri AD hesle vrátane priebežnej kontroly účtu."""
    if not sso_on():
        return _sso_failed('unavailable')
    args = request.args
    try:
        upn, target = oidc_client.complete(
            request.cookies.get(oidc_client.FLOW_COOKIE), args.get('state', ''), args.get('code', ''),
            args.get('error', ''), args.get('error_description', ''))
    except oidc_client.OidcError as e:
        log.warning("SSO: prihlásenie z %s zlyhalo (%s): %s", client_ip(), e.kind, e)
        if e.kind != 'state':          # state = stará karta alebo cudzí odkaz, nie pokus o prihlásenie
            # totožnosť nie je overená: len journal (inak by sa dal zaplaviť audit.jsonl) a nie
            # login_guard — ten ráta hádanie hesiel, cudzí by vyvolal falošný alarm v Zabbixe
            audit.record('auth.login', 'denied', user='', auth='ldap', method='microsoft', message=str(e),
                         to_file=False)
        return _sso_failed(e.kind)
    try:
        who = ldap_auth.authenticate_sso(upn)
    except ldap_auth.LdapUnavailable as e:
        log.error("LDAP nedostupné pri prihlásení cez Microsoft %r: %s", upn[:64], e)
        audit.record('auth.login', 'error', user=upn[:64], auth='ldap', method='microsoft',
                     message='AD nedostupné')
        return _sso_failed('ad')
    if not who:
        log.warning("SSO: %r overený v Entra ID, ale bez prístupu (AD skupina, vypnutý, zamknutý)", upn[:64])
        audit.record('auth.login', 'denied', user=upn[:64], auth='ldap', method='microsoft')
        login_guard.failed()
        return _sso_failed('denied')
    _start_session(auth='ldap', user=who['user'], name=who['name'], dn=who['dn'], checked_at=time.time())
    log.info("Prihlásenie %s (Microsoft) z %s", who['user'], client_ip())
    audit.record('auth.login', 'ok', method='microsoft')
    return _sso_redirect(safe_next(target))


@bp.route('/logout')
def logout():
    """Zneplatní session na serveri, zapíše odhlásenie do auditu a vráti na prihlásenie."""
    if _session_alive():               # nie stará, už odhlásená cookie
        log.info("Odhlásenie %s", session.get('user'))
        audit.record('auth.logout', 'ok')
        revoked_sessions.revoke(session['sid'], _session_end())
    session.clear()
    return redirect(url_for('auth.login_page'))
