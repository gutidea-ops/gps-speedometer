#!/usr/bin/env python3
"""Build the rest-of-UK and Italy camera lists by combining every source we can reach.

Run weekly by .github/workflows/refresh-cameras.yml, or by hand:
    python3 scripts/refresh_osm.py          # both regions
    python3 scripts/refresh_osm.py it       # one region (uk or it)

Sources
- OpenStreetMap (both regions): speed cameras, red light cameras and average speed
  camera points. Data (c) OpenStreetMap contributors, ODbL
  (https://www.openstreetmap.org/copyright).
- Official UK council / TfL lists with coordinates, merged into the UK list:
  Surrey County Council and Leeds City Council (live ArcGIS map services) and the
  Transport for London camera list (FOI release, December 2019).
- Speed limits: taken from the camera itself, the official list, or, when neither
  has one, the OpenStreetMap road the camera sits on (only when that's unambiguous).

Scotland is left out of the UK file: it uses the official Police Scotland list.
UK limits are stored in mph, Italian limits in km/h.

If a source fails it is skipped with a warning. If OpenStreetMap itself fails or a
region's result looks too small, that region's previous file is kept.

Output layout per camera:
  [name, region "UK"/"IT", "", lat, lon, type F/A/R/M, limit, 0, sources, limit_origin]
  sources: letters, O = OpenStreetMap, S = Surrey, L = Leeds, T = TfL
  limit_origin: "c" camera/official data, "r" from the road, "" unknown
"""
import datetime
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.vk.com/osm/tools/overpass/api/interpreter",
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
ROAD_CLASSES = "motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street|road"

REGIONS = [
    {   # England, Wales and Northern Ireland; Scotland comes from Police Scotland
        "key": "uk", "file": "cameras-uk.json", "label": "rest of UK", "code": "UK", "unit": "mph", "min": 2000,
        "area": '["ISO3166-1"="GB"][admin_level=2]', "exclude": '["ISO3166-2"="GB-SCT"]', "exclude_min": 50,
        "official": True,
    },
    {
        "key": "it", "file": "cameras-it.json", "label": "Italy", "code": "IT", "unit": "kmh", "min": 1000,
        "area": '["ISO3166-1"="IT"][admin_level=2]', "exclude": None, "official": False,
    },
]

TYPE_BY_ENFORCEMENT = {"average_speed": "A", "traffic_signals": "R", "maxspeed": "F"}
DEFAULT_NAME = {"F": "Speed camera", "A": "Average speed camera", "R": "Red light camera", "M": "Mobile camera site"}
RANK = {"A": 5, "D": 4, "R": 3, "F": 2, "M": 1}

UK_LIMITS = {10, 15, 20, 30, 40, 50, 60, 70}
IT_LIMITS = {10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 130, 150}
IT_IMPLICIT = {"it:urban": 50, "it:rural": 90, "it:trunk": 110, "it:motorway": 130}


# The workflow step is stopped after 45 minutes, which loses everything. Stop starting new
# Overpass work after this budget so the step always ends cleanly and keeps last week's files.
DEADLINE = time.monotonic() + float(os.environ.get("OSM_BUDGET_MIN", "38")) * 60


def remaining():
    return DEADLINE - time.monotonic()


def warn(msg):
    print(f"::warning::{msg}", flush=True)


def http_get(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def overpass(query):
    body = urllib.parse.urlencode({"data": query}).encode()
    last = None
    for url in ENDPOINTS:
        for attempt in range(3):
            if remaining() < 90:
                raise RuntimeError(f"time budget used up (last error: {last})")
            t0 = time.time()
            try:
                req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=min(660, remaining() - 60)) as r:
                    chunks = []
                    while True:
                        b = r.read(1 << 16)
                        if not b:
                            break
                        chunks.append(b)
                        if remaining() < 30:
                            raise TimeoutError("time budget used up while downloading")
                data = json.loads(b"".join(chunks).decode("utf-8"))
                if data.get("remark", "").lower().startswith(("runtime error", "error")):
                    raise RuntimeError(data["remark"])
                print(f"{url}: {len(data['elements'])} elements in {time.time() - t0:.0f}s", flush=True)
                return data["elements"]
            except Exception as e:
                last = e
                wait = max(0, min(30 * (2 ** attempt), remaining() - 120))
                print(f"{url} attempt {attempt + 1} failed after {time.time() - t0:.0f}s: {e}; waiting {wait:.0f}s", flush=True)
                time.sleep(wait)
    raise RuntimeError(f"All Overpass servers failed: {last}")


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


