#!/usr/bin/env python3
"""Road shapes leading up to every camera, so the app can measure the distance along the road.

Run daily by .github/workflows/build-paths.yml (it stops within its time budget and carries on
the next day), or by hand:
    python3 scripts/build_paths.py            # all regions
    python3 scripts/build_paths.py sc it      # some regions (sc, uk, it)

For each camera, the road it sits on is found in OpenStreetMap and followed backwards, against
the traffic, for as far as the app may warn: 650 m where the limit is under 60 km/h, 900 m up to
99 km/h, 1,700 m from 100 km/h (750 m when the limit is unknown). That gives one "approach" line
for each direction traffic can reach the camera from (just one on one-way roads and motorways).
At junctions the walk keeps to the same road (same way, ref or name), otherwise to the straightest
continuation; it stops where the road ends or splits with no clear way on.

Direction: where OpenStreetMap clearly says which traffic a camera checks (direction=forward or
backward on a camera node that is part of the road, or an enforcement relation with a "from"
point), only that approach is kept. Otherwise every approach is kept, so no warning is lost.

Output: data/paths-<region>.json
  {"updated": date, "version": 1, "stats": {...},
   "paths": {"lat,lon": {"t": date, "p": [polyline, ...], "d": 1 when the direction is known}},
   "none":  {"lat,lon": date}}      # no road found near the camera; tried again after 30 days
Keys are the camera's coordinates to 5 decimals. Each polyline runs from the far end to the
camera (Google polyline encoding, 5 decimals, about 1 m).
Road data (c) OpenStreetMap contributors, ODbL (https://www.openstreetmap.org/copyright).
"""
import datetime
import json
import math
import os
import pathlib
import sys
import time
from collections import defaultdict

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import refresh_osm as ro  # noqa: E402  Overpass client with fallback servers and a time budget

DATA = ro.DATA
ro.DEADLINE = time.monotonic() + float(os.environ.get("PATHS_BUDGET_MIN", "40")) * 60
CHUNK = int(os.environ.get("PATHS_CHUNK", "30"))
SOURCES = [("sc", "cameras.json", "mph"), ("uk", "cameras-uk.json", "mph"), ("it", "cameras-it.json", "kmh")]
REFRESH_DAYS = 180       # shapes older than this are rebuilt, a few at a time
RETRY_NONE_DAYS = 30     # cameras with no road found are tried again after this
MIN_PATH_M = 60          # shorter approaches are not worth keeping
SIDE_ROADS_M = 250       # side roads joining this close to a camera get their own approach
ALGO = 3                 # bump when the shape rules change: older shapes are rebuilt first
SNAP_M = 35              # how far from a camera its road may be
PARTNER_M = 50           # how far the other carriageway of a dual carriageway may be (wide central reservations)
TODAY = datetime.date.today().isoformat()

MAJOR = "motorway|trunk|primary|secondary|tertiary"
RURAL = MAJOR + "|unclassified|road"
MINOR = "unclassified|road|residential|living_street"
MINOR_M = 400            # in towns, minor streets are fetched only this close to the camera (keeps queries light)
ENDPOINTS = ro.ENDPOINTS + ["https://overpass.kumi.systems/api/interpreter"]
CLASS_RANK = {"motorway": 0, "trunk": 0, "primary": 1, "secondary": 1, "tertiary": 2,
              "unclassified": 3, "road": 3, "residential": 4, "living_street": 5}


# ---------- small geometry helpers ----------

def dist(a, b):
    return ro.distance_m(a[0], a[1], b[0], b[1])


def bearing(a, b):
    la1, la2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def angle_diff(a, b):
    return abs((a - b + 540) % 360 - 180)


def interp(a, b, f):
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)


