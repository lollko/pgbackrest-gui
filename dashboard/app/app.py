"""pgBackRest Dashboard — Flask aplikácia (gunicorn: `app:app`).

Tu je len zostavenie appky: konfigurácia, bezpečnostné hlavičky, CSRF, HTML
stránky a registrácia blueprintov. Routy sú v routes_*.py, prihlásenie v
auth.py, logika v *_logic.py.
"""
import logging
import os
from datetime import timedelta
from urllib.parse import urlsplit

from flask import Flask, jsonify, redirect, render_template, request, session

import audit
import auth
import i18n
import login_guard
import routes_api
import routes_schedules
import routes_server
import routes_zabbix
import scheduler_ipc
import scheduler_runtime
import service_log
from auth import login_required
from common import is_valid_stanza
from extensions import limiter
from scheduler_logic import auto_plans_enabled
from version import APP_VERSION, VERSION_INFO

app = Flask(__name__)

# Flask app.logger ma defaultne WARNING -> info hlasky (AUTO_SCHEDULE, reconcile)
# by nebolo vidno v logoch. Posunieme na INFO.
app.logger.setLevel(logging.INFO)
# Aj do /var/log/pgbrdashboard/app.log (vrátane AUDIT riadkov) — popri
# journale. Až po prvom prístupe k app.logger: Flask pridá svoj stderr handler,
# len ak logger ešte žiadny nemá.
service_log.attach(app.logger, 'app.log')
service_log.attach(audit.log, 'app.log')


# --- Povinná konfigurácia ---
def _require_env(name):
    v = os.environ.get(name)
    if not v:
        raise RuntimeError(
            f"Chýba povinná premenná prostredia '{name}'. Nastav ju v environment "
            f"súbore — appka sa zámerne nespustí bez nej."
        )
    return v


def _env_flag(name, default):
    return os.environ.get(name, default).strip().lower() in ('1', 'true', 'yes')


app.secret_key = _require_env('SECRET_KEY')
app.config.update(
    # AD účty sa aj tak overujú každých 10 min (ldap_auth.LDAP_RECHECK_S);
    # predtým 7 dní
    PERMANENT_SESSION_LIFETIME=timedelta(hours=int(os.environ.get('SESSION_LIFETIME_H', '12'))),
    SESSION_COOKIE_HTTPONLY=True,
    # Lax: session cookie sa neposle pri cross-site POST (zakladna CSRF ochrana).
    SESSION_COOKIE_SAMESITE='Lax',
    # Dashboard je za HAProxy s TLS -> cookie len cez HTTPS. Pre priamy
    # pristup cez http://host:8080 (napr. test) nastav SESSION_COOKIE_SECURE=0.
    SESSION_COOKIE_SECURE=_env_flag('SESSION_COOKIE_SECURE', '1'),
)

# AUTO_SCHEDULE_NEW_STANZAS=1 (auto plány pre nové stanzy + čistenie sirotkov
# každých 5 min) rieši scheduler_runtime.start — v tom procese, ktorý plánuje.

limiter.init_app(app)

# {% trans %}…{% endtrans %} a _('…') v šablónach; odsadenie a zalomenie riadkov
# textu nie je súčasť kľúča prekladu
app.jinja_env.add_extension('jinja2.ext.i18n')
app.jinja_env.policies['ext.i18n.trimmed'] = True
app.jinja_env.install_gettext_callables(i18n.gettext, lambda s, p, n: i18n.gettext(s if n == 1 else p))


app.logger.info("pgBackRest Dashboard v%s (%s)", APP_VERSION, VERSION_INFO.get('package') or 'bez balíčka')


@app.context_processor
def inject_version():
    """Premenné pre všetky šablóny: verzia v hlavičke a prihlásený používateľ."""
    # verzia v hlavičke každej stránky (base.html, login.html)
    return {'app_version': APP_VERSION, 'auto_plans': auto_plans_enabled(), 'version_info': VERSION_INFO,
            'current_user': session.get('name') or session.get('user') or '',
            'current_auth': session.get('auth', ''),
            'lang': i18n.lang(), 'langs': i18n.LANGS, 'localize': i18n.localize}


