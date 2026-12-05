#!/usr/bin/env python3
"""Refresh speed cameras for England, Wales and Northern Ireland from OpenStreetMap.

Run weekly by .github/workflows/refresh-cameras.yml, or by hand:
    python3 scripts/refresh_osm.py

Scotland is left out: it uses the official Police Scotland list instead.
Data (c) OpenStreetMap contributors, available under the Open Database Licence
(https://www.openstreetmap.org/copyright).

If the OpenStreetMap servers are busy or the result looks wrong, the previous
data/cameras-uk.json is kept and the script exits normally with a warning, so
the rest of the weekly refresh still runs.
"""
import datetime
import json
import math
import os
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "cameras-uk.json"
ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
USER_AGENT = "gps-speedometer-refresh/1.0 (weekly batch; +https://github.com/gutidea-ops/gps-speedometer)"
MIN_CAMERAS = 2000  # the UK has several thousand mapped; far fewer means a partial answer

ENFORCEMENT = "maxspeed|average_speed|traffic_signals"
QUERY_UK = f"""[out:json][timeout:300];
area["ISO3166-1"="GB"][admin_level=2]->.uk;
(
  node["highway"="speed_camera"](area.uk);
  rel["type"="enforcement"]["enforcement"~"^({ENFORCEMENT})$"](area.uk);
);
out body;
node(r);
out body;"""
QUERY_SCOTLAND = f"""[out:json][timeout:300];
area["ISO3166-2"="GB-SCT"]->.s;
(
  node["highway"="speed_camera"](area.s);
  rel["type"="enforcement"]["enforcement"~"^({ENFORCEMENT})$"](area.s);
);
out ids;
node(r);
out ids;"""

TYPE_BY_ENFORCEMENT = {"average_speed": "A", "traffic_signals": "R", "maxspeed": "F"}
UK_LIMITS = {10, 15, 20, 30, 40, 50, 60, 70}
DEFAULT_NAME = {"F": "Speed camera", "A": "Average speed camera", "R": "Red light camera"}


def warn(msg):
    print(f"::warning::{msg}")


def overpass(query):
    body = urllib.parse.urlencode({"data": query}).encode()
    last = None
    for url in ENDPOINTS:
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=360) as r:
                    data = json.loads(r.read().decode("utf-8"))
                if data.get("remark", "").lower().startswith(("runtime error", "error")):
                    raise RuntimeError(data["remark"])
                return data["elements"]
            except Exception as e:
                last = e
                wait = 30 * (2 ** attempt)
                print(f"{url} attempt {attempt + 1} failed: {e}; waiting {wait}s")
                time.sleep(wait)
    raise RuntimeError(f"All Overpass servers failed: {last}")


def parse_limit(value):
    """OpenStreetMap maxspeed -> mph number, 'NSL', or None."""
    if not value:
        return None
    v = str(value).strip().lower()
    if "national" in v or v in ("gb:nsl_single", "gb:nsl_dual", "gb:motorway"):
        return "NSL"
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(mph|km/h|kmh)?$", v.split(";")[0].strip())
    if not m:
        return None
    n = float(m.group(1))
    if m.group(2) == "mph":
        mph = int(round(n))
    else:
        # A bare number means km/h in OpenStreetMap; UK limits are mph, so round to the nearest 10 mph.
        mph = int(round(n / 1.609344 / 10) * 10)
    # Anything that isn't a real UK limit (e.g. "4 mph", "96 mph") is a mapping mistake.
    return mph if mph in UK_LIMITS else None


def distance_m(lat1, lon1, lat2, lon2):
    r = math.radians
    x = math.sin(r(lat2 - lat1) / 2)
    y = math.sin(r(lon2 - lon1) / 2)
    return 12742000 * math.asin(math.sqrt(x * x + math.cos(r(lat1)) * math.cos(r(lat2)) * y * y))


def label(tags, kind):
    for key in ("name", "description", "ref"):
        if tags.get(key):
            return " ".join(str(tags[key]).split())[:120]
    return DEFAULT_NAME[kind]


