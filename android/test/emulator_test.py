#!/usr/bin/env python3
"""Drive the Android app on an emulator, the way it's used in a car, and check alerts keep working:

  1. open the app, accept the terms, drive up to a camera (app on screen)
  2. press Home and drive up to a second camera (app in the background)
  3. take an incoming call, answer it, and drive up to a third camera during the call

GPS comes from the emulator (NMEA sentences, 1 per second, ~35 mph along the cameras' real road shapes);
the page is read through WebView DevTools (debug build only); beeps and speech are read from logcat.
Writes test-out/results.json, screenshots and logcat. Exit code 1 if anything failed.
Run by .github/workflows/build-android.yml inside reactivecircus/android-emulator-runner.
"""
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.request

import websocket  # websocket-client

PKG = "com.gutidea.gpsspeedometer"
APK = sys.argv[1] if len(sys.argv) > 1 else "android/app/build/outputs/apk/debug/app-debug.apk"
OUT = "test-out"
CAMERAS = [  # Great Western Road, Glasgow (all 30 mph, fixed)
    ("A: app on screen", "55.89351,-4.33372"),
    ("B: app in the background (Home)", "55.90052,-4.35734"),
    ("C: during a phone call", "55.88479,-4.31017"),
]
os.makedirs(OUT, exist_ok=True)
results = []


def run(*a, timeout=60):
    return subprocess.run(a, capture_output=True, text=True, timeout=timeout)


def adb(*a, timeout=60):
    return run("adb", *a, timeout=timeout)


def check(name, ok, detail=""):
    results.append({"check": name, "ok": bool(ok), "detail": str(detail)})
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail != "" else ""), flush=True)


def shot(name):
    png = subprocess.run(["adb", "exec-out", "screencap", "-p"], capture_output=True, timeout=30).stdout
    with open(f"{OUT}/{name}.png", "wb") as f:
        f.write(png)


# ---- road shapes ----
def dec(s):
    pts, i, la, lo = [], 0, 0, 0
    while i < len(s):
        v = []
        for _ in range(2):
            sh = r = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                r |= (b & 31) << sh
                sh += 5
                if b < 32:
                    break
            v.append(~(r >> 1) if r & 1 else r >> 1)
        la += v[0]
        lo += v[1]
        pts.append((la / 1e5, lo / 1e5))
    return pts


def bearing(a, b):
    y = math.sin(math.radians(b[1] - a[1])) * math.cos(math.radians(b[0]))
    x = (math.cos(math.radians(a[0])) * math.sin(math.radians(b[0]))
         - math.sin(math.radians(a[0])) * math.cos(math.radians(b[0])) * math.cos(math.radians(b[1] - a[1])))
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def approach(key, step=15.6):
    """Points ~1 s apart at 35 mph along the longest way in, ending ~60 m past the camera."""
    paths = json.load(open("data/paths-sc.json"))["paths"][key]["p"]
    path = max((dec(p) for p in paths), key=len)
    pts, carry = [], 0.0
    for a, b in zip(path, path[1:]):
        d = math.hypot((b[0] - a[0]) * 110540, (b[1] - a[1]) * 111320 * math.cos(math.radians(a[0])))
        h = bearing(a, b)
        x = carry
        while x < d:
            f = x / d
            pts.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, h))
            x += step
        carry = x - d
    la, lo, h = pts[-1]
    for k in range(1, 5):  # carry on past the camera
        dist = k * step
        pts.append((la + dist * math.cos(math.radians(h)) / 110540,
                    lo + dist * math.sin(math.radians(h)) / (111320 * math.cos(math.radians(la))), h))
    return pts[-75:]


def nmea(body):
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return f"${body}*{cs:02X}"


FEED = {"mode": "rmc"}  # chosen by calibrate(): how the emulator takes positions with speed and course