@app.url_defaults
def static_cache_bust(endpoint, values):
    """Pridá ?v=<balík> ku každému url_for('static', …)."""
    # /static/js/index.js?v=<balík> — po deployi si prehliadač stiahne nový JS;
    # inak nová šablóna beží so starým JS z cache
    if endpoint == 'static' and 'v' not in values:
        values['v'] = VERSION_INFO.get('package') or APP_VERSION


@app.errorhandler(429)
def ratelimit_handler(_e):
    # zablokované prihlásenie do auditu a pre Zabbix
    if request.endpoint == 'auth.login_page' and request.method == 'POST':
        login_guard.blocked(request.form.get('username', ''))
    # prihlasovací formulár dostane HTML stránku, nie surový JSON;
    # limity prihlásenia sú „za minútu“ -> Retry-After 60
    if request.endpoint == 'auth.login_page':
        # GET narazí len na predvolený limit (200/min) — tam nejde o zlé heslá
        error = ('Príliš veľa neúspešných pokusov o prihlásenie — skús to znova o minútu.'
                 if request.method == 'POST' else 'Príliš veľa požiadaviek — skús to znova o minútu.')
        return auth.render_login(error), 429, {'Retry-After': '60'}
    return jsonify({"status": "ERROR", "output": "Príliš veľa požiadaviek — počkaj chvíľu"}), 429


for _bp in (auth.bp, routes_api.bp, routes_schedules.bp, routes_server.bp, routes_zabbix.bp):
    app.register_blueprint(_bp)

# audit všetkých meniacich /api/* požiadaviek (aj budúcich endpointov)
app.after_request(audit.after_request)
app.after_request(i18n.localize_response)

# Plánovač: v tomto procese len keď získa zámok data/scheduler.lock. Keď ho
# drží samostatná služba pgbrdashboard-scheduler, web len posiela manuálne
# zálohy/verify do fronty (scheduler_ipc) a reštart webu zálohy nepreruší.
# PBR_SCHEDULER=external = web neplánuje nikdy (ani keď služba nebeží).
if os.environ.get('PBR_SCHEDULER', 'auto').strip().lower() == 'external':
    app.logger.info("PBR_SCHEDULER=external — plánovač beží len v službe pgbrdashboard-scheduler")
elif scheduler_ipc.service_waiting():
    app.logger.info("služba pgbrdashboard-scheduler čaká na plánovanie — web ho necháva jej")
elif scheduler_ipc.try_lock():
    scheduler_runtime.start(app, 'embedded')
else:
    app.logger.info("plánovač beží v službe pgbrdashboard-scheduler — web ho nespúšťa")


# Povolené domény pre overenie X-Forwarded-Host v CSRF kontrole (zabraňuje podvrhnutiu hlavičky útočníkom)
ALLOWED_HOSTS = {
    h.strip().lower()
    for h in os.environ.get(
        'ALLOWED_HOSTS',
        'localhost,127.0.0.1',
    ).split(',')
    if h.strip()
}


@app.before_request
def csrf_origin_check():
    """CSRF ochrana pre meniace requesty: ak prehliadac posle Origin (alebo
    Referer), musi sediet s Host. SameSite=Lax cookie pokryva vacsinu
    pripadov, toto doplna prehliadace/situacie kde Lax nestaci. Requesty bez
    Origin aj Referer (curl, skripty) prechadzaju -- tie nenesu session cookie
    obete."""
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    source = request.headers.get('Origin') or request.headers.get('Referer')
    if not source:
        return None
    allowed = {request.host.strip().lower(), request.host.split(':')[0].strip().lower()}
    xf_header = request.headers.get('X-Forwarded-Host', '')
    if xf_header:
        for raw_h in xf_header.split(','):
            h = raw_h.strip().lower()
            if h and (h in ALLOWED_HOSTS or h.split(':')[0] in ALLOWED_HOSTS):
                allowed.add(h)
                allowed.add(h.split(':')[0])
    if source != 'null' and urlsplit(source).netloc.lower() in allowed:
        return None
    app.logger.warning("CSRF: odmietnuty %s %s z Origin=%s Referer=%s", request.method, request.path,
                       request.headers.get('Origin'), request.headers.get('Referer'))
    return jsonify({"error": "cross-origin request odmietnutý"}), 403



