# Architecture & Integration Guide

## Repository Layout

```text
jbl-tune-770nc-linux/
├── jbl.py                 # Standalone RFCOMM/RACE protocol library + CLI
├── server.py              # Zero-dependency stdlib HTTP bridge, SSE hub + static server
├── electron/
│   ├── main.js            # Frameless Electron window wrapper + backend lifecycle manager
│   ├── preload.js         # Sandboxed contextBridge IPC exposing window controls & updater
│   ├── updater.js         # Background AppImage SHA-256 updater via GitHub Releases
│   └── package.json       # Desktop app version & metadata
├── build_appimage.sh      # Packages Electron + Python backend + build-info.json into AppImage
├── install.sh             # One-command Linux x86_64 AppImage + desktop installer
├── .github/workflows/
│   └── release.yml        # Automated test, AppImage build, and GitHub Release publishing
├── web/
│   ├── index.html         # Single-page JBL Control Center frontend
│   └── assets/            # Self-hosted webfonts (fonts/), icons, and studio renders
└── docs/
    ├── PROTOCOL.md        # Reverse-engineered Airoha RACE protocol specification
    ├── ARCHITECTURE.md    # This document
    └── DESIGN.md          # JBL visual identity & design token reference
```

## Layer Breakdown

### 1. Protocol & CLI Layer (`jbl.py`)
- `RaceTransport`: Handles RFCOMM framing (`0x05 <kind> <len:u16> <opcode:u16> <payload>`), stream reassembly, and response matching.
- `JBL770NC`: High-level controller exposing Python methods for ANC/Ambient/TalkThru (`get_anc_mode`, `set_anc_mode`, `get_ambient_level`, `set_ambient_level`), VoiceAware, Smart Audio/Video, L/R balance, Voice Assistant, Voice Prompts, LE Audio, Max Volume, Auto Power Off, Battery/Color/Serial, 10-band biquad PEQ (`set_eq_preset_profile`, `set_eq_custom`, `dump_peq_state`), FindMe (`find_me`), and remote shutdown (`shut_down`).
- `find_address()`: Auto-discovers the paired `JBL Tune 770NC` MAC address via `bluetoothctl devices`.

### 2. Local HTTP Bridge (`server.py`)
- Uses `http.server.ThreadingHTTPServer` on `127.0.0.1:8770` with **zero third-party dependencies**.
- Serializes all RFCOMM Bluetooth calls through a `threading.Lock()` so rapid UI interactions never collide on channel 21, and surfaces `EBUSY` (`errno 16`) distinctly so stale local bridges can be reclaimed (`--reclaim-bridge` or `POST /api/bridge/reclaim`).
- Supports `--demo`, `--raw`, `--address`, `--no-open`, `--watch-stdin`, and `--reclaim-bridge`.

#### REST & SSE API Endpoints

