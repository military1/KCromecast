# Changelog

## 1.2.0 — 2026-12-01

- Add Like and Dislike controls: 1-click YouTube Music sign-in from your default browser (Firefox, Chrome, Chromium, Brave, Vivaldi, Edge, Opera, LibreWolf, Zen) with zero API key setup, optional advanced Google Cloud OAuth 2.0 PKCE, Spotify Connect library save/remove (`/v1/me/library`), and native Cast `USER_ACTION` where supported by the receiver.
- Add direct "Open in YouTube Music / YouTube / Spotify" track links alongside existing text copy and browser search actions.
- Add an "End of current track" sleep timer mode with optional fade-out and restart persistence.
- Add quick seek (±10s) and conditional playback speed, repeat, and shuffle controls for supported Cast receivers and Spotify Connect.
- Add speaker pinning, hiding offline/unused devices, and a "Follow active speaker" auto-switch toggle.
- Add panel right-click quick actions, optional compact now-playing track/volume label on horizontal panels, expanded popup keyboard shortcuts, and a dedicated `org.kcromecast.Service` / `org.kcromecast.Control` session D-Bus interface for KDE Custom Shortcuts.
- Add subtitle and audio track switching for video Cast receivers (`EDIT_TRACKS_INFO`).
- Add an up-next Queue viewer for Spotify Connect, Cast receivers exposing queue items, and YouTube Music (including radio mixes via browser session and regular playlists via OAuth), with jump-to-item on Cast queues.
- Add a Device Info diagnostics sheet and a manual "Recover playback" action.
- Refresh the KCromecast application and panel icon.

## 1.1.1 — 2026-10-23

- Add a one-command installer with dependency checks, panel setup, updates and uninstallation.
- Install the companion service independently of the download directory.
- Fix late snapshots and receiver callbacks after a service or network restart.
- Avoid blocking receiver callbacks while a sleep action waits for a response.
- Validate saved timers and discard deadlines older than two minutes.
- Handle revoked Spotify credentials and malformed API responses; reuse cached Spotify artwork.
- Add English and Russian documentation, screenshots, CI and release builds.

## 1.1.0 — 2026-10-23

- Add KDE media controls through MPRIS and event-driven widget updates.
- Add a persistent sleep timer with optional fade-out, track search and Spotify Connect setup.
- Improve reconnection, request timeouts and artwork caching.

## 1.0.1 — 2026-10-23

- Restore the mouse-control hint and add selectable track metadata.
- Select Russian for a Russian system language and English otherwise.

## 1.0.0 — 2026-10-23

- Initial KCromecast release: a compact Plasma 6 remote with artwork and a PyChromecast companion service.
