"""Checks the bundled frontend libraries for known vulnerabilities.

pip-audit and Dependabot do not see them. Names and versions come from the links in
dashboard/app/static/vendor/README.md and are looked up in the npm advisory database.

    python tools/vendor_audit.py     0 = clean, 1 = vulnerable, 2 = the check did not run
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

README = Path(__file__).resolve().parent.parent / 'dashboard/app/static/vendor/README.md'
API = 'https://registry.npmjs.org/-/npm/v1/security/advisories/bulk'
ROW = re.compile(r'^\| `([^`]+)` \|.*\]\((https://[^)]+)\)', re.M)
JSDELIVR = re.compile(r'https://cdn\.jsdelivr\.net/npm/((?:@[^/@]+/)?[^/@]+)@(\d[^/]*)/')
CDNJS = re.compile(r'https://cdnjs\.cloudflare\.com/ajax/libs/([^/]+)/(\d[^/]*)/')
CDNJS_NPM = {'Chart.js': 'chart.js'}      # name on cdnjs -> npm package


def libraries(text):
    """{npm package: {versions}}. An unknown link is an error, so no file is skipped silently."""
    found = {}
    for name, url in ROW.findall(text):
        if m := JSDELIVR.match(url):
            package = m[1]
        elif (m := CDNJS.match(url)) and m[1] in CDNJS_NPM:
            package = CDNJS_NPM[m[1]]
        else:
            raise ValueError(f'unknown origin of {name}, add it to tools/vendor_audit.py: {url}')
        found.setdefault(package, set()).add(m[2])
    if not found:
        raise ValueError('no libraries found in the README')
    return found


def advisories(libs):
    """Findings from npm: {package: [{severity, title, url, ...}]}."""
    req = urllib.request.Request(API, json.dumps({n: sorted(v) for n, v in libs.items()}).encode(),
                                 {'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 -- fixed https address
        return json.load(r)


def main(readme=README):
    """Prints the findings and returns the exit code."""
    try:
        libs = libraries(Path(readme).read_text(encoding='utf-8'))
        found = advisories(libs)
    except (OSError, ValueError) as e:
        print(f'ERROR: the check did not run: {e}', file=sys.stderr)
        return 2
    for name, versions in sorted(libs.items()):
        hits = found.get(name, [])
        print(f"{name} {', '.join(sorted(versions))}: {'VULNERABLE' if hits else 'ok'}")
        for a in hits:
            print(f"  [{a.get('severity')}] {a.get('title')} - {a.get('url')}")
    return 1 if any(found.get(n) for n in libs) else 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:2]))
