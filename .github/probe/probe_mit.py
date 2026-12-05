#!/usr/bin/env python3
"""One-off probe: can GitHub reach velox.mit.gov.it, and what does the device list look like?
Saves pages, scripts and a summary under probe/ (pushed to the probe-mit branch, not main)."""
import json, pathlib, re, urllib.parse, urllib.request

OUT = pathlib.Path("probe"); OUT.mkdir(exist_ok=True)
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
BASE = "https://velox.mit.gov.it"
log = []

def get(url, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept, "Accept-Language": "it-IT,it;q=0.9"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, r.headers.get("content-type", ""), r.read()

def save(name, data):
    p = OUT / re.sub(r"[^A-Za-z0-9._-]", "_", name)[:120]
    p.write_bytes(data[:3_000_000]); return p.name

def fetch(url, accept="*/*"):
    try:
        st, ct, b = get(url, accept)
        f = save(urllib.parse.urlparse(url).path.strip("/") or "root", b)
        log.append({"url": url, "status": st, "type": ct, "bytes": len(b), "saved": f})
        return b.decode("utf-8", "replace"), ct
    except Exception as e:
        log.append({"url": url, "error": repr(e)}); return None, None

pages = {}
for path in ["/dispositivi", "/"]:
    html, _ = fetch(BASE + path, "text/html")
    if html: pages[path] = html

found = set()
for html in pages.values():
    for m in re.findall(r'(?:src|href|action)=["\']([^"\']+)["\']', html):
        found.add(urllib.parse.urljoin(BASE + "/dispositivi", m))
same_host = sorted(u for u in found if urllib.parse.urlparse(u).netloc == "velox.mit.gov.it")
hints = []
for u in same_host[:25]:
    low = u.lower()
    if low.endswith((".png", ".jpg", ".svg", ".ico", ".woff", ".woff2", ".css")):
        continue
    text, ct = fetch(u)
    if text and ("javascript" in (ct or "") or low.endswith(".js") or "json" in (ct or "") or "csv" in (ct or "")):
        for pat in [r'["\'](/[A-Za-z0-9_/.-]*(?:api|export|download|csv|xlsx|json|dispositiv)[A-Za-z0-9_/.?=&-]*)["\']']:
            hints += re.findall(pat, text, flags=re.I)
for html in pages.values():
    hints += re.findall(r'["\'](/[A-Za-z0-9_/.-]*(?:api|export|download|csv|xlsx|json)[A-Za-z0-9_/.?=&-]*)["\']', html, flags=re.I)
hints = sorted(set(hints))[:80]
# try the hinted endpoints that look like data
for h in hints[:20]:
    if any(k in h.lower() for k in ("api", "export", "csv", "xlsx", "json", "download")):
        fetch(urllib.parse.urljoin(BASE, h), "application/json, text/csv, */*")

(OUT / "summary.json").write_text(json.dumps({"log": log, "links": same_host, "hints": hints}, indent=1))
print(json.dumps(log, indent=1)); print("hints:", hints[:40])
