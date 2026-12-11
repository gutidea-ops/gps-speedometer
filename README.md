# GPS Speedometer

A single-page speedometer that reads your phone's GPS, with mph / km/h, trip stats, night mode and speed camera alerts for the UK and Italy.

Open it from an https:// address in Safari or Chrome, tap "Accept and start" on the opening notice and allow location access: the speedometer and camera alerts then run by themselves until you close the page. Trip details (distance, time, top and average speed) are recorded only after Start in the Trip details panel; Stop pauses, Reset clears. Add it to your home screen to use it like an app.

## Camera alerts

- All 338 active camera locations published by Police Scotland Safety Cameras (https://safetycameras.gov.scot/cameras/safety-camera-locations/), from the site's own map data: 66 fixed, 265 mobile van sites, 7 red light / red light + speed. North, East and West units. Downloaded 5 December 2026.
- 15 dormant sites (from the official dormant list) are included but stay silent unless "Dormant sites" is switched on.
- Alerts follow the main navigation apps: 500 m before cameras where the limit is under 60 km/h (30 mph or 50 km/h), 750 m up to 99 km/h (40-60 mph, 70-90 km/h) and 1.5 km above (HERE's defaults), or earlier if you're faster, never under 15 seconds ahead (TomTom's default). Beep and optional voice; the banner turns red if you are over the limit and stays until you pass the camera.
- Where the road's shape is known (`data/paths-*.json`, see below), only cameras on your road and in your direction count, and the distance is measured along the road, bends included. Elsewhere (and further out than the known stretch) a camera counts as ahead within 50° of your direction beyond 300 m, widening to 80° within 100 m.
- "Try a simulated drive" shows an alert after about 3 seconds (over the limit, then back under it) and repeats every 40 seconds or so.
- Average speed zones use the official start and end points. On the A9, A77, A90 and A82/A85 the route between them is approximate; the short urban zones only trigger when you drive along them, not across them.
- Mobile sites are places vans use, not live van positions. Temporary roadworks cameras aren't included. Always follow the road signs.

## Rest of the UK

England, Wales and Northern Ireland have no single official camera list, so `scripts/refresh_osm.py` combines every source with coordinates that we can reach:

- **OpenStreetMap**: fixed speed, red light and average speed cameras (volunteer-mapped; good on fixed cameras, weak on mobile vans).
- **Surrey County Council** and **Leeds City Council**: their live camera map services (official positions; Surrey also gives limits).
- **Transport for London**: the camera list TfL released under FOI in December 2019 (official, but dated).

Official points within 40 m of an OpenStreetMap camera confirm it (and their limit wins); others are added. Cameras with no limit get the limit of the road they sit on, when that's unambiguous. Turn the whole set off with the "Rest of UK" switch. Data © OpenStreetMap contributors (ODbL): https://www.openstreetmap.org/copyright

## Italy

Italian cameras come from OpenStreetMap (`data/cameras-it.json`): autovelox, Tutor / average speed start points and red light cameras, with limits in km/h (implicit limits such as `IT:urban` = 50 are converted, and missing limits are taken from the road). Turn them off with the "Italia" switch. Not included: the ministry's register of authorised devices (velox.mit.gov.it) lists who owns which device but not where it is, and Polizia Stradale's weekly mobile checks are published by road, not by location.

## Language

The English / Italiano switch changes the interface and the spoken warnings. Alerts work for the UK and Italy whichever language you pick, and units stay as you set them in Settings (the first visit in Italian starts in km/h).

## Install on a phone

The site is an installable web app (`manifest.webmanifest`, icons in `icons/`). On Android, open it in Chrome and choose "Install app" (or "Add to home screen") from the ⋮ menu; on iPhone, Safari → Share → "Add to Home Screen". It then opens full-screen from its own icon and updates itself whenever the site changes.

## Road shapes for alerts

`scripts/build_paths.py` (workflow "Build road shapes for camera alerts", four times a day at 02:41, 08:41, 14:41 and 20:41 UTC, and after each camera refresh) fetches, from OpenStreetMap, the road leading up to each camera and follows it back against the traffic: 650 m where the limit is under 60 km/h, 900 m up to 99 km/h, 1,700 m above (750 m if unknown), in each direction traffic can come from. At junctions it keeps to the same road (same way, ref or name) or the straightest way on, and within 250 m of the camera it also follows side roads joining at any angle (up to 4 ways in per direction). Where OpenStreetMap clearly says which traffic a camera checks (`direction=forward/backward` on a camera node in the road, or an enforcement relation's `from` point), only that way in is kept; otherwise all are kept, so no warning is lost.

Output: `data/paths-sc.json`, `data/paths-uk.json`, `data/paths-it.json`, keyed by the camera's coordinates to 5 decimals, polylines in Google's encoding. Each run works for up to 100 minutes and carries on next time; after the first full pass only new cameras are fetched, and shapes older than 180 days (or built with older rules) are rebuilt a few at a time.

## Screen layout

- **Top**: the speed-limit sign on the left (see below) and the current time on the right (24-hour, in the language's own format). The row is a fixed-height slot (84 px): while a camera alert is up, the sign and clock are hidden (`body.alerting`) and the alert card fills exactly the same slot, so the dial never moves. Alert titles are kept to two lines and the camera name to one, so every alert fits.
- **Middle**: the speed dial with GPS status.
- **Trip details** and **Settings**: two buttons side by side on one row (no summaries); each opens its panel full width below, and both can be open. Trip details is open at first, Settings closed; open or closed is remembered (`spd-trip`, `spd-sets`). A small red dot on Trip details shows a trip is recording.
  - Trip details: top speed, average, distance, trip time, with Start/Stop and Reset for the trip.
  - Settings: Units (mph / km/h), Night mode (Auto / On / Off), Language (English / Italiano), and the speed camera alert switches (Alerts, Beep, Voice, Mobile van sites, Dormant sites).
- Below: "Try a simulated drive", the link to the information page and a short note.

## Speed-limit sign

The top of the screen shows a road sign with the limit of the road you're on, in the UK and Italy, in place of a title (the name "Speedometer" / "Tachimetro" is kept for screen readers only). Where the limit isn't known (before the first GPS fix, roads without a limit in the map, other countries) the sign shows dashes.

- **Map**: `scripts/build_limits.py` (workflow "Build speed-limit map", Mondays 03:17 UTC) downloads the Geofabrik OpenStreetMap extracts for Wales, Scotland, England, the whole UK (read last, so only Northern Ireland's roads are new) and Italy with 4-connection resumable downloads (aria2c, openstreetmap.fr as a second source), keeps the roads (`osmium tags-filter`), and writes every road with its limit into squares of 0.05° × 0.08° (about 5.5 × 5 km in the UK, 5.5 × 6.5 km in Italy). They're published as one commit on the `limits` branch (replaced each week, so its history doesn't grow; main is untouched), served by the Render static site `gps-speedometer-limits` (https://gps-speedometer-limits.onrender.com). Render static sites don't send CORS headers, so each square is a small script (`c/<la>/<lo>.js` calling `LIMSQ(...)`, and `meta.js` calling `LIMMETA(...)` with the build id and the list of squares that exist), which the app loads with a script tag. If any region fails to download or comes out with too few roads, the run stops and last week's map stays live.
- **Limits**, best first: `maxspeed` (and `maxspeed:forward` / `:backward`) as posted; legal limits named by `maxspeed:type`, `source:maxspeed`, `zone:maxspeed` (GB:nsl_single 60, GB:nsl_dual 70, GB:motorway 70, IT:urban 50, IT:rural 90, IT:trunk 110, IT:motorway 130...); then estimated, only where the law leaves little doubt: UK motorways 70, lit roads 30 (20 in Wales), unlit A/B/minor roads 60 or 70 on dual carriageways; Italian motorways 130 and `motorroad=yes` 110. Everything else is left unknown rather than guessed.
- **Matching**: the app downloads the square it's in (and the next one within 700 m of an edge), and picks the road within 16-40 m (by GPS accuracy) that runs the way you're heading (within 45°), using the right limit for your direction on roads with a different limit each way. A new limit has to show on two fixes in a row before the sign changes, and the sign stays for up to 8 seconds if the road is lost for a moment. Stopped, it keeps the last limit. Squares are cached on the phone (Cache Storage) and cleared when a new weekly map comes out.
- **Display**: the limit in the road's own units (mph in the UK, km/h in Italy), with the unit written next to it if the speedometer uses the other one. Estimated limits get a dashed grey ring. Over the limit, the sign and the speed turn red (posted limits only).

## Android app

`download/gps-speedometer.apk` (linked from the information page). A native app, package `com.gutidea.gpsspeedometer`, Android 8.0+, about 115 KB, no libraries:

- **MainActivity** shows the live site in a WebView (so data updates need no new APK), keeps the screen on, keeps the page's renderer at important priority so it runs in the background, opens other sites in the browser, and Back moves the app to the background.
- **LocationService** is a foreground service (type location) with GPS fixes every second and an ongoing notification with Stop (closes the app). Only "while using the app" location is needed: the service is started from the foreground.
- **Sounds**: beeps (AudioTrack) and speech (TextToSpeech) on the navigation-guidance audio channel, ducking music.
- **index.html** detects the app (`window.AndroidApp`): `navigator.geolocation` is replaced by one fed by the service, and `beep()` / `say()` use the phone. Browsers are unchanged.

Build and release:

1. Push to `android/**` (or run "Build Android app"): GitHub Actions builds the release APK unsigned plus a debug APK, and runs `android/test/emulator_test.py` on an API 34 emulator: GPS along three Great Western Road cameras with the app on screen, after Home, and during an answered call, checking the alert, speech and beep each time. The aligned unsigned APK, screenshots and results go to the `android-build` branch.
2. Sign it outside GitHub (the key must never be in this public repo): `APK_KEY_PASSWORD=… python3 scripts/sign_apk.py sign app-release-unsigned.apk download/gps-speedometer.apk gps-speedometer-release.p12`. The script implements APK Signature Scheme v2 in Python because Android's build tools aren't always available where the key is.
3. Commit `download/gps-speedometer.apk`: "Check Android app signature" runs Android's `apksigner verify`.

Android only installs an update signed with the same key (certificate SHA-256 `8C:F8:B5:04:77:28:DD:9C:AD:1D:3B:FA:CC:DC:D2:E6:93:39:27:73:B4:74:A2:10:5E:3C:6B:7C:39:F1:AC:F2`). Keep the keystore and its password safe.

## Night mode

Night mode (Auto / On / Off, in Settings) turns the background black and dims the text to a warm tone, so the screen doesn't dazzle at night. Big bright fills go: the Start button and the pop-up button become outlined, and the speed limit sign is dimmed. The speeding alert becomes a deep red pulse with a bright red border instead of a full red flash.

Auto works out the sun's height on the phone from the last GPS position and the time, and switches at sunset and sunrise. Before the first GPS fix it uses a rough position from the phone's time zone. It's decided before the page draws, so there's no bright flash on opening. The info page follows the app's setting. A web page can't change the phone's screen brightness, so the phone's own auto-brightness still matters.

## Disclaimer and information page

Every time the app opens it shows a pop-up saying it's a free app and that we accept no liability for the accuracy of the information. "Accept and start" closes it and starts the GPS.

`info.html` holds everything else, in English and Italian: how the alerts work, camera counts and dates for each country (read live from the data files), what isn't covered, the terms and conditions (`info.html#terms`), privacy, and credits and licences. It shares the language choice with the app.

## Data files

- `data/police-scotland-sites.json` and `data/police-scotland-average.json`: the raw files from safetycameras.gov.scot.
- `data/cameras-uk.json` and `data/cameras-it.json`: rest-of-UK (limits in mph) and Italian (limits in km/h) cameras built by `scripts/refresh_osm.py`: `[name, region, "", lat, lon, type F/A/R/D/M (D = red light and speed, e.g. Surrey "combined" sites), limit, 0, sources (O=OpenStreetMap, S=Surrey, L=Leeds, T=TfL), limit origin (r = from the road)]`, plus per-source stats.
- `data/cameras.json`: the Scottish list the app uses, `[name, unit, local authority, lat, lon, type F/M/R/D, limit, dormant]`. The same data is embedded in `index.html`.

## Weekly refresh

A GitHub Action (`.github/workflows/refresh-cameras.yml`) runs every Monday at 05:17 UTC. It runs `scripts/refresh.py`, which downloads the latest files from safetycameras.gov.scot, checks they look right, rebuilds `data/cameras.json` and the list inside `index.html`, and commits. Render redeploys on each commit.

- If the camera list changed, the commit says so and the run log lists the cameras added or removed.
- If nothing changed, it still makes a small "checked" commit, which also stops GitHub pausing the schedule after 60 quiet days.
- If the download fails or looks wrong (fewer than 200 cameras, unknown camera types, coordinates outside Scotland), the Scottish list is left unchanged and the run shows a warning; the rest of the UK and Italy are still refreshed. (The Police Scotland site was offline on 11 December 2026, with both files returning 404.)
- If the average speed routes change, it opens an issue, because those zones are drawn by hand in `index.html`.

- It then runs `scripts/refresh_osm.py` for the rest of the UK and Italy. If the OpenStreetMap servers are busy it keeps last week's list for that region; if a council or TfL source fails, that source is skipped.

To run it straight away: Actions tab → "Refresh camera data" → "Run workflow".
