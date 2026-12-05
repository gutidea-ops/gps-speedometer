# GPS Speedometer

A single-page speedometer that reads your phone's GPS, with mph / km/h, trip stats, a HUD (mirror) mode and Scottish speed camera alerts.

Open it from an https:// address in Safari or Chrome, allow location access, and press Start. Add it to your home screen to use it like an app.

## Camera alerts

- All 338 active camera locations published by Police Scotland Safety Cameras (https://safetycameras.gov.scot/cameras/safety-camera-locations/), from the site's own map data: 66 fixed, 265 mobile van sites, 7 red light / red light + speed. North, East and West units. Downloaded 5 December 2026.
- 15 dormant sites (from the official dormant list) are included but stay silent unless "Dormant sites" is switched on.
- Alerts fire for cameras ahead of you (by direction of travel), 350 m to 1 km out depending on speed, with a beep and an optional spoken warning. The banner turns red if you are over the limit.
- Average speed zones use the official start and end points. On the A9, A77, A90 and A82/A85 the route between them is approximate; the short urban zones only trigger when you drive along them, not across them.
- Mobile sites are places vans use, not live van positions. Temporary roadworks cameras aren't included. Always follow the road signs.

## Data files

- `data/police-scotland-sites.json` and `data/police-scotland-average.json`: the raw files from safetycameras.gov.scot.
- `data/cameras.json`: the list the app uses, `[name, unit, local authority, lat, lon, type F/M/R/D, limit, dormant]`. The same data is embedded in `index.html`.
