# GPS Speedometer

A single-page speedometer that reads your phone's GPS, with mph / km/h, trip stats, a HUD (mirror) mode and Scottish speed camera alerts.

Open it from an https:// address in Safari or Chrome, allow location access, and press Start. Add it to your home screen to use it like an app.

## Camera alerts

- 208 camera locations from Police Scotland Safety Cameras (https://www.safetycameras.gov.scot/cameras/safety-camera-locations/): fixed, mobile van sites, red light and red light + speed. North, East and West units.
- Sites put into dormancy by Police Scotland are marked and stay silent unless "Dormant sites" is switched on.
- Alerts fire for cameras ahead of you (by direction of travel), 350 m to 1 km out depending on speed, with a beep and an optional spoken warning. The banner turns red if you are over the limit.
- Average speed zones (A9, A77, A90, A82/A85, Old Dalkeith Road, Mill Street) are drawn approximately from the towns they run between, not from police coordinates.
- The list is not complete. Always follow the road signs.

`data/cameras.json` holds the camera list: `[name, unit, local authority, lat, lon, type F/M/R/D, limit, dormant]`. The same data is embedded in `index.html`.
