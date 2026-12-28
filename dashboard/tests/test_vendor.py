"""Pribalené knižnice (static/vendor) a žiadne externé zdroje v UI."""
import hashlib
import os
import re

APP = os.path.join(os.path.dirname(__file__), '..', 'app')
VENDOR = os.path.join(APP, 'static', 'vendor')


def test_vendor_files_match_documented_hashes():
    with open(os.path.join(VENDOR, 'README.md'), encoding='utf-8') as f:
        documented = dict(re.findall(r'^\| `([^`]+)` .*`([0-9a-f]{64})` \|$', f.read(), re.M))
    actual = {}
    for name in os.listdir(VENDOR):
        if name != 'README.md' and not name.startswith('LICENSE-'):
            with open(os.path.join(VENDOR, name), 'rb') as f:
                actual[name] = hashlib.sha256(f.read()).hexdigest()
    assert actual and actual == documented


def test_pages_load_nothing_from_other_servers(client, logged_in):
    login = client.get('/login')
    assert not re.search(r"https?://", login.headers['Content-Security-Policy'])
    pages = [login.get_data(as_text=True)] + [logged_in.get(p).get_data(as_text=True)
                                              for p in ('/', '/scheduler', '/guide', '/audit', '/report', '/server')]
    for html in pages:
        assert not re.findall(r'<(?:script|link|img|iframe)[^>]+(?:src|href)="(?:https?:)?//[^"]*', html)
        assert not re.findall(r'(?:url\(|@import)\s*["\']?(?:https?:)?//', html)
    urls = set(re.findall(r'["\'(](/static/vendor/[^"\')?]+)', ''.join(pages)))
    assert len(urls) == 6
    assert all(client.get(u).status_code == 200 for u in urls)