def seg_distance_m(lat, lon, a, b):
    k = math.cos(math.radians(lat)) * 111320
    ax, ay = (a[1] - lon) * k, (a[0] - lat) * 110540
    bx, by = (b[1] - lon) * k, (b[0] - lat) * 110540
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    t = 0 if not l2 else max(0, min(1, -(ax * dx + ay * dy) / l2))
    return math.hypot(ax + t * dx, ay + t * dy)


class Grid:
    """Tiny spatial index: items bucketed by cell (degrees)."""
    def __init__(self, cell=0.01):
        self.cell, self.cells = cell, {}

    def key(self, lat, lon):
        return int(math.floor(lat / self.cell)), int(math.floor(lon / self.cell))

    def add(self, lat, lon, item):
        self.cells.setdefault(self.key(lat, lon), []).append(item)

    def near(self, lat, lon):
        ky, kx = self.key(lat, lon)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                yield from self.cells.get((ky + dy, kx + dx), [])


def label(tags, kind):
    for key in ("name", "description", "ref"):
        if tags.get(key):
            return " ".join(str(tags[key]).split())[:120]
    return DEFAULT_NAME[kind]


# ---------- OpenStreetMap cameras ----------

def build(elements, excluded, unit="mph"):
    """Camera dicts from Overpass elements, minus anything in the excluded set."""
    skip = {(e["type"], e["id"]) for e in excluded}
    nodes = {e["id"]: e for e in elements if e["type"] == "node"}
    points = {}

    def add(node_id, kind, tags, extra_tags=None):
        n = nodes.get(node_id)
        if not n or ("node", node_id) in skip or "lat" not in n:
            return
        merged = dict(extra_tags or {})
        merged.update(tags or {})
        limit = parse_limit(merged.get("maxspeed"), unit)
        old = points.get(node_id)
        if old and RANK[old["kind"]] >= RANK[kind] and (old["limit"] is not None or limit is None):
            return
        points[node_id] = {"name": label(merged, kind), "lat": round(n["lat"], 6), "lon": round(n["lon"], 6),
                           "kind": kind, "limit": limit, "src": "O", "lo": "c" if limit is not None else ""}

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
                add(m["ref"], kind, nodes.get(m["ref"], {}).get("tags", {}), rt)

    out = []
    for p in sorted(points.values(), key=lambda p: (p["lat"], p["lon"])):
        if any(q["kind"] == p["kind"] and abs(q["lat"] - p["lat"]) < 0.0003 and
               distance_m(q["lat"], q["lon"], p["lat"], p["lon"]) < 20 for q in out[-30:]):
            continue  # same camera mapped twice
        out.append(p)
    return out


# ---------- speed limits from the road ----------

def fill_limits_from_roads(cams, unit, area=None, chunk=200, radius=25, fetch=None, failures=None):
    """For cameras with no limit, use the maxspeed of the road they sit on, if unambiguous.

    OpenStreetMap cameras are looked up in one set-based query for the whole region (fast);
    cameras that only come from official lists are looked up by coordinates in small batches.
    """
    todo = [c for c in cams if c["limit"] is None]
    if not todo:
        return 0
    fetch = fetch or overpass
    roads = f'["highway"~"^({ROAD_CLASSES})(_link)?$"]["maxspeed"]'
    ways = {}

    def collect(query, what):
        t0 = time.time()
        try:
            for w in fetch(query):
                if w.get("geometry"):
                    ways[w["id"]] = w
        except Exception as e:
            warn(f"Road speed limit lookup failed ({what}): {e}")
            if failures is not None:
                failures.append(what)
        print(f"road limits: {what} took {time.time() - t0:.0f}s, {len(ways)} roads so far")

    if area and any(c["src"].startswith("O") for c in todo):
        collect(f"""[out:json][timeout:600];
area{area}->.a;
(node["highway"="speed_camera"](area.a); rel["type"="enforcement"]["enforcement"~"^({ENFORCEMENT})$"](area.a);)->.base;
node(r.base)->.m;
(node.base; .m;)->.c;
way(around.c:{radius}){roads};
out tags geom;""", "cameras from OpenStreetMap")
    others = [c for c in todo if not (area and c["src"].startswith("O"))]
    for i in range(0, len(others), chunk):
        part = others[i:i + chunk]
        clauses = "".join(f'way(around:{radius},{c["lat"]},{c["lon"]}){roads};' for c in part)
        collect(f"[out:json][timeout:300];({clauses});out tags geom;", f"batch of {len(part)} other cameras")
        if fetch is overpass:
            time.sleep(3)
    grid = Grid(0.005)
    for w in ways.values():
        limit = parse_limit(w.get("tags", {}).get("maxspeed"), unit)
        if limit is None:
            continue
        g = [(p["lat"], p["lon"]) for p in w["geometry"]]
        for a, b in zip(g, g[1:]):
            grid.add((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a, b, limit, w["id"]))
    filled = 0
    for c in todo:
        best = {}
        for a, b, limit, wid in grid.near(c["lat"], c["lon"]):
            d = seg_distance_m(c["lat"], c["lon"], a, b)
            if d <= radius and d < best.get(wid, (1e9,))[0]:
                best[wid] = (d, limit)
        if not best:
            continue
        ranked = sorted(best.values(), key=lambda x: x[0])
        d1, l1 = ranked[0]
        # Skip junctions where another road with a different limit is about as close.
        if any(l != l1 and d <= d1 * 1.5 + 5 for d, l in ranked[1:]):
            continue
        c["limit"], c["lo"] = l1, "r"
        filled += 1
    return filled