| Method | Endpoint | Request / Query Parameters | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/status` | — | Reads all headset states in one RFCOMM session |
| `GET` | `/api/eq` | `?slot=<int>` (optional) | Reads active 10-band PEQ curve and preset slot |
| `GET` | `/api/config` | — | Returns bridge config, effective MAC, and host tool capabilities |
| `GET` | `/api/bluetooth/devices` | — | Lists paired Bluetooth devices and connection states |
| `GET` | `/api/audio-status` | — | Returns current PipeWire sink & active audio telemetry |
| `GET` | `/api/find-ping` | — | Returns current Find My Headphones ping state |
| `GET` | `/api/volume-guard` | — | Returns listening-time Volume Guard state |
| `GET` | `/api/app-update` | — | Returns current desktop app update check status |
| `GET` | `/api/events` | — | SSE stream (`snapshot`, headset `0x5C`/`0x5D` pushes, timers, alerts) |
| `GET` | `/api/audio-stream` | — | SSE stream of live PipeWire audio frames for the visualizer |
| `POST` | `/api/anc` | `{"mode": "on\|off\|ambient\|talkthru"}` | Switches noise control mode |
| `POST` | `/api/ambient-level` | `{"level": int}` | Sets signed ANC/Ambient level |
| `POST` | `/api/voiceaware` | `{"enabled": bool, "level": "low\|mid\|high"\|int}` | Sets VoiceAware sidetone |
| `POST` | `/api/smart-av` | `{"mode": "audio\|video"}` | Switches Smart Audio & Video profile |
| `POST` | `/api/balance` | `{"enabled": bool, "offset": -10..10}` | Sets L/R balance (mapped to `90..110`) |
| `POST` | `/api/eq` | `{"enabled": bool, "preset": str, "index": int?, "bands"\|"gains"\|"freqs"\|"q": list?, "save": bool?}` | Applies preset or synthesizes/saves custom 10-band PEQ |
| `POST` | `/api/assistant` | `{"mode": "native\|google\|alexa"}` | Sets Voice Assistant NVKey |
| `POST` | `/api/voice-prompts` | `{"mode": "voice\|tone\|off"}` | Sets Voice Prompts mode |
| `POST` | `/api/le-audio` | `{"enabled": bool}` | Toggles LE Audio (headset reboots) |
| `POST` | `/api/max-volume` | `{"enabled": bool}` | Toggles Max Volume Limiter |
| `POST` | `/api/auto-off` | `{"enabled": bool, "minutes": 1..1080}` | Sets Auto Power Off timer |
| `POST` | `/api/shutdown` | `{}` | Powers off headset remotely (`0x1101` `0x0018`) |
| `POST` | `/api/sleep-timer` | `{"minutes": float, "pause_media": bool?}` | Starts countdown sleep timer |
| `DELETE` | `/api/sleep-timer` | — | Cancels active sleep timer |
| `POST` | `/api/find-ping` | `{"duration_seconds": float?, "ramp": bool?}` | Starts ramping stereo A2DP Find My Headphones ping |
| `POST` / `DELETE` | `/api/find-ping/stop` / `/api/find-ping` | — | Stops active Find My Headphones ping |
| `POST` | `/api/volume-guard/reset` | `{"simulate_volume_pct": int?}` | Resets Volume Guard exposure counter |
| `POST` | `/api/volume-guard/test` | `{"volume_pct": int?}` | Triggers Volume Guard test alert |
| `POST` | `/api/scene` | Scene field patch | Applies multiple headset settings together |
| `POST` | `/api/config` | Config field patch | Updates persistent bridge settings |
| `POST` | `/api/app-update/check` | `{}` | Checks GitHub Releases `latest.json` for newer version |
| `POST` | `/api/bluetooth/scan` | `{}` | Runs Bluetooth device discovery refresh |
| `POST` | `/api/bluetooth/connect` | `{"address": str?, "persist": bool?}` | Connects headset over Bluetooth Classic |
| `POST` | `/api/bluetooth/disconnect` | `{"address": str?}` | Disconnects headset over Bluetooth Classic |
| `POST` | `/api/adb/force-stop` | `{}` | Stops `jbl.stc.com` on USB-connected Android via ADB |
| `POST` | `/api/bridge/reclaim` | `{}` | Terminates stale local `server.py` bridges holding RFCOMM |
| `POST` | `/api/handoff/to-phone` | `{"address": str?, "host_id": str?, "name": str?, "kind": str?, "disconnect": bool?}` | Hands audio routing over to paired phone/host |
| `POST` | `/api/handoff/to-pc` | `{"address": str?, "pause_phone": bool?, "claim_spp": bool?}` | Reclaims audio playback back to PC |
| `POST` | `/api/hosts/add` | `{"name": str, "kind": str?}` | Registers a multipoint host device |
| `POST` | `/api/hosts/remove` | `{"id" \| "host_id": str}` | Removes a saved multipoint host device |
| `POST` | `/api/audio/switch-sink` | `{"address": str?, "sink": str?, "connect": bool?}` | Switches PipeWire Bluetooth sink profile/device |

### 3. Frontend (`web/index.html`)
- Single-page warm bento UI using self-hosted `Figtree` + `JetBrains Mono` fonts across 4 views (`Controls`, `Equalizer`, `Scenes`, `Device`).
- Hydrates via `GET /api/status` and stays synchronized with physical headset events, sleep timer ticks, volume guard alerts, and multipoint audio handoffs over `/api/events` SSE.
- Includes a custom frameless Apple-style window bar in Electron desktop mode, live PipeWire audio visualizer (`/api/audio-stream`), 10-band interactive PEQ editor, and desktop auto-update status integration via `window.jblDesktop.updater`.

### 4. Desktop AppImage & Auto-Update (`electron/`, `build_appimage.sh`, `.github/workflows/release.yml`)
- `build_appimage.sh` bundles Electron v35.7.5, `electron/{main.js,preload.js,updater.js}`, `jbl.py`, `server.py`, `web/`, and a generated `build-info.json` (`version`, `commit`, `built_at`) into `JBL-Tune-770NC-Control-Center-x86_64.AppImage` plus `.sha256`.
- `electron/main.js` opens a frameless `BrowserWindow` with `F11` fullscreen support, passes `--reclaim-bridge` on startup, and exposes `minimize`/`maximize`/`close` controls + updater IPC via `electron/preload.js`.
- On launch (and every 4 hours while open), `electron/updater.js` checks `releases/latest/download/latest.json` (with GitHub Releases API fallback). When a newer version is published, it downloads the AppImage in the background, verifies ELF magic + SHA-256, atomically replaces `$APPIMAGE` on disk, and notifies the UI via `preload.js` so users can restart immediately or get the new version automatically on next launch.
- `.github/workflows/release.yml` runs verification checks on every push to `main` touching app code (or `v*` tag), builds the AppImage, and publishes a GitHub Release with `latest.json` and `.sha256`.