@app.route('/')
@login_required
def index():
    return render_template('index.html', initial_stanza='')


@app.route('/stanza/<name>')
@login_required
def stanza_page(name):
    """Detail stanzy na vlastnej URL; neplatné meno = 404 s prehľadom."""
    # detail stanzy má vlastnú URL (záložka, odkaz, tlačidlo Späť); vykresľuje
    # ho tá istá Vue appka ako prehľad
    if not is_valid_stanza(name):
        return render_template('index.html', initial_stanza=''), 404
    return render_template('index.html', initial_stanza=name)


@app.route('/scheduler')
@login_required
def scheduler_page():
    return render_template('scheduler.html')


@app.route('/server')
@login_required
def server_page():
    return render_template('server.html')


@app.route('/report')
@login_required
def report_page():
    """SLA report (dáta z /api/report)."""
    return render_template('report.html')


@app.route('/audit')
@login_required
def audit_page():
    return render_template('audit.html')


@app.route('/guide')
@login_required
def guide_page():
    """Sysadmin Príručka / Runbook (obnova, zálohy, troubleshooting, architektúra)."""
    # dlhý súvislý text má vlastnú anglickú šablónu; zhodu príkazov stráži test
    return render_template('guide_en.html' if i18n.lang() == 'en' else 'guide.html')


@app.route('/lang/<any(sk, en):code>')
def set_language(code):
    """Zapamätá jazyk v cookie a vráti používateľa na stránku, z ktorej prišiel."""
    resp = redirect(auth.safe_next(request.args.get('next')))
    resp.set_cookie(i18n.COOKIE, code, max_age=365 * 86400, samesite='Lax', httponly=True,
                    secure=app.config['SESSION_COOKIE_SECURE'])
    return resp


@app.route('/healthz')
@limiter.exempt          # health check HAProxy nesmie naraziť na limit (200/min z jednej IP)
def healthz():
    """Liveness pre HAProxy a deploy — vždy 200, kým beží Flask."""
    # Liveness probe pre load balancer (HAProxy http-check). Bez autentifikácie,
    # bez kontroly závislostí — vracia 200 vždy, keď beží Flask proces.
    # Plnú diagnostiku (pgbackrest, disk, mount...) má /api/health.
    return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}


# Frontend: Vue 3 (runtime kompilator sablon potrebuje 'unsafe-eval'),
# inline <style> a style="" v sablonach ('unsafe-inline' v style-src). Skripty
# su v static/js/ -> script-src bez 'unsafe-inline'. CDN su pripnute na presne
# verzie so SRI hashom v base.html / index.html.
_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-eval' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com",
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
])


@app.after_request
def security_headers(response):
    """Bezpečnostné hlavičky na každú odpoveď (CSP, HSTS za TLS, no-store pre API)."""
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'strict-origin'
    # X-XSS-Protection je v modernych prehliadacoch vypnuty/zruseny a v starsich
    # vedel sam sposobit XSS -- odporucana hodnota je 0 (ochranu nesie CSP).
    response.headers['X-XSS-Protection'] = '0'
    response.headers['Content-Security-Policy'] = _CSP
    response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
    if request.is_secure or request.headers.get('X-Forwarded-Proto') == 'https':
        response.headers['Strict-Transport-Security'] = 'max-age=31536000'
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000)