# ---------- official UK sources ----------

def arcgis_points(url):
    q = urllib.parse.urlencode({"where": "1=1", "outFields": "*", "outSR": "4326", "f": "json", "resultRecordCount": "2000"})
    data = json.loads(http_get(f"{url}/query?{q}").decode("utf-8"))
    if "error" in data:
        raise RuntimeError(data["error"])
    for f in data.get("features", []):
        g = f.get("geometry") or {}
        try:
            lat, lon = float(g["y"]), float(g["x"])
        except (KeyError, TypeError, ValueError):
            continue
        if 49 < lat < 61 and -9 < lon < 2:
            yield f.get("attributes", {}), lat, lon


def kind_from_text(text, default="F"):
    t = (text or "").lower()
    if "average" in t or "specs" in t or "avg" in t:
        return "A"
    if "red" in t:
        # "Combined speed and red light violation housings" (Surrey), "Red light / speed" (TfL): both
        return "D" if ("speed" in t or "combined" in t or "dual" in t) else "R"
    if "mobile" in t:
        return "M"
    return default


def official_surrey():
    base = "https://sccmaps.surreycc.gov.uk/webmaps/rest/services/Surrey_Interactive_Map/RoadsTransport_SafetyCameras/MapServer/24"
    out = []
    for a, lat, lon in arcgis_points(base):
        try:
            limit = int(a.get("Limit")) if a.get("Limit") else None
        except (TypeError, ValueError):
            limit = None
        out.append({"name": " ".join(str(a.get("Location") or "Safety camera").split())[:120], "lat": lat, "lon": lon,
                    "kind": kind_from_text(a.get("CameraType")), "limit": limit if limit in UK_LIMITS else None, "src": "S"})
    return out


def official_leeds():
    base = "https://mapservices.leeds.gov.uk/arcgis/rest/services/Public/SafetyCameras_Public/MapServer"
    out = []
    for a, lat, lon in arcgis_points(base + "/0"):
        out.append({"name": "Safety camera (Leeds)", "lat": lat, "lon": lon, "kind": "F", "limit": None, "src": "L"})
    for a, lat, lon in arcgis_points(base + "/2"):
        out.append({"name": "Mobile camera site (Leeds)", "lat": lat, "lon": lon, "kind": "M", "limit": None, "src": "L"})
    return out


