# Grid Desk portal reader (Chrome extension)

The portal sits behind Google sign-in. A Playwright-launched Chromium is treated as an untrusted browser, so this extension runs inside the normal Chrome window where you are already signed in. It only sends GET requests to the dashboards. The only POST is the snapshot it sends to Grid Desk.

The Playwright script in `portal-reader/` is still there if you want it. This extension is the path that works with Google.

## Install

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Click **Load unpacked** and choose this `portal-reader-extension` folder.
4. Open the extension’s options (Details → Extension options).
5. Set **Grid Desk URL** to `https://grid-desk.onrender.com` and paste the same `PORTAL_INGEST_SECRET` that is set on the Render service. Save.
6. If the popup says **Open portal to sign in**, click it and sign in with Google in that normal tab. Come back and click **Poll now**.

The extension is allowed to read `https://*.dashboards.pertsoft.xyz/*` and to call `https://grid-desk.onrender.com/*`. A different desk host has to be added to `host_permissions` in `manifest.json` before Chrome will let the extension reach it.

## What it polls

The list matches `portal-registry.js` (a test fails if the two copies drift).

- `chrome.alarms` polls each feed on its own cadence. Chrome will not fire an alarm faster than 30 seconds, so a 30 second feed stays at 30 seconds and slower feeds stay on their own interval.
- Wallflow is 15 seconds. An offscreen document ticks that one, because alarms cannot.

Each successful GET is posted to `/api/portal/snapshot` with the header `x-portal-secret`. Nothing on the portal is started, stopped, or rebalanced.
