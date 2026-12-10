#!/usr/bin/env python3
"""Build the speed-limit map the app uses for the limit sign in its header.

Reads OpenStreetMap road data (one .osm.pbf per region, already cut down to roads with
`osmium tags-filter`) and writes small squares the app downloads for where you are. They're
published on the `limits` branch and served by a separate Render static site. Render doesn't let
other sites read plain JSON without extra settings, so each file is a script that hands its data
to the app (LIMMETA(...) / LIMSQ(...)), which a page can load from any address:

    OUT/meta.js                 LIMMETA({v: build id, lat/lon: square size, idx: squares that exist, counts})
    OUT/c/<la>/<lo>.js          LIMSQ("<la>/<lo>", square), la = floor(lat/0.05), lo = floor(lon/0.08)
    OUT/index.html              what this is, with the OpenStreetMap credit

Each square:  {"u": "mph"|"kmh", "w": [[forward, backward, flags, polyline], ...]}
  forward / backward  limit for traffic going along / against the drawn direction; 0 = not known
  flags               1 one-way (drawn in the direction of travel), 2 estimated from the type of road
  polyline            Google-encoded points (1e-5 degrees), counted from the square's south-west corner

Where a limit comes from, best first:
  1. maxspeed (and maxspeed:forward / :backward), as posted
  2. maxspeed:type, source:maxspeed, zone:maxspeed, zone:traffic: the legal limit for that kind of road
  3. estimated (flag 2), only where the law leaves little doubt:
       UK: motorway 70; lit roads 30 (20 in Wales); unlit A/B/minor roads 60, or 70 if dual carriageway
       Italy: motorway 130; motorroad=yes 110
  Anything else is left as 0 (not known); the app then shows no limit rather than guess.

Usage: build_limits.py OUT region=file.osm.pbf [region=file.osm.pbf ...]
Regions: eng, sct, wal, nir (miles per hour), ita (km/h). Files are read in the order given and a road
already read is skipped, so for Northern Ireland pass the whole-UK extract as nir after eng, sct and wal:
what's left is Northern Ireland (roads outside its rough box are ignored, as a safety net).
"""
import json
import math
import os
import re
import sys
import time
from collections import defaultdict

import osmium

LAT_STEP, LON_STEP = 0.05, 0.08          # about 5.5 km x 5 km in the UK, 5.5 x 6.5 km in Italy
Q = 100000                               # 1e-5 degree units
QLAT, QLON = round(LAT_STEP * Q), round(LON_STEP * Q)
TOL_M = 3.0                              # simplification tolerance (keeps bends for heading matching)
MAX_SEG_M = 400.0                        # long straight segments get extra points so each sits in few squares

ROADS = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
         "secondary", "secondary_link", "tertiary", "tertiary_link", "unclassified",
         "residential", "living_street", "road"}
UK_REGIONS = {"eng", "sct", "wal", "nir"}
NIR_BOX = (54.0, 55.32, -8.25, -5.40)    # lat min/max, lon min/max around Northern Ireland
REGIONS = UK_REGIONS | {"ita"}

MPH = 1.609344
KMH_AS_MPH = {16: 10, 32: 20, 48: 30, 64: 40, 80: 50, 96: 60, 97: 60, 112: 70, 113: 70}

# Legal limits named by maxspeed=*, maxspeed:type=*, source:maxspeed=* and friends
UK_TYPES = {"nsl_single": 60, "nsl_dual": 70, "motorway": 70, "nsl_restricted": 30,
            "restricted": 30, "zone20": 20, "zone30": 30, "zone40": 40, "zone10": 10, "zone15": 15}
IT_TYPES = {"urban": 50, "rural": 90, "trunk": 110, "motorway": 130, "zone30": 30, "zone20": 20}


def unit_of(region):
    return "mph" if region in UK_REGIONS else "kmh"