def build(uk_elements, scotland_elements):
    skip = {(e["type"], e["id"]) for e in scotland_elements}
    nodes = {e["id"]: e for e in uk_elements if e["type"] == "node"}
    points = {}  # node id -> [name, area, la, lat, lon, type, limit, dormant, source]

    def add(node_id, kind, tags, extra_tags=None):
        n = nodes.get(node_id)
        if not n or ("node", node_id) in skip or "lat" not in n:
            return
        merged = dict(extra_tags or {})
        merged.update(tags or {})
        limit = parse_limit(merged.get("maxspeed"))
        old = points.get(node_id)
        rank = {"A": 3, "R": 2, "F": 1}
        if old and rank[old[5]] >= rank[kind] and (old[6] is not None or limit is None):
            return
        points[node_id] = [label(merged, kind), "UK", "", round(n["lat"], 6), round(n["lon"], 6), kind, limit, 0, "O"]

    for e in uk_elements:
        if e["type"] == "node" and e.get("tags", {}).get("highway") == "speed_camera":
            t = e["tags"]
            kind = "A" if "average" in (t.get("enforcement", "") + t.get("speed_camera", "")) else "F"
            add(e["id"], kind, t)
    for e in uk_elements:
        if e["type"] != "relation" or ("relation", e["id"]) in skip:
            continue
        rt = e.get("tags", {})
        kind = TYPE_BY_ENFORCEMENT.get(rt.get("enforcement"))
        if not kind:
            continue
        roles = ("device", "from") if kind == "A" else ("device",)
        for m in e.get("members", []):
            if m["type"] == "node" and m.get("role") in roles:
                node_tags = nodes.get(m["ref"], {}).get("tags", {})
                add(m["ref"], kind, node_tags, rt)

    # Merge points mapped twice a few metres apart.
    out = []
    for p in sorted(points.values(), key=lambda p: (p[3], p[4])):
        if any(q[5] == p[5] and abs(q[3] - p[3]) < 0.0003 and distance_m(q[3], q[4], p[3], p[4]) < 20 for q in out[-30:]):
            continue
        out.append(p)
    return out


def set_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"{name}={value}\n")


def main():
    previous = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {"cameras": []}
    try:
        uk = overpass(QUERY_UK)
        scotland = overpass(QUERY_SCOTLAND)
    except Exception as e:
        warn(f"OpenStreetMap download failed, keeping the previous rest-of-UK list: {e}")
        set_output("osm_changed", "false")
        return
    if len(scotland) < 50:
        warn(f"Scotland exclusion list looks incomplete ({len(scotland)} items); keeping the previous rest-of-UK list.")
        set_output("osm_changed", "false")
        return
    cameras = build(uk, scotland)
    if len(cameras) < MIN_CAMERAS:
        warn(f"Only {len(cameras)} cameras from OpenStreetMap (expected at least {MIN_CAMERAS}); keeping the previous list.")
        set_output("osm_changed", "false")
        return

    changed = cameras != previous.get("cameras")
    counts = {}
    for c in cameras:
        counts[c[5]] = counts.get(c[5], 0) + 1
    names = {"F": "speed", "A": "average speed", "R": "red light"}
    print(f"OpenStreetMap: {len(cameras)} cameras outside Scotland (" + ", ".join(f"{v} {names[k]}" for k, v in sorted(counts.items())) + ")")
    if changed:
        OUT.write_text(json.dumps({
            "source": "OpenStreetMap",
            "licence": "ODbL, (c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright",
            "updated": datetime.date.today().isoformat(),
            "count": len(cameras),
            "cameras": cameras,
        }, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        print(f"Updated {OUT.relative_to(ROOT)} (was {len(previous.get('cameras', []))} cameras).")
    else:
        print("Rest-of-UK list unchanged.")
    set_output("osm_changed", str(changed).lower())


if __name__ == "__main__":
    main()