def fix(lat, lon, course, knots=30.3):
    if FEED["mode"] == "geofix":
        adb("emu", "geo", "fix", f"{lon:.6f}", f"{lat:.6f}", "40", "10", f"{knots:.1f}")
        return
    t = time.gmtime()
    hms, dmy = time.strftime("%H%M%S", t), time.strftime("%d%m%y", t)
    la, lo = abs(lat), abs(lon)
    lat_s = f"{int(la):02d}{(la - int(la)) * 60:07.4f}"
    lon_s = f"{int(lo):03d}{(lo - int(lo)) * 60:07.4f}"
    ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    if FEED["mode"] == "gga+rmc":
        adb("emu", "geo", "nmea", nmea(f"GPGGA,{hms}.00,{lat_s},{ns},{lon_s},{ew},1,10,0.8,40.0,M,0.0,M,,"))
    adb("emu", "geo", "nmea", nmea(f"GPRMC,{hms}.00,A,{lat_s},{ns},{lon_s},{ew},{knots:.1f},{course:.1f},{dmy},,,A"))


# ---- the page, through DevTools ----
class Page:
    def __init__(self):
        sock = None
        for _ in range(90):
            m = re.findall(r"@(webview_devtools_remote_\d+)", adb("shell", "cat", "/proc/net/unix").stdout)
            if m:
                sock = m[-1]
                break
            time.sleep(1)
        if not sock:
            raise RuntimeError("no WebView DevTools socket")
        adb("forward", "tcp:9222", "localabstract:" + sock)
        for _ in range(60):
            try:
                pages = [p for p in json.load(urllib.request.urlopen("http://127.0.0.1:9222/json", timeout=5))
                         if p.get("type") == "page"]
                if pages:
                    break
            except Exception:
                pass
            time.sleep(1)
        self.ws = websocket.create_connection(pages[0]["webSocketDebuggerUrl"], suppress_origin=True, timeout=20)
        self.n = 0

    def js(self, expr):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": "Runtime.evaluate",
                                 "params": {"expression": expr, "returnByValue": True, "awaitPromise": True}}))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("id") == self.n:
                return r.get("result", {}).get("result", {}).get("value")


STATE = """({spd:document.getElementById('spd').textContent,
 alert:!document.getElementById('alert').hidden,
 atype:document.getElementById('atype').textContent,
 status:document.getElementById('stxt').textContent,
 vis:document.visibilityState})"""


def log_since(mark):
    return [l for l in adb("logcat", "-d", "-s", "GPSSpeedometer:I").stdout.splitlines()
            if "GPSSpeedometer" in l][mark:]


def drive(page, label, key, shot_name):
    mark = len(log_since(0))
    pts = approach(key)
    seen, speeds = None, []
    for i, (la, lo, h) in enumerate(pts):
        fix(la, lo, h)
        time.sleep(1.0)
        st = page.js(STATE) or {}
        speeds.append(st.get("spd"))
        if st.get("alert") and seen is None:
            seen = (i, st)
            shot(shot_name)
    got = page.js("__fixes.slice(-3)")
    print("  last fixes the page got:", got, flush=True)
    new = log_since(mark)
    says = [l for l in new if " say " in l]
    beeps = [l for l in new if " beep " in l]
    check(f"{label}: speed from GPS", any(s and s.isdigit() and int(s) >= 30 for s in speeds), speeds[-8:])
    check(f"{label}: camera alert on screen", seen is not None,
          f"after {seen[0] + 1} fixes, {seen[1].get('atype')}, page {seen[1].get('vis')}" if seen else "")
    check(f"{label}: warning spoken", bool(says), says[-1].split(": ", 1)[-1] if says else "")
    check(f"{label}: beep played", bool(beeps), beeps[-1].split(": ", 1)[-1] if beeps else "")
    return seen


RECORD = """(function(){if(window.__fixes)return;const o=window.__androidLoc;window.__fixes=[];
 window.__androidLoc=p=>{__fixes.push(p);if(__fixes.length>500)__fixes.shift();if(o)o(p)}})()"""