def typed_limit(val, region):
    """'GB:nsl_single' -> 60 (mph), 'IT:urban' -> 50 (km/h); None if not a known legal-limit name."""
    v = val.strip().lower().replace(" ", "")
    if ":" not in v:
        return None
    cc, kind = v.split(":", 1)
    if region in UK_REGIONS and cc in ("gb", "uk", "gb-wls", "gb-sct", "gb-eng", "gb-nir"):
        if kind in ("nsl_restricted", "restricted"):
            return 20 if region == "wal" else 30
        return UK_TYPES.get(kind)
    if region == "ita" and cc == "it":
        return IT_TYPES.get(kind)
    return None


def parse_speed(val, region):
    """A maxspeed value in the region's own unit: (limit, estimated) or None."""
    if not val:
        return None
    v = val.strip().lower()
    t = typed_limit(v, region)
    if t:
        return t, False
    m = re.fullmatch(r"(\d{1,3}(?:\.\d+)?)\s*(mph|km/h|kmh|kph)?", v)
    if not m:
        return None                      # none, signals, variable, walk, "30;50", conditional...
    n, u = float(m.group(1)), m.group(2)
    est = False
    if unit_of(region) == "mph":
        if u == "mph":
            lim = n
        elif u:                          # explicit km/h on a UK road
            lim = n / MPH
        elif int(n) in KMH_AS_MPH:       # bare km/h, as OSM intends: 48 -> 30 mph
            lim = KMH_AS_MPH[int(n)]
        elif n % 5 == 0 and n <= 70:     # bare "30" in the UK almost always means 30 mph
            lim, est = n, True
        else:
            lim = n / MPH
        lim = int(round(lim / 5.0) * 5) if abs(lim - round(lim / 5.0) * 5) < 1.2 else int(round(lim))
        return (lim, est) if 5 <= lim <= 70 else None
    lim = n * MPH if u == "mph" else n
    lim = int(round(lim))
    return (lim, False) if 5 <= lim <= 150 else None


def way_limits(tags, hw, region):
    """(forward, backward, estimated) for a way; 0 where unknown."""
    get = tags.get
    both = parse_speed(get("maxspeed"), region)
    fwd = parse_speed(get("maxspeed:forward"), region) or both
    bwd = parse_speed(get("maxspeed:backward"), region) or both
    if fwd or bwd:
        est = bool((fwd and fwd[1]) or (bwd and bwd[1]))
        return (fwd[0] if fwd else 0), (bwd[0] if bwd else 0), est
    for k in ("maxspeed:type", "source:maxspeed", "zone:maxspeed", "zone:traffic"):
        t = get(k)
        if t:
            lim = typed_limit(t, region)
            if lim:
                # zone:traffic only says urban/rural; the posted limit could differ, so call it estimated
                return lim, lim, k == "zone:traffic"
    lim = default_limit(tags, hw, region)
    return (lim, lim, True) if lim else (0, 0, False)


def default_limit(tags, hw, region):
    get = tags.get
    if region == "ita":
        if hw == "motorway":
            return 130
        if get("motorroad") == "yes":
            return 110
        return 0
    if hw == "motorway":
        return 70
    if hw in ("motorway_link", "living_street", "road") or hw.endswith("_link"):
        return 0
    lit = get("lit")
    if lit == "yes":
        return 20 if region == "wal" else 30            # a "restricted road": street lights
    if lit == "no" and hw in ("trunk", "primary", "secondary", "tertiary", "unclassified"):
        dual = get("dual_carriageway") == "yes" or (get("oneway") == "yes" and hw in ("trunk", "primary"))
        return 70 if dual else 60                       # national speed limit
    return 0


def oneway_of(tags, hw):
    o = tags.get("oneway")
    if o in ("yes", "true", "1"):
        return 1
    if o == "-1":
        return -1
    if o == "no":
        return 0
    if hw in ("motorway", "motorway_link") or tags.get("junction") in ("roundabout", "circular"):
        return 1
    return 0