def osgb_to_wgs84(E, N):
    """OSGB36 National Grid easting/northing -> WGS84 lat/lon (Helmert, ~5 m accuracy)."""
    a, b, F0 = 6377563.396, 6356256.909, 0.9996012717
    lat0, lon0, N0, E0 = math.radians(49), math.radians(-2), -100000, 400000
    e2 = 1 - (b * b) / (a * a)
    n = (a - b) / (a + b)
    lat, M = lat0, 0.0
    while True:
        lat = (N - N0 - M) / (a * F0) + lat
        dl, sl = lat - lat0, lat + lat0
        M = b * F0 * ((1 + n + 1.25 * n**2 + 1.25 * n**3) * dl
                      - (3 * n + 3 * n**2 + 21 / 8 * n**3) * math.sin(dl) * math.cos(sl)
                      + (15 / 8 * n**2 + 15 / 8 * n**3) * math.sin(2 * dl) * math.cos(2 * sl)
                      - (35 / 24 * n**3) * math.sin(3 * dl) * math.cos(3 * sl))
        if abs(N - N0 - M) < 0.00001:
            break
    s, c, t = math.sin(lat), math.cos(lat), math.tan(lat)
    nu = a * F0 / math.sqrt(1 - e2 * s * s)
    rho = a * F0 * (1 - e2) / (1 - e2 * s * s) ** 1.5
    eta2 = nu / rho - 1
    VII = t / (2 * rho * nu)
    VIII = t / (24 * rho * nu**3) * (5 + 3 * t * t + eta2 - 9 * t * t * eta2)
    IX = t / (720 * rho * nu**5) * (61 + 90 * t * t + 45 * t**4)
    X = 1 / (c * nu)
    XI = 1 / (c * 6 * nu**3) * (nu / rho + 2 * t * t)
    XII = 1 / (c * 120 * nu**5) * (5 + 28 * t * t + 24 * t**4)
    XIIA = 1 / (c * 5040 * nu**7) * (61 + 662 * t * t + 1320 * t**4 + 720 * t**6)
    dE = E - E0
    phi = lat - VII * dE**2 + VIII * dE**4 - IX * dE**6
    lam = lon0 + X * dE - XI * dE**3 + XII * dE**5 - XIIA * dE**7
    # OSGB36 -> cartesian -> Helmert -> WGS84
    nu_c = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    x = nu_c * math.cos(phi) * math.cos(lam)
    y = nu_c * math.cos(phi) * math.sin(lam)
    z = (1 - e2) * nu_c * math.sin(phi)
    tx, ty, tz, sc = 446.448, -125.157, 542.060, -20.4894e-6
    rx, ry, rz = (math.radians(v / 3600) for v in (0.1502, 0.2470, 0.8421))
    x2 = tx + (1 + sc) * x - rz * y + ry * z
    y2 = ty + rz * x + (1 + sc) * y - rx * z
    z2 = tz - ry * x + rx * y + (1 + sc) * z
    aw, bw = 6378137.0, 6356752.314245
    e2w = 1 - (bw * bw) / (aw * aw)
    p = math.hypot(x2, y2)
    phi2 = math.atan2(z2, p * (1 - e2w))
    for _ in range(10):
        nu_w = aw / math.sqrt(1 - e2w * math.sin(phi2) ** 2)
        phi2 = math.atan2(z2 + e2w * nu_w * math.sin(phi2), p)
    return math.degrees(phi2), math.degrees(math.atan2(y2, x2))


TFL_URL = "https://foi.tfl.gov.uk/FOI-2594-1920/Safety%20Camera%20Locations%20Dec%202019%20V1.pdf"


def parse_tfl_text(text):
    out = []
    for line in text.splitlines():
        m = re.search(r"(?<![\d.])(5\d{5}(?:\.\d+)?)\s+(1\d{5}(?:\.\d+)?)(?![\d.])", line)
        if not m:
            continue
        E, N = float(m.group(1)), float(m.group(2))
        if not (500000 < E < 565000 and 150000 < N < 205000):
            continue
        before = re.sub(r"^\s*\S*\d+/\S*\s*", "", line[:m.start()]).strip(" -")
        kind_text = line[m.end():].strip()
        if not re.search(r"speed|red|average|specs", kind_text, re.I):
            continue  # e.g. bus lane or other enforcement
        lat, lon = osgb_to_wgs84(E, N)
        name = " ".join(before.split()).title()[:120] or "Safety camera (London)"
        out.append({"name": name, "lat": round(lat, 6), "lon": round(lon, 6),
                    "kind": kind_from_text(kind_text), "limit": None, "src": "T"})
    return out


def official_tfl():
    with tempfile.TemporaryDirectory() as d:
        pdf = pathlib.Path(d) / "tfl.pdf"
        pdf.write_bytes(http_get(TFL_URL, timeout=180))
        txt = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True, check=True).stdout
    return parse_tfl_text(txt)