def project(p, a, b):
    """Closest point to p on segment a-b, as (distance in m, fraction along a-b, point)."""
    k = math.cos(math.radians(p[0])) * 111320
    ax, ay = (a[1] - p[1]) * k, (a[0] - p[0]) * 110540
    bx, by = (b[1] - p[1]) * k, (b[0] - p[0]) * 110540
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    t = 0.0 if not l2 else max(0.0, min(1.0, -(ax * dx + ay * dy) / l2))
    return math.hypot(ax + t * dx, ay + t * dy), t, interp(a, b, t)


def simplify(points, tol=3.0):
    """Douglas-Peucker in metres; keeps the first and last point."""
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        best, idx = 0.0, None
        for m in range(i + 1, j):
            d = project(points[m], points[i], points[j])[0]
            if d > best:
                best, idx = d, m
        if idx is not None and best > tol:
            keep[idx] = True
            stack += [(i, idx), (idx, j)]
    return [p for p, k in zip(points, keep) if k]


def encode(points):
    """Google polyline encoding, 5 decimals."""
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        ilat, ilon = round(lat * 1e5), round(lon * 1e5)
        for v in (ilat - plat, ilon - plon):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1f)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = ilat, ilon
    return "".join(out)


def decode(s):
    pts, i, lat, lon = [], 0, 0, 0
    while i < len(s):
        vals = []
        for _ in range(2):
            shift = result = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                result |= (b & 0x1f) << shift
                shift += 5
                if b < 0x20:
                    break
            vals.append(~(result >> 1) if result & 1 else result >> 1)
        lat, lon = lat + vals[0], lon + vals[1]
        pts.append((lat / 1e5, lon / 1e5))
    return pts


# ---------- cameras ----------

def limit_kmh(limit, unit):
    if limit is None:
        return None
    if isinstance(limit, str):
        return 96 if limit.upper() == "NSL" else None   # UK national speed limit, single carriageway
    return limit * 1.609 if unit == "mph" else limit


def profile(kmh):
    """(approach length in m, road classes to fetch out to that length, minor streets fetched closer in?)"""
    if kmh is None:
        return 750, MAJOR, True
    if kmh < 60:
        return 650, MAJOR, True
    if kmh < 100:
        return 900, RURAL, False
    return 1700, RURAL, False


def key_of(lat, lon):
    return f"{lat:.5f},{lon:.5f}"


def load_cameras(region, file, unit):
    raw = json.loads((DATA / file).read_text())
    rows = raw if isinstance(raw, list) else raw.get("cameras", [])
    cams = {}
    for r in rows:
        lat, lon = float(r[3]), float(r[4])
        kmh = limit_kmh(r[6], unit)
        length, classes, minor = profile(kmh)
        cams[key_of(lat, lon)] = {"key": key_of(lat, lon), "lat": lat, "lon": lon, "kmh": kmh,
                                  "L": length, "classes": classes, "minor": minor, "region": region}
    return cams


# ---------- road network for one batch ----------

def oneway(tags):
    v = str(tags.get("oneway", "")).lower()
    if v in ("yes", "true", "1"):
        return 1
    if v in ("-1", "reverse"):
        return -1
    if v in ("no", "false", "0", "reversible", "alternating"):
        return 0
    if tags.get("highway") == "motorway" or tags.get("junction") in ("roundabout", "circular"):
        return 1
    return 0


