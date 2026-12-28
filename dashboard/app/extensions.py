"""Zdieľané Flask rozšírenia — samostatne, aby ich blueprinty mohli importovať
bez cyklického importu app.py (init_app volá app.py)."""
import os

from flask import request, session
from flask_limiter import Limiter

# IP adresy reverznej proxy (HAProxy), ktorej sa verí X-Forwarded-For, oddelené
# čiarkou. Bez nej vidí Flask ako klienta len HAProxy a všetky rate limity sú
# spoločné pre všetkých — útočník bez účtu by 30 zlými prihláseniami zablokoval
# prihlásenie každému. Priame spojenie na :8080 mimo týchto IP hlavičke
# nedôveruje.
TRUSTED_PROXIES = frozenset(ip.strip() for ip in os.environ.get('TRUSTED_PROXIES', '').split(',') if ip.strip())


def client_ip():
    """Skutočná IP klienta.

    Za dôveryhodnou proxy posledná položka X-Forwarded-For — tú pripísala sama
    HAProxy; skoršie položky (ak HAProxy hlavičku len pripája) vie podvrhnúť
    klient. Inak IP spojenia."""
    remote = request.remote_addr or ''
    if remote in TRUSTED_PROXIES:
        hops = [h.strip() for h in request.headers.get('X-Forwarded-For', '').split(',') if h.strip()]
        if hops:
            return hops[-1]
    return remote


def login_rate_key():
    """Kľúč rate limitu pre prihlásenie: IP klienta + prihlasovacie meno."""
    user = request.form.get('username', '').strip().lower()
    return f"{client_ip()}:{user}"


def user_rate_key():
    """Kľúč pre limity akcií (záloha, verify, check…): prihlásený používateľ,
    inak IP klienta."""
    return f"user:{session['user']}" if session.get('user') else client_ip()


def failed_login(response):
    """Do limitu prihlásenia sa rátajú len neúspešné pokusy (úspech = presmerovanie)."""
    return response.status_code != 302


def authorized(response):
    """Neprihlásené (401/403) požiadavky limit akcií nemíňajú — inak by ho
    útočník bez účtu vyčerpal prihláseným adminom (limit sa vyhodnocuje pred
    @login_required)."""
    return response.status_code not in (401, 403)


limiter = Limiter(
    client_ip,
    default_limits=["200 per minute"],
    storage_uri="memory://",
)