# ---- geometry ----
def simplify(pts):
    """Douglas-Peucker in local metres. pts: [(lat, lon)]."""
    n = len(pts)
    if n < 3:
        return pts
    k = math.cos(math.radians(pts[0][0])) * 111320.0
    xy = [(p[1] * k, p[0] * 110540.0) for p in pts]
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    tol2 = TOL_M * TOL_M
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        ax, ay = xy[a]
        bx, by = xy[b]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            if L2 == 0:
                d2 = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = ((px - ax) * dx + (py - ay) * dy) / L2
                t = 0.0 if t < 0 else 1.0 if t > 1 else t
                qx, qy = ax + t * dx - px, ay + t * dy - py
                d2 = qx * qx + qy * qy
            if d2 > best:
                best, bi = d2, i
        if best > tol2:
            keep[bi] = True
            stack.append((a, bi))
            stack.append((bi, b))
    return [p for p, kp in zip(pts, keep) if kp]


def densify(pts):
    out = [pts[0]]
    for p in pts[1:]:
        q = out[-1]
        k = math.cos(math.radians(q[0])) * 111320.0
        d = math.hypot((p[0] - q[0]) * 110540.0, (p[1] - q[1]) * k)
        if d > MAX_SEG_M:
            n = int(d // MAX_SEG_M) + 1
            for j in range(1, n):
                f = j / n
                out.append((q[0] + (p[0] - q[0]) * f, q[1] + (p[1] - q[1]) * f))
        out.append(p)
    return out


def enc_num(v, out):
    v = ~(v << 1) if v < 0 else (v << 1)
    while v >= 0x20:
        out.append(chr((0x20 | (v & 0x1f)) + 63))
        v >>= 5
    out.append(chr(v + 63))


def encode(qpts, origin):
    out = []
    plat, plon = origin
    for la, lo in qpts:
        enc_num(la - plat, out)
        enc_num(lo - plon, out)
        plat, plon = la, lo
    return "".join(out)


def cell_of(qla, qlo):
    return (qla // QLAT, qlo // QLON)


class Builder:
    def __init__(self):
        self.cells = defaultdict(list)         # (la, lo) -> [record]
        self.units = {}                        # (la, lo) -> unit
        self.seen = set()                      # way ids already done (extracts overlap at borders)
        self.stats = defaultdict(lambda: defaultdict(int))

    def add_way(self, wid, tags, coords, region):
        hw = tags.get("highway")
        if hw not in ROADS or len(coords) < 2 or wid in self.seen:
            return
        if tags.get("area") == "yes":
            return
        if region == "nir":
            la, lo = coords[len(coords) // 2]
            if not (NIR_BOX[0] <= la <= NIR_BOX[1] and NIR_BOX[2] <= lo <= NIR_BOX[3]):
                return
        self.seen.add(wid)
        fwd, bwd, est = way_limits(tags, hw, region)
        ow = oneway_of(tags, hw)
        if ow == -1:
            coords = coords[::-1]
            fwd, bwd = bwd, fwd
            ow = 1
        if ow:
            bwd = fwd
        st = self.stats[region]
        st["ways"] += 1
        st["unknown" if not (fwd or bwd) else "estimated" if est else "posted"] += 1
        flags = (1 if ow else 0) | (2 if est and (fwd or bwd) else 0)
        pts = densify(simplify(coords))
        q = [(round(a * Q), round(b * Q)) for a, b in pts]
        # Split into runs per square; a segment crossing an edge goes into both squares.
        runs = {}
        for i in range(len(q) - 1):
            a, b = q[i], q[i + 1]
            if a == b:
                continue
            for c in {cell_of(*a), cell_of(*b)}:
                r = runs.get(c)
                if r and r[-1][-1] == a:
                    r[-1].append(b)
                elif r is not None:
                    r.append([a, b])
                else:
                    runs[c] = [[a, b]]
        unit = unit_of(region)
        for c, rs in runs.items():
            self.units.setdefault(c, unit)
            if self.units[c] != unit:
                continue
            origin = (c[0] * QLAT, c[1] * QLON)
            for r in rs:
                self.cells[c].append([fwd, bwd, flags, encode(r, origin)])

    def write(self, out):
        os.makedirs(os.path.join(out, "c"), exist_ok=True)
        total, rows = 0, defaultdict(list)
        for (la, lo), recs in self.cells.items():
            if not recs:
                continue
            d = os.path.join(out, "c", str(la))
            os.makedirs(d, exist_ok=True)
            recs.sort(key=lambda r: (r[3]))      # stable output: same data, same file
            body = json.dumps({"u": self.units[(la, lo)], "w": recs}, separators=(",", ":"))
            with open(os.path.join(d, f"{lo}.js"), "w") as f:
                f.write(f'LIMSQ("{la}/{lo}",{body})')
            total += len(body)
            rows[la].append(lo)
        # Which squares exist, as runs per row: {"la": [[lo_from, lo_to], ...]}, so the app never asks for sea
        idx = {}
        for la, los in rows.items():
            los.sort()
            runs = [[los[0], los[0]]]
            for lo in los[1:]:
                if lo == runs[-1][1] + 1:
                    runs[-1][1] = lo
                else:
                    runs.append([lo, lo])
            idx[str(la)] = runs
        meta = {"v": time.strftime("%Y%m%d%H%M", time.gmtime()), "lat": LAT_STEP, "lon": LON_STEP,
                "cells": sum(len(v) for v in rows.values()), "bytes": total,
                "regions": {k: dict(v) for k, v in self.stats.items()}}
        with open(os.path.join(out, "meta.js"), "w") as f:
            f.write("LIMMETA(" + json.dumps(dict(meta, idx=idx), separators=(",", ":")) + ")")
        with open(os.path.join(out, "index.html"), "w") as f:
            f.write(INDEX_HTML.format(v=meta["v"], n=meta["cells"]))
        return meta


INDEX_HTML = """<!doctype html><meta charset="utf-8"><title>Speed-limit map</title>
<p>Speed-limit map for <a href="https://gps-speedometer.onrender.com">GPS Speedometer</a>, built {v} ({n} squares).
Built weekly from <a href="https://www.openstreetmap.org">OpenStreetMap</a> data, &copy; OpenStreetMap contributors,
available under the <a href="https://www.openstreetmap.org/copyright">Open Database Licence</a>.
Source: <a href="https://github.com/gutidea-ops/gps-speedometer">github.com/gutidea-ops/gps-speedometer</a>.</p>
"""


class Handler(osmium.SimpleHandler):
    def __init__(self, builder, region):
        super().__init__()
        self.b, self.region, self.n = builder, region, 0

    def way(self, w):
        hw = w.tags.get("highway")
        if hw not in ROADS:
            return
        try:
            coords = [(n.location.lat, n.location.lon) for n in w.nodes if n.location.valid()]
        except osmium.InvalidLocationError:
            return
        self.b.add_way(w.id, dict(w.tags), coords, self.region)
        self.n += 1
        if self.n % 500000 == 0:
            print(f"  {self.region}: {self.n:,} roads", flush=True)


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    out, jobs = argv[1], []
    for a in argv[2:]:
        region, _, path = a.partition("=")
        if region not in REGIONS:
            print(f"unknown region {region}")
            return 2
        if not os.path.exists(path):
            print(f"skipping {region}: {path} missing")
            continue
        jobs.append((region, path))
    if not jobs:
        print("nothing to build")
        return 1
    b = Builder()
    for region, path in jobs:
        t0 = time.time()
        Handler(b, region).apply_file(path, locations=True, idx="flex_mem")
        print(f"{region}: {dict(b.stats[region])} in {time.time() - t0:.0f}s", flush=True)
    meta = b.write(out)
    print(json.dumps(meta, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
