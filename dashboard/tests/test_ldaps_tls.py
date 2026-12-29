"""LDAPS na Pythone 3.13 (VERIFY_X509_STRICT): certifikáty interného CA platia
ďalej, neznáme CA a zlý hostname sa odmietnu."""
import datetime as dt
import socket
import ssl
import sys
import threading

import pytest


def _cert(cn, issuer=None, ca=False):
    """Certifikát bez SKI/AKI a key usage — VERIFY_X509_STRICT taký odmietne."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    key, now = ec.generate_private_key(ec.SECP256R1()), dt.datetime.now(dt.UTC)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, cn)])
    b = (x509.CertificateBuilder().subject_name(name).issuer_name(issuer[0].subject if issuer else name)
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=30))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
         .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), critical=False))
    return b.sign(issuer[1] if issuer else key, hashes.SHA256()), key


def _pem(path, cert, key=None):
    from cryptography.hazmat.primitives import serialization as s
    data = cert.public_bytes(s.Encoding.PEM)
    if key:
        data += key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption())
    path.write_bytes(data)
    return str(path)


@pytest.fixture
def dc(tmp_path):
    """„DC“: TLS server, ktorý na každý bind odpovie success. -> (port, CA súbor, cudzie CA, kontext servera)."""
    ca = _cert('Test CA', ca=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(_pem(tmp_path / 'dc.pem', *_cert('localhost', ca)))
    srv = socket.create_server(('127.0.0.1', 0))

    def serve():
        while True:
            try:
                raw = srv.accept()[0]
            except OSError:
                return
            try:
                with raw, ctx.wrap_socket(raw, server_side=True) as c:
                    while msg := c.recv(4096):
                        i = 4 + (msg[1] & 0x7f if msg[1] & 0x80 else 0)        # messageID (1 bajt), za ním operácia
                        if msg[i + 1] not in (0x60, 0x63):                     # iné než bind/search = unbind
                            break
                        # …Response(success) na bind, SearchResultDone na dotaz ldap3 na schému
                        c.sendall(b'\x30\x0c\x02\x01' + bytes([msg[i], msg[i + 1] + (1 if msg[i + 1] == 0x60 else 2)])
                                  + b'\x07\x0a\x01\x00\x04\x00\x04\x00')
            except OSError:
                pass

    threading.Thread(target=serve, daemon=True).start()
    yield srv.getsockname()[1], _pem(tmp_path / 'ca.pem', ca[0]), _pem(tmp_path / 'ina.pem', _cert('Ina CA', ca=True)[0]), ctx
    srv.close()


def _check(monkeypatch, host, port, ca):
    """Bind (ldap3) aj kontrola certifikátu; -> chyby oboch ako text."""
    import ldap_auth
    import ldap_health
    url, out = f'ldaps://{host}:{port}', []
    monkeypatch.setattr(ldap_auth, 'LDAP_CA_FILE', ca)
    monkeypatch.setattr(ldap_auth, 'LDAP_URLS', [url])
    try:
        ldap_auth._bind('u', 'p').unbind()
        out.append('')
    except ldap_auth.LdapUnavailable as e:
        out.append(str(e))
    try:
        out.append('' if ldap_health.cert_not_after(url) else 'bez dátumu')
    except OSError as e:
        out.append(str(e))
    return out


def test_ldaps_accepts_ca_rejected_by_strict(app_module, monkeypatch, dc):
    port, ca, _, ctx = dc
    assert _check(monkeypatch, 'localhost', port, ca) == ['', '']
    if sys.version_info >= (3, 13):         # testovací certifikát STRICT naozaj porušuje
        with socket.create_connection(('localhost', port)) as raw, pytest.raises(ssl.SSLCertVerificationError):
            ssl.create_default_context(cafile=ca).wrap_socket(raw, server_hostname='localhost')
    # DC len so staršou šifrou, ktorú Python z Debianu ponúka a iné buildy nemusia
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers('ECDHE-ECDSA-AES256-SHA:@SECLEVEL=2')
    assert _check(monkeypatch, 'localhost', port, ca) == ['', '']


def test_ldaps_still_rejects_unknown_ca_and_wrong_host(app_module, monkeypatch, dc):
    port, ca, other, _ = dc
    for err in _check(monkeypatch, 'localhost', port, other):
        assert 'CERTIFICATE_VERIFY_FAILED' in err or 'certificate verify failed' in err
    for err in _check(monkeypatch, '127.0.0.1', port, ca):
        assert 'match' in err or 'not valid for' in err