def calibrate(page):
    """Try each way of sending positions; keep the first that moves with a speed (else one that moves)."""
    pts = approach(CAMERAS[0][1])[:4]
    found = {}
    for mode in ("rmc", "gga+rmc", "geofix"):
        FEED["mode"] = mode
        page.js("__fixes.length=0")
        for la, lo, h in pts:
            fix(la, lo, h)
            time.sleep(1.2)
        got = page.js("__fixes.slice()") or []
        moved = len({(round(f["lat"], 5), round(f["lon"], 5)) for f in got}) >= 3
        speed = any((f.get("spd") or 0) > 5 for f in got)
        found[mode] = {"fixes": len(got), "moved": moved, "speed": speed, "last": got[-1] if got else None}
        if moved and speed:
            break
    pick = next((m for m, r in found.items() if r["moved"] and r["speed"]), None) or \
        next((m for m, r in found.items() if r["moved"]), "rmc")
    FEED["mode"] = pick
    check("emulator GPS feed works (moves" + (" with speed)" if found[pick]["speed"] else ", no speed)"),
          found[pick]["moved"], f"using {pick}; tried {found}")


def service_running():
    out = adb("shell", "dumpsys", "activity", "services", PKG).stdout
    return "LocationService" in out and "isForeground=true" in out


def main():
    adb("logcat", "-c")
    r = adb("install", "-r", "-g", APK, timeout=180)
    check("install", r.returncode == 0, r.stdout.strip()[-80:] + r.stderr.strip()[-200:])
    for p in ("ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION", "POST_NOTIFICATIONS"):
        adb("shell", "pm", "grant", PKG, "android.permission." + p)
    la, lo, h = approach(CAMERAS[0][1])[0]
    fix(la, lo, h)
    adb("shell", "am", "start", "-W", "-n", PKG + "/.MainActivity", timeout=90)
    page = Page()
    ok = False
    for _ in range(90):
        if page.js("!!document.getElementById('d-ok')&&document.readyState==='complete'"):
            ok = True
            break
        time.sleep(1)
    check("site loads in the app", ok)
    check("page sees the app (window.AndroidApp)", page.js("!!window.AndroidApp"))
    shot("1-opened")
    page.js(RECORD)
    page.js("document.getElementById('d-ok').click()")
    time.sleep(4)
    check("location service running in the foreground after Accept", service_running())
    notif = adb("shell", "dumpsys", "notification", "--noredact").stdout
    check("ongoing notification shown", PKG in notif and "driving" in notif)
    calibrate(page)

    drive(page, CAMERAS[0][0], CAMERAS[0][1], "2-alert-on-screen")

    adb("shell", "input", "keyevent", "KEYCODE_HOME")
    time.sleep(3)
    check("app really in the background", page.js("document.visibilityState") == "hidden",
          page.js("document.visibilityState"))
    shot("3-home-screen")
    drive(page, CAMERAS[1][0], CAMERAS[1][1], "4-home-while-alert")
    check("location service still running in the background", service_running())

    num = "07700900123"
    adb("emu", "gsm", "call", num)
    time.sleep(4)
    adb("emu", "gsm", "accept", num)
    time.sleep(3)
    shot("5-in-call")
    drive(page, CAMERAS[2][0], CAMERAS[2][1], "6-in-call-while-alert")
    adb("emu", "gsm", "cancel", num)
    time.sleep(2)

    adb("shell", "am", "start", "-n", PKG + "/.MainActivity")
    time.sleep(3)
    st = page.js(STATE) or {}
    check("back in the app: page alive and visible", st.get("vis") == "visible", st)
    shot("7-back-in-app")
    pid = adb("shell", "pidof", PKG).stdout.strip()
    crash = adb("logcat", "-d", "-b", "crash").stdout
    check("no crash", bool(pid) and PKG not in crash, crash[-300:])

    with open(f"{OUT}/logcat.txt", "w") as f:
        f.write(adb("logcat", "-d", "-v", "time", "GPSSpeedometer:I", "chromium:W", "AndroidRuntime:E", "*:S").stdout)
    with open(f"{OUT}/results.json", "w") as f:
        json.dump(results, f, indent=1)
    failed = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as e:  # keep whatever was gathered
        check("test ran to the end", False, repr(e))
        with open(f"{OUT}/results.json", "w") as f:
            json.dump(results, f, indent=1)
        code = 1
    sys.exit(code)
