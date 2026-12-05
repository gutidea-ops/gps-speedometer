#!/usr/bin/env python3
"""Refresh speed cameras from OpenStreetMap for the rest of the UK and for Italy.

Run weekly by .github/workflows/refresh-cameras.yml, or by hand:
    python3 scripts/refresh_osm.py

Scotland is left out of the UK file: it uses the official Police Scotland list instead.
UK limits are stored in mph, Italian limits in km/h.
Data (c) OpenStreetMap contributors, available under the Open Database Licence
(https://www.openstreetmap.org/copyright).

If the OpenStreetMap servers are busy or a result looks wrong, that region's
previous file (data/cameras-uk.json, data/cameras-it.json) is kept and the script exits normally with a warning, so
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
DATA = ROOT / "data"
ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
USER_AGENT = "gps-speedometer-refresh/1.0 (weekly batch; +https://github.com/gutidea-ops/gps-speedometer)"

ENFORCEMENT = "maxspeed|average_speed|traffic_signals"
QUERY_AREA = """[out:json][timeout:300];
area{area}->.a;
(
  node["highway"="speed_camera"](area.a);
  rel["type"="enforcement"]["enforcement"~"^({enf})$"](area.a);
);
out {out};
node(r);
out {out};"""

REGIONS = [
    {   # England, Wales and Northern Ireland; Scotland comes from Police Scotland
        "key": "uk", "file": "cameras-uk.json", "label": "rest of UK", "code": "UK", "unit": "mph", "min": 2000,
        "area": '["ISO3166-1"="GB"][admin_level=2]', "exclude": '["ISO3166-2"="GB-SCT"]', "exclude_min": 50,
    },
    {
        "key": "it", "file": "cameras-it.json", "label": "Italy", "code": "IT", "unit": "kmh", "min": 1000,
        "area": '["ISO3166-1"="IT"][admin_level=2]', "exclude": None,
    },
]

TYPE_BY_ENFORCEMENT = {"average_speed": "A", "traffic_signals": "R", "maxspeed": "F"}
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


UK_LIMITS = {10, 15, 20, 30, 40, 50, 60, 70}
IT_LIMITS = {10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 130, 150}
IT_IMPLICIT = {"it:urban": 50, "it:rural": 90, "it:trunk": 110, "it:motorway": 130}


def parse_limit(value, unit="mph"):
    """OpenStreetMap maxspeed -> number in the region's unit (mph for the UK, km/h for Italy), 'NSL', or None."""
    if not value:
        return None
    v = str(value).strip().lower().split(";")[0].strip()
    if unit == "mph":
        if "national" in v or v in ("gb:nsl_single", "gb:nsl_dual", "gb:motorway"):
            return "NSL"
    elif v in IT_IMPLICIT:
        return IT_IMPLICIT[v]
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(mph|km/h|kmh)?$", v)
    if not m:
        return None
    n = float(m.group(1))
    given_mph = m.group(2) == "mph"
    if unit == "mph":
        # A bare number means km/h in OpenStreetMap; UK limits are mph, so round to the nearest 10 mph.
        out = int(round(n)) if given_mph else int(round(n / 1.609344 / 10) * 10)
        valid = UK_LIMITS
    else:
        out = int(round(n * 1.609344 / 10) * 10) if given_mph else int(round(n))
        valid = IT_LIMITS
    # Anything that isn't a real limit for the country (e.g. "4 mph", "96 mph") is a mapping mistake.
    return out if out in valid else None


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


def build(elements, excluded, code="UK", unit="mph"):
    skip = {(e["type"], e["id"]) for e in excluded}
    nodes = {e["id"]: e for e in elements if e["type"] == "node"}
    points = {}  # node id -> [name, area, la, lat, lon, type, limit, dormant, source]

    def add(node_id, kind, tags, extra_tags=None):
        n = nodes.get(node_id)
        if not n or ("node", node_id) in skip or "lat" not in n:
            return
        merged = dict(extra_tags or {})
        merged.update(tags or {})
        limit = parse_limit(merged.get("maxspeed"), unit)
        old = points.get(node_id)
        rank = {"A": 3, "R": 2, "F": 1}
        if old and rank[old[5]] >= rank[kind] and (old[6] is not None or limit is None):
            return
        points[node_id] = [label(merged, kind), code, "", round(n["lat"], 6), round(n["lon"], 6), kind, limit, 0, "O"]

    for e in elements:
        if e["type"] == "node" and e.get("tags", {}).get("highway") == "speed_camera":
            t = e["tags"]
            kind = "A" if "average" in (t.get("enforcement", "") + t.get("speed_camera", "")) else "F"
            add(e["id"], kind, t)
    for e in elements:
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


def refresh(region):
    out_file = DATA / region["file"]
    previous = json.loads(out_file.read_text(encoding="utf-8")) if out_file.exists() else {"cameras": []}
    keep = f"keeping the previous {region['label']} list"
    try:
        elements = overpass(QUERY_AREA.format(area=region["area"], enf=ENFORCEMENT, out="body"))
        excluded = overpass(QUERY_AREA.format(area=region["exclude"], enf=ENFORCEMENT, out="ids")) if region["exclude"] else []
    except Exception as e:
        warn(f"OpenStreetMap download failed for {region['label']}, {keep}: {e}")
        return False
    if region["exclude"] and len(excluded) < region["exclude_min"]:
        warn(f"Exclusion list for {region['label']} looks incomplete ({len(excluded)} items); {keep}.")
        return False
    cameras = build(elements, excluded, region["code"], region["unit"])
    if len(cameras) < region["min"]:
        warn(f"Only {len(cameras)} cameras for {region['label']} (expected at least {region['min']}); {keep}.")
        return False

    changed = cameras != previous.get("cameras")
    counts = {}
    for c in cameras:
        counts[c[5]] = counts.get(c[5], 0) + 1
    names = {"F": "speed", "A": "average speed", "R": "red light"}
    print(f"OpenStreetMap {region['label']}: {len(cameras)} cameras (" + ", ".join(f"{v} {names[k]}" for k, v in sorted(counts.items())) + ")")
    if changed:
        out_file.write_text(json.dumps({
            "source": "OpenStreetMap",
            "licence": "ODbL, (c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright",
            "region": region["code"],
            "limit_unit": region["unit"],
            "updated": datetime.date.today().isoformat(),
            "count": len(cameras),
            "cameras": cameras,
        }, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        print(f"Updated {out_file.relative_to(ROOT)} (was {len(previous.get('cameras', []))} cameras).")
    else:
        print(f"{region['label']} list unchanged.")
    return changed


def main():
    only = set(sys.argv[1:])  # e.g. "python3 scripts/refresh_osm.py it" for Italy only
    changed = False
    for region in REGIONS:
        if only and region["key"] not in only:
            continue
        changed = refresh(region) or changed
    set_output("osm_changed", str(changed).lower())


if __name__ == "__main__":
    main()