class Net:
    def __init__(self, elements):
        self.coord, self.ways, self.adj = {}, {}, defaultdict(list)
        self.grid = ro.Grid(0.002)
        self.cam_nodes, self.relations = [], []
        member_nodes = {}
        for e in elements:
            if e["type"] == "way" and e.get("geometry") and e.get("nodes"):
                ns, g = e["nodes"], e["geometry"]
                if len(ns) != len(g) or any(p is None for p in g):
                    continue
                for nid, p in zip(ns, g):
                    self.coord[nid] = (p["lat"], p["lon"])
                tags = e.get("tags", {})
                self.ways[e["id"]] = {"nodes": ns, "tags": tags, "oneway": oneway(tags)}
                for i in range(len(ns) - 1):
                    a, b = ns[i], ns[i + 1]
                    self.adj[a].append((b, e["id"], 1))     # a -> b runs along the way
                    self.adj[b].append((a, e["id"], -1))
                    pa, pb = self.coord[a], self.coord[b]
                    n = max(1, int(dist(pa, pb) // 100))
                    for s in range(n + 1):
                        q = interp(pa, pb, s / n)
                        self.grid.add(q[0], q[1], (e["id"], i))
            elif e["type"] == "node":
                if e.get("tags", {}).get("highway") == "speed_camera":
                    self.cam_nodes.append(e)
                member_nodes[e["id"]] = (e["lat"], e["lon"])
            elif e["type"] == "relation":
                self.relations.append(e)
        self.member_nodes = member_nodes

    def can_travel(self, wid, direction):
        ow = self.ways[wid]["oneway"]
        return ow == 0 or ow == direction

    def segments_near(self, p, radius):
        seen, out = set(), []
        for wid, i in self.grid.near(p[0], p[1]):
            if (wid, i) in seen:
                continue
            seen.add((wid, i))
            ns = self.ways[wid]["nodes"]
            d, t, q = project(p, self.coord[ns[i]], self.coord[ns[i + 1]])
            if d <= radius:
                out.append((d, wid, i, t, q))
        return out


def same_road(t1, t2):
    for k in ("ref", "name"):
        if t1.get(k) and t1.get(k) == t2.get(k):
            return True
    return False


def walk_upstream(net, start, downstream, point, wid, length_m, max_paths=4):
    """Follow the road back from `start` (traffic flows start -> downstream -> camera).

    Returns up to `max_paths` (points from the far end to the camera, length) pairs: where
    traffic can reach the camera along more than one road (the same road round a corner and a
    road straight ahead, say), each one is followed as its own branch. Within SIDE_ROADS_M of the
    camera, side roads joining at any angle are followed too, so drivers turning in close to a
    camera are still warned in good time."""
    def step_to(pts, length, cur, nxt):
        seg = dist(net.coord[cur], net.coord[nxt])
        if length + seg >= length_m:
            f = (length_m - length) / seg if seg else 0
            return pts + [interp(net.coord[cur], net.coord[nxt], f)], length_m
        return pts + [net.coord[nxt]], length + seg

    stack = [([point, net.coord[start]], dist(point, net.coord[start]), start, downstream, wid, {start, downstream})]
    done = []
    while stack and len(done) < max_paths:
        pts, length, cur, came_from, cur_way, seen = stack.pop()
        for _ in range(5000):
            if length >= length_m:
                break
            travel = bearing(pts[-1], pts[-2])           # direction of traffic leaving `cur`
            cands = []
            for other, w2, step in net.adj[cur]:
                if other == came_from or other in seen or other not in net.coord:
                    continue
                if not net.can_travel(w2, -step):        # traffic must be able to go other -> cur
                    continue
                defl = angle_diff(bearing(net.coord[other], net.coord[cur]), travel)
                same_way = w2 == cur_way
                road = same_way or same_road(net.ways[cur_way]["tags"], net.ways[w2]["tags"])
                if (road and defl <= 110) or defl <= 45 or (length < SIDE_ROADS_M and defl <= 120):
                    cands.append((defl + (0 if same_way else 10 if road else 30), other, w2, road, defl))
            if not cands:
                break
            cands.sort(key=lambda c: c[0])
            # Other good ways on (the same road, or nearly straight on) become branches.
            for _, other, w2, road, defl in cands[1:]:
                if len(done) + len(stack) + 1 >= max_paths:
                    break
                if road or defl <= 30 or length < SIDE_ROADS_M:
                    npts, nlen = step_to(pts, length, cur, other)
                    stack.append((npts, nlen, other, cur, w2, seen | {other}))
            _, nxt, w2, road, defl = cands[0]
            if not road and defl > 45:      # only side roads left: they are branches, the road itself ends here
                break
            pts, length = step_to(pts, length, cur, nxt)
            came_from, cur, cur_way = cur, nxt, w2
            seen.add(nxt)
        done.append((list(reversed(pts)), length))
    return done


def snaps_for(net, cam):
    """The road segment(s) a camera sits on: the best one, plus, for a camera placed beside a dual
    carriageway (official lists give roadside points), the other carriageway within 50 m, since the
    point may belong to either. A camera mapped as a node of a one-way carriageway is taken to
    check that carriageway only."""
    p = (cam["lat"], cam["lon"])
    wide = net.segments_near(p, PARTNER_M)
    near = [s for s in wide if s[0] <= SNAP_M]
    if not near:
        return []

    def score(s):
        d, wid, i, t, q = s
        tags = net.ways[wid]["tags"]
        hw = tags.get("highway", "").replace("_link", "")
        pen = 0 if CLASS_RANK.get(hw, 6) <= 3 else 6
        if tags.get("highway", "").endswith("_link"):
            pen += 4
        lim = ro.parse_limit(tags.get("maxspeed"), "kmh")
        if lim and cam["kmh"] and abs(lim - cam["kmh"]) < 4:
            pen -= 5
        return d + pen

    near.sort(key=score)
    best = near[0]
    out = [best]
    bw = best[1]
    on_node = min(dist(p, net.coord[n]) for n in net.ways[bw]["nodes"]) <= 1.5
    if net.ways[bw]["oneway"] and not on_node:
        ns = net.ways[bw]["nodes"]
        b1 = bearing(net.coord[ns[best[2]]], net.coord[ns[best[2] + 1]])
        for s in sorted(wide, key=lambda s: s[0]):
            d, wid, i, t, q = s
            if wid == bw or not net.ways[wid]["oneway"] or any(o[1] == wid for o in out):
                continue
            ns2 = net.ways[wid]["nodes"]
            diff = angle_diff(b1, bearing(net.coord[ns2[i]], net.coord[ns2[i + 1]]))
            if diff > 150:     # the other carriageway runs the opposite way alongside
                out.append(s)
                break
    return out


def direction_hint(net, cam, snap):
    """+1 / -1 (along / against the way) if OpenStreetMap clearly says which traffic the camera
    checks, for a camera node that is part of this way; None otherwise."""
    d, wid, i, t, q = snap
    way_nodes = set(net.ways[wid]["nodes"])
    for n in net.cam_nodes:
        if n["id"] not in way_nodes or dist((n["lat"], n["lon"]), (cam["lat"], cam["lon"])) > 15:
            continue
        v = str(n.get("tags", {}).get("direction", "")).lower()
        if v == "forward":
            return 1
        if v == "backward":
            return -1
    return None


def from_point(net, cam):
    """The 'from' point of an enforcement relation whose device is this camera, if any."""
    for r in net.relations:
        members = r.get("members", [])
        devices = [net.member_nodes.get(m["ref"]) for m in members if m["type"] == "node" and m.get("role") == "device"]
        if not any(p and dist(p, (cam["lat"], cam["lon"])) <= 25 for p in devices):
            continue
        for m in members:
            if m["type"] == "node" and m.get("role") == "from" and m["ref"] in net.member_nodes:
                return net.member_nodes[m["ref"]]
    return None


def approaches(net, cam):
    """Encoded approach polylines for one camera, and whether the direction was known."""
    paths = []   # (points, travel direction along its way, snap index)
    for si, snap in enumerate(snaps_for(net, cam)):
        d, wid, i, t, q = snap
        ns = net.ways[wid]["nodes"]
        for direction in (1, -1):
            if not net.can_travel(wid, direction):
                continue
            start, down = (ns[i], ns[i + 1]) if direction == 1 else (ns[i + 1], ns[i])
            for pts, length in walk_upstream(net, start, down, q, wid, cam["L"]):
                if length >= MIN_PATH_M:
                    paths.append((pts, direction, si))
    if not paths:
        return [], False
    known = False
    groups = {(p[2], p[1]) for p in paths}
    if len(groups) > 1:
        keep = None
        hint = direction_hint(net, cam, snaps_for(net, cam)[0])
        if hint is not None and (0, hint) in groups:
            keep = {(0, hint)}
        else:
            fp = from_point(net, cam)
            if fp:
                near_from = {(p[2], p[1]) for p in paths
                             if min(project(fp, a, b)[0] for a, b in zip(p[0], p[0][1:])) <= 40}
                if len(near_from) == 1:
                    keep = near_from
        if keep:
            paths, known = [p for p in paths if (p[2], p[1]) in keep], True
    return [encode(simplify(p[0])) for p in paths], known


# ---------- batches ----------

def batch_query(batch):
    ways = "".join(f'way(around:{c["L"] + 50},{c["lat"]:.6f},{c["lon"]:.6f})["highway"~"^({c["classes"]})(_link)?$"];'
                   + (f'way(around:{MINOR_M},{c["lat"]:.6f},{c["lon"]:.6f})["highway"~"^({MINOR})$"];' if c["minor"] else "")
                   for c in batch)
    cams = "".join(f'node(around:15,{c["lat"]:.6f},{c["lon"]:.6f})["highway"="speed_camera"];' for c in batch)
    rels = "".join(f'rel(around:25,{c["lat"]:.6f},{c["lon"]:.6f})["type"="enforcement"];' for c in batch)
    return f"""[out:json][timeout:180];
({ways});
out body geom qt;
({cams});
out body qt;
({rels})->.e;
.e out body qt;
node(r.e);
out body qt;"""


_next = [0]


def fetch_overpass(query):
    """Overpass with the servers taken in turn: a server that fails is skipped straight away
    (busy servers mostly answer 502/429 at once); only after every server has failed in a row
    is there a pause before the next round."""
    body = ro.urllib.parse.urlencode({"data": query}).encode()
    last = None
    for rnd in range(3):
        for _ in range(len(ENDPOINTS)):
            url = ENDPOINTS[_next[0] % len(ENDPOINTS)]
            if ro.remaining() < 90:
                raise RuntimeError(f"time budget used up (last error: {last})")
            t0 = time.time()
            try:
                req = ro.urllib.request.Request(url, data=body, headers={"User-Agent": ro.USER_AGENT})
                with ro.urllib.request.urlopen(req, timeout=min(240, ro.remaining() - 60)) as r:
                    data = json.loads(r.read().decode("utf-8"))
                if str(data.get("remark", "")).lower().startswith(("runtime error", "error")):
                    raise RuntimeError(data["remark"])
                return data["elements"]
            except Exception as e:
                last = e
                print(f"  {url.split('/')[2]} failed after {time.time() - t0:.0f}s: {str(e)[:120]}", flush=True)
                _next[0] += 1
        wait = max(0, min(60 * (rnd + 1), ro.remaining() - 120))
        print(f"  all servers failed; waiting {wait:.0f}s", flush=True)
        time.sleep(wait)
    raise RuntimeError(f"All Overpass servers failed: {last}")


def run_batch(batch, fetch, depth=0):
    """Approach paths for a batch of cameras; splits the batch if Overpass refuses it."""
    t0 = time.time()
    try:
        elements = fetch(batch_query(batch))
    except Exception as e:
        if len(batch) > 4 and depth < 2 and ro.remaining() > 300:
            ro.warn(f"Batch of {len(batch)} failed ({e}); trying in halves")
            half = len(batch) // 2
            return {**run_batch(batch[:half], fetch, depth + 1), **run_batch(batch[half:], fetch, depth + 1)}
        ro.warn(f"Batch of {len(batch)} cameras failed: {e}")
        return {}
    net = Net(elements)
    out = {}
    for c in batch:
        try:
            out[c["key"]] = approaches(net, c)
        except Exception as e:  # one odd camera shouldn't lose the batch
            ro.warn(f"Camera {c['key']}: {e}")
    print(f"  batch of {len(batch)}: {len(net.ways)} roads, {sum(1 for v in out.values() if v[0])} with paths, "
          f"{time.time() - t0:.0f}s", flush=True)
    return out


def days_since(date):
    try:
        return (datetime.date.today() - datetime.date.fromisoformat(date)).days
    except Exception:
        return 10 ** 6


def main(fetch=None, only=None):
    fetch = fetch or fetch_overpass
    only = set(only if only is not None else sys.argv[1:])
    regions = [(r, f, u) for r, f, u in SOURCES if not only or r in only]
    state, queues = {}, []
    for region, file, unit in regions:
        cams = load_cameras(region, file, unit)
        path = DATA / f"paths-{region}.json"
        old = json.loads(path.read_text()) if path.exists() else {}
        paths = {k: v for k, v in old.get("paths", {}).items() if k in cams}
        none = {k: v for k, v in old.get("none", {}).items() if k in cams}
        todo = [c for k, c in cams.items()
                if not (k in paths and days_since(paths[k].get("t")) < REFRESH_DAYS and paths[k].get("a") == ALGO)
                and not (k in none and days_since(none[k]) < RETRY_NONE_DAYS)]
        # New cameras first, then the oldest shapes; grouped by area so batches stay compact.
        todo.sort(key=lambda c: (c["key"] in paths, round(c["lat"] * 4) / 4, round(c["lon"] * 4) / 4, c["lat"]))
        # (new cameras first; then shapes from older rules or older than REFRESH_DAYS)
        batches = [todo[i:i + CHUNK] for i in range(0, len(todo), CHUNK)]
        state[region] = {"cams": cams, "paths": paths, "none": none, "path": path, "done": 0, "todo": len(todo)}
        queues.append((region, batches))
        print(f"{region}: {len(cams)} cameras, {len(paths)} with shapes, {len(todo)} to do", flush=True)

    # Take turns between regions so each makes progress within the time budget.
    turn = 0
    while any(b for _, b in queues):
        region, batches = queues[turn % len(queues)]
        turn += 1
        if not batches:
            continue
        if ro.remaining() < 120:
            print("Time budget used up; carrying on next run.")
            break
        batch = batches.pop(0)
        st = state[region]
        for k, (encoded, known) in run_batch(batch, fetch).items():
            st["done"] += 1
            if encoded:
                st["paths"][k] = {"t": TODAY, "a": ALGO, "p": encoded, **({"d": 1} if known else {})}
                st["none"].pop(k, None)
            else:
                st["none"][k] = TODAY
                st["paths"].pop(k, None)
        if fetch is fetch_overpass:
            time.sleep(1)

    changed = False
    summary = {}
    for region, st in state.items():
        n = len(st["cams"])
        stats = {"cameras": n, "with_paths": len(st["paths"]), "no_road": len(st["none"]),
                 "pending": n - len(st["paths"]) - len(st["none"]),
                 "direction_known": sum(1 for v in st["paths"].values() if v.get("d")),
                 "approaches": sum(len(v["p"]) for v in st["paths"].values())}
        summary[region] = stats
        out = {"source": "OpenStreetMap roads (c) OpenStreetMap contributors, ODbL",
               "version": 1, "updated": TODAY, "stats": stats,
               "paths": dict(sorted(st["paths"].items())), "none": dict(sorted(st["none"].items()))}
        old = json.loads(st["path"].read_text()) if st["path"].exists() else None
        if old is None or old.get("paths") != out["paths"] or old.get("none") != out["none"]:
            st["path"].write_text(json.dumps(out, separators=(",", ":")))
            changed = True
    print(json.dumps(summary, indent=1))
    ro.set_output("paths_changed", str(changed).lower())
    return summary


if __name__ == "__main__":
    main()
