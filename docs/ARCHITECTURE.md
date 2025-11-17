# Architecture & Integration Guide

## Repository Layout

```text
jbl-tune-770nc-linux/
├── jbl.py                 # Standalone RFCOMM/RACE protocol library + CLI
├── server.py              # Zero-dependency stdlib HTTP bridge, SSE hub + static server
├── electron/
│   ├── main.js            # Electron window wrapper + backend lifecycle manager
│   ├── preload.js         # Sandboxed contextBridge IPC exposing desktop updater
│   ├── updater.js         # Background AppImage SHA-256 updater via GitHub Releases
│   └── package.json       # Desktop app version & metadata
├── build_appimage.sh      # Packages Electron + Python backend + build-info.json into AppImage
├── install.sh             # One-command Linux x86_64 AppImage + desktop installer
├── .github/workflows/
│   └── release.yml        # Automated test, AppImage build, and GitHub Release publishing
├── web/
│   ├── index.html         # Single-page JBL Control Center frontend
│   └── assets/            # Self-hosted fonts, icons, and studio renders
└── docs/
    ├── PROTOCOL.md        # Reverse-engineered Airoha RACE protocol specification
    ├── ARCHITECTURE.md    # This document
    └── DESIGN.md          # JBL visual identity & design token reference
```

## Layer Breakdown

### 1. Protocol & CLI Layer (`jbl.py`)
- `RaceTransport`: Handles RFCOMM framing (`0x05 <kind> <len:u16> <opcode:u16> <payload>`), stream reassembly, and response matching.
- `JBL770NC`: High-level controller exposing clean Python methods (`get_anc_mode`, `set_anc_mode`, `get_voiceaware`, `set_voiceaware`, `get_smart_av`, `set_smart_av_mode`, `get_lr_balance`, `set_lr_balance`, `get_voice_assistant`, `set_voice_assistant`, `get_voice_prompts`, `set_voice_prompts`, `get_le_audio`, `set_le_audio`, `get_max_volume`, `set_max_volume`, `get_auto_off`, `set_auto_off`, `get_battery`, `get_serial_number`, `dump_peq_state`).
- `find_address()`: Auto-discovers the paired `JBL Tune 770NC` MAC address via `bluetoothctl devices`.

### 2. Local HTTP Bridge (`server.py`)
- Uses `http.server.ThreadingHTTPServer` on `127.0.0.1:8770` with **zero third-party dependencies**.
- Serializes all RFCOMM Bluetooth calls through a `threading.Lock()` so rapid UI interactions (such as balance slider drags) never collide on channel 21.
- Supports `--demo` mode so the full frontend and REST API can be developed or tested without physical headphones connected.

#### REST API Endpoints

| Method | Endpoint | JSON Request Body | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/status` | — | Reads all headset states in one RFCOMM session |
| `POST` | `/api/anc` | `{"mode": "on\|off\|ambient\|talkthru"}` | Switches noise control mode |
| `POST` | `/api/voiceaware` | `{"enabled": bool, "level": "low\|mid\|high"}` | Sets VoiceAware sidetone |
| `POST` | `/api/smart-av` | `{"mode": "audio\|video"}` | Switches Smart Audio & Video profile |
| `POST` | `/api/balance` | `{"enabled": bool, "offset": -10..10}` | Sets L/R balance (mapped to `90..110`) |
| `POST` | `/api/eq` | `{"enabled": bool, "preset": "..."}` | Switches active EQ slot (`3` or `0`) |
| `POST` | `/api/assistant` | `{"mode": "native\|google\|alexa"}` | Sets Voice Assistant NVKey |
| `POST` | `/api/voice-prompts` | `{"mode": "voice\|tone\|off"}` | Sets Voice Prompts mode |
| `POST` | `/api/le-audio` | `{"enabled": bool}` | Toggles LE Audio (headset reboots) |
| `POST` | `/api/max-volume` | `{"enabled": bool}` | Toggles Max Volume Limiter |
| `POST` | `/api/auto-off` | `{"enabled": bool, "minutes": 30\|60\|120}` | Sets Auto Power Off timer |

### 3. Frontend (`web/index.html`)
- Single-page warm bento UI using self-hosted `Figtree` + `JetBrains Mono` fonts across 4 views (`Controls`, `Equalizer`, `Scenes`, `Device`).
- Hydrates via `GET /api/status` and stays synchronized with physical headset events, sleep timer ticks, volume guard alerts, and multipoint audio handoffs over `/api/events` SSE.
- Includes live PipeWire audio visualizer (`/api/audio-stream`), 10-band interactive PEQ editor, and desktop auto-update status integration via `window.jblDesktop.updater`.

### 4. Desktop AppImage & Auto-Update (`electron/`, `build_appimage.sh`, `.github/workflows/release.yml`)
- `build_appimage.sh` bundles Electron v35.7.5, `electron/{main.js,preload.js,updater.js}`, `jbl.py`, `server.py`, `web/`, and a generated `build-info.json` (`version`, `commit`, `built_at`) into `JBL-Tune-770NC-Control-Center-x86_64.AppImage` plus `.sha256`.
- On launch (and every 4 hours while open), `electron/updater.js` checks `releases/latest/download/latest.json` (with GitHub Releases API fallback). When a newer version is published, it downloads the AppImage in the background, verifies ELF magic + SHA-256, atomically replaces `$APPIMAGE` on disk, and notifies the UI via `preload.js` so users can restart immediately or get the new version automatically on next launch.
- `.github/workflows/release.yml` runs verification checks on every push to `main` (or `v*` tag), builds the AppImage, and publishes a GitHub Release with `latest.json` and `.sha256`.
