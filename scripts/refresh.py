#!/usr/bin/env python3
"""Refresh the speedometer's camera list from Police Scotland Safety Cameras.

Run weekly by .github/workflows/refresh-cameras.yml, or by hand:
    python3 scripts/refresh.py

It downloads the two data files the safetycameras.gov.scot map uses, checks
they look sane, rebuilds data/cameras.json and the list embedded in index.html,
and keeps dormant sites that are no longer on the active list. If anything
looks wrong it exits with an error and changes nothing.
"""
import datetime
import json
import math
import os
import pathlib
import re
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = "https://safetycameras.gov.scot"
SITES_URL = BASE + "/media/1312/sites.json"
AVERAGE_URL = BASE + "/media/1166/average.json"
USER_AGENT = "gps-speedometer-refresh/1.0 (+https://github.com/gutidea-ops/gps-speedometer)"

INDEX = ROOT / "index.html"
CAMERAS = ROOT / "data" / "cameras.json"
RAW_SITES = ROOT / "data" / "police-scotland-sites.json"
RAW_AVERAGE = ROOT / "data" / "police-scotland-average.json"

TYPES = {"Mobile": "M", "Fixed Speed": "F", "Red Light": "R", "Dual": "D"}
AREAS = {"North": "N", "East": "E", "West": "W"}
MIN_CAMERAS = 200  # the live list had 338 in December 2026; far fewer means a broken download


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8-sig"))
    except Exception as e:  # network error, HTML error page, bad JSON
        fail(f"Could not download {url}: {e}")


def distance_m(lat1, lon1, lat2, lon2):
    r = math.radians
    x = math.sin(r(lat2 - lat1) / 2)
    y = math.sin(r(lon2 - lon1) / 2)
    return 12742000 * math.asin(math.sqrt(x * x + math.cos(r(lat1)) * math.cos(r(lat2)) * y * y))


def clean(text):
    return " ".join(str(text).split())


def build(sites, previous):
    if not isinstance(sites, list) or len(sites) < MIN_CAMERAS:
        fail(f"Expected at least {MIN_CAMERAS} cameras, got {len(sites) if isinstance(sites, list) else type(sites).__name__}")
    active = []
    for s in sites:
        kind = TYPES.get(s.get("Camera Type"))
        if kind is None:
            fail(f"Unknown camera type {s.get('Camera Type')!r} at {s.get('Description of Enforcement Location')!r}")
        try:
            lat, lon = float(s["Latitude"]), float(s["Longitude"])
        except (KeyError, TypeError, ValueError):
            fail(f"Bad coordinates: {s}")
        if not (54.5 < lat < 61 and -8.5 < lon < -0.5):
            fail(f"Coordinates outside Scotland: {s}")
        try:
            limit = int(s.get("Speed Limit"))
        except (TypeError, ValueError):
            limit = "NSL"
        active.append([
            clean(s.get("Description of Enforcement Location", "")),
            AREAS.get(s.get("Area"), "?"),
            clean(s.get("Local Authority", "")),
            round(lat, 6),
            round(lon, 6),
            kind,
            limit,
            0,
        ])
    # Keep known dormant sites unless the same spot is back on the active list.
    dormant = [
        r for r in previous
        if r[7] == 1 and min(distance_m(r[3], r[4], a[3], a[4]) for a in active) > 60
    ]
    return active + dormant


def replace_between(text, start, end, value):
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.S)
    if len(pattern.findall(text)) != 1:
        fail(f"Marker {start} not found exactly once in index.html")
    return pattern.sub(lambda _: start + value + end, text)


def set_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"{name}={value}\n")


def main():
    today = datetime.date.today().isoformat()
    previous = json.loads(CAMERAS.read_text(encoding="utf-8"))
    sites = download(SITES_URL)
    average = download(AVERAGE_URL)
    if not isinstance(average, list) or not all({"origin", "destination", "title"} <= set(a) for a in average):
        fail("Average speed file has an unexpected shape")

    cameras = build(sites, previous)
    cams_changed = cameras != previous
    old_average = json.loads(RAW_AVERAGE.read_text(encoding="utf-8")) if RAW_AVERAGE.exists() else None
    avg_changed = average != old_average

    html = INDEX.read_text(encoding="utf-8")
    html = replace_between(html, "/*CHECKED*/", "/*CHECKED_END*/", f"'{today}'")
    if cams_changed:
        compact = json.dumps(cameras, separators=(",", ":"), ensure_ascii=False)
        html = replace_between(html, "/*CAMS_START*/", "/*CAMS_END*/", compact)
        html = replace_between(html, "/*DATA_DATE*/", "/*DATA_DATE_END*/", f"'{today}'")
        CAMERAS.write_text(compact, encoding="utf-8")
        RAW_SITES.write_text(json.dumps(sites, indent=1, ensure_ascii=False), encoding="utf-8")
    if avg_changed:
        RAW_AVERAGE.write_text(json.dumps(average, indent=1, ensure_ascii=False), encoding="utf-8")
    INDEX.write_text(html, encoding="utf-8")

    def counts(rows):
        c = {}
        for r in rows:
            key = ("dormant " if r[7] else "") + {"F": "fixed", "M": "mobile", "R": "red light", "D": "red light + speed"}[r[5]]
            c[key] = c.get(key, 0) + 1
        return ", ".join(f"{v} {k}" for k, v in sorted(c.items()))

    print(f"Checked {today}: {len(cameras)} cameras ({counts(cameras)})")
    if cams_changed:
        before = {(r[0], r[3], r[4]) for r in previous}
        after = {(r[0], r[3], r[4]) for r in cameras}
        for name, *_ in sorted(after - before):
            print(f"  added: {name}")
        for name, *_ in sorted(before - after):
            print(f"  removed: {name}")
    else:
        print("Camera list unchanged.")
    if avg_changed:
        print("::warning::Average speed routes changed on safetycameras.gov.scot. The zones in index.html need a manual update.")
    set_output("cams_changed", str(cams_changed).lower())
    set_output("avg_changed", str(avg_changed).lower())


if __name__ == "__main__":
    main()
