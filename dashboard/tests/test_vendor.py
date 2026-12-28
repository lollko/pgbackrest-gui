"""Pribalené knižnice (static/vendor) a žiadne externé zdroje v UI."""
import hashlib
import importlib.util
import os
import re

import pytest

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


@pytest.fixture
def audit_tool():
    path = os.path.join(APP, '..', '..', 'tools', 'vendor_audit.py')
    spec = importlib.util.spec_from_file_location('vendor_audit', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_vendor_audit_knows_every_file(audit_tool):
    with open(os.path.join(VENDOR, 'README.md'), encoding='utf-8') as f:
        text = f.read()
    files = [n for n in os.listdir(VENDOR) if n != 'README.md' and not n.startswith('LICENSE-')]
    assert sorted(n for n, _ in audit_tool.ROW.findall(text)) == sorted(files)
    libs = audit_tool.libraries(text)
    assert set(libs) == {'bootstrap', 'vue', 'chart.js', '@fontsource-variable/jetbrains-mono'}
    assert all(len(v) == 1 for v in libs.values())
    for bad in ('', '| `x.js` | X | MIT | [source](https://unpkg.com/x@1.0.0/x.js) | `0` |'):
        with pytest.raises(ValueError):
            audit_tool.libraries(bad)


def test_vendor_audit_exit_codes(audit_tool, monkeypatch, capsys):
    monkeypatch.setattr(audit_tool, 'advisories', lambda _l: {})
    assert audit_tool.main() == 0
    monkeypatch.setattr(audit_tool, 'advisories', lambda _l: {'vue': [{'severity': 'high', 'title': 'XSS', 'url': 'u'}]})
    assert audit_tool.main() == 1 and 'XSS' in capsys.readouterr().out

    def down(_l):
        raise OSError('network')
    monkeypatch.setattr(audit_tool, 'advisories', down)
    assert audit_tool.main() == 2