def merge_official(cams, official, radius=40):
    """Mark OSM cameras confirmed by an official list; add official cameras OSM is missing."""
    grid = Grid(0.002)
    for c in cams:
        grid.add(c["lat"], c["lon"], c)
    added = confirmed = 0
    for o in official:
        near = [(distance_m(o["lat"], o["lon"], c["lat"], c["lon"]), c) for c in grid.near(o["lat"], o["lon"])]
        near = [x for x in near if x[0] <= radius]
        if near:
            c = min(near, key=lambda x: x[0])[1]
            if o["src"] not in c["src"]:
                c["src"] += o["src"]
            if o["limit"] is not None:
                c["limit"], c["lo"] = o["limit"], "c"  # official limit wins
            if RANK.get(o["kind"], 0) > RANK.get(c["kind"], 0) and o["kind"] != "M":
                c["kind"] = o["kind"]
            confirmed += 1
        else:
            o = dict(o, lo="c" if o["limit"] is not None else "")
            cams.append(o)
            grid.add(o["lat"], o["lon"], o)
            added += 1
    return added, confirmed


# ---------- per region ----------

def to_rows(cams, code):
    rows = [[c["name"], code, "", round(c["lat"], 6), round(c["lon"], 6), c["kind"], c["limit"], 0, c["src"], c.get("lo", "")]
            for c in cams]
    return sorted(rows, key=lambda r: (r[3], r[4]))


def refresh(region, stats):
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
    cams = build(elements, excluded, region["unit"])
    if len(cams) < region["min"]:
        warn(f"Only {len(cams)} cameras for {region['label']} (expected at least {region['min']}); {keep}.")
        return False
    s = {"osm": len(cams), "sources": {}}

    if region["official"]:
        for name, fn in (("surrey", official_surrey), ("leeds", official_leeds), ("tfl", official_tfl)):
            try:
                pts = fn()
                added, confirmed = merge_official(cams, pts)
                s["sources"][name] = {"points": len(pts), "added": added, "confirmed": confirmed}
                print(f"{name}: {len(pts)} official points, {confirmed} matched OpenStreetMap, {added} added")
            except Exception as e:
                warn(f"Official source {name} skipped: {e}")
                s["sources"][name] = {"error": str(e)[:200]}

    failures = []
    filled = fill_limits_from_roads(cams, region["unit"], region["area"], failures=failures)
    if failures:
        # Don't lose last week's road limits just because Overpass was busy today.
        prev = {(r[3], r[4]): r[6] for r in previous.get("cameras", [])
                if len(r) > 9 and r[9] == "r" and r[6] is not None}
        kept = 0
        for c in cams:
            if c["limit"] is None:
                limit = prev.get((round(c["lat"], 6), round(c["lon"], 6)))
                if limit is not None:
                    c["limit"], c["lo"] = limit, "r"
                    kept += 1
        filled += kept
        print(f"road limits: kept {kept} from last week's list")
    s.update(total=len(cams), limits_from_road=filled,
             with_limit=sum(1 for c in cams if c["limit"] is not None))
    stats[region["key"]] = s
    print(f"{region['label']}: {len(cams)} cameras, {s['with_limit']} with a limit ({filled} filled from the road)")

    rows = to_rows(cams, region["code"])
    changed = rows != previous.get("cameras")
    if changed:
        out_file.write_text(json.dumps({
            "source": "OpenStreetMap" + (", Surrey County Council, Leeds City Council, Transport for London (2019)" if region["official"] else ""),
            "licence": "OpenStreetMap data: ODbL, (c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright",
            "region": region["code"],
            "limit_unit": region["unit"],
            "updated": datetime.date.today().isoformat(),
            "count": len(rows),
            "stats": s,
            "cameras": rows,
        }, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        print(f"Updated {out_file.relative_to(ROOT)} (was {len(previous.get('cameras', []))} cameras).")
    else:
        print(f"{region['label']} list unchanged.")
    return changed


def set_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"{name}={value}\n")


def main():
    only = set(sys.argv[1:])
    changed, stats = False, {}
    todo = [r for r in REGIONS if not only or r["key"] in only]
    for region in todo:
        changed = refresh(region, stats) or changed
    # Overpass is often busy for a few minutes: give any region that failed one more go.
    retry = [r for r in todo if r["key"] not in stats]
    if retry and remaining() < 15 * 60:
        warn(f"Not enough time left to retry {', '.join(r['label'] for r in retry)}; keeping last week's list.")
        retry = []
    if retry:
        print(f"Retrying {', '.join(r['label'] for r in retry)} in 3 minutes")
        time.sleep(180)
        for region in retry:
            changed = refresh(region, stats) or changed
    print(json.dumps(stats, indent=1))
    set_output("osm_changed", str(changed).lower())


if __name__ == "__main__":
    main()
