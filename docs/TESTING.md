# Testing

[English README](../README.md) · [Описание на русском](../README.ru.md)

## Run locally

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
python3 scripts/translations.py
.venv/bin/python -m unittest discover -s tests -v
bash -n install.sh uninstall.sh
./install.sh --check
python3 scripts/build.py
```

`msgfmt` is needed to compile the translations. `dbus-run-session` enables the isolated MPRIS, D-Bus control and event-stream integration tests. Qt tests are skipped when a Qt 6 QML runtime is not available.

In a Plasma development environment, also run:

```sh
qmllint -I /usr/lib/qt6/qml package/contents/ui/*.qml package/contents/config/config.qml
QT_QPA_PLATFORM=offscreen /usr/lib/qt6/bin/qmltestrunner -input tests/qml
```

Qt executable and import paths vary by distribution. Use the Qt 6 tools, not Qt 5 binaries with the same names.

## What is covered

- Cast transport commands, receiver capabilities, paused seeking, ±10s quick seek, playback rate, shuffle/repeat, audio/subtitle track switching, queue lookup/jump and manual playback recovery.
- Reconnection, stale callbacks, malformed metadata and secret/internal-field stripping (`content_id`, `session_id`).
- Device pinning, hiding and "Follow active speaker" persistence across restarts.
- Event authentication, browser-origin rejection and a real Qt WebSocket client.
- MPRIS metadata, commands, seek protection, `org.kcromecast.Control` session D-Bus methods and resume/network notifications in a private D-Bus session.
- Timer persistence (`timer` and `end_of_track` modes), fading, cancellation, manual volume changes and expired deadlines.
- YouTube Music browser session discovery (default browser preference, modern XDG/legacy/Snap/Flatpak Gecko profiles, Chromium `v10`/`v11` in-process AES-128-CBC decryption with Chrome v24 domain prefix stripping), `SAPISIDHASH` signing, InnerTube rating & radio queue parsing, automatic re-import on expiry, plus optional Google OAuth 2.0 PKCE.
- Spotify PKCE, callback state, token refresh, revoked access, `/v1/me/library` ratings, shuffle/repeat, queue lookup and API limits (mocked HTTP responses).
- Artwork resizing, cache limits and failed downloads.
- Russian/English selection, text copying, direct track URLs, search URLs, stale snapshots and QML dialogs (`YouTubeSetup`, `QueueView`, `DiagnosticsDialog`).
- Installer helpers and release archive contents.

GitHub Actions runs the Python test suite on Python 3.11, 3.13 and 3.14. QML rendering and hardware behavior are checked locally; passing Python CI alone does not certify a Plasma version or receiver.

## Hardware check

Verified on 1 December 2026 with KDE Plasma 6.8.3, Python 3.14 and Wayland. Two Technics SC-C30 speakers and their Google Cast group were discovered; live YouTube Music Cast playback, metadata, artwork, volume, pause/resume, direct track links, 1-click browser session detection/verification (Firefox default profile + Google Chrome fallback), live YouTube Music queue & rating reads, `GET /v1/state`, `GET /v1/queue`, and all 8 `org.kcromecast.Control` D-Bus methods were verified.

Live authenticated Spotify Connect writes, video subtitle switching on hardware, a physical router outage, suspend/resume and Plasma 6.0 have not been tested on hardware. Spotify Cast, Spotify Connect and YouTube Music sign-in should be reported separately when filing bugs.

## Release

`python3 scripts/build.py` creates a `.plasmoid`, a source ZIP and `SHA256SUMS` in `dist/`. The source archive uses an allowlist and contains no user settings or authentication files. Pushing a matching `vX.Y.Z` tag runs the release workflow after its tests pass.
