# Architecture & Integration Guide

## Repository Layout

```text
jbl-tune-770nc-linux/
├── jbl.py                 # Standalone RFCOMM/RACE protocol library + CLI
├── server.py              # Zero-dependency stdlib HTTP bridge + static file server
├── web/
│   ├── index.html         # Single-page JBL Control Center frontend (Tailwind + Lucide)
│   └── assets/            # Transparent studio renders of the JBL Tune 770NC
│       ├── jbl_side.png   # Side profile view
│       ├── jbl_front.png  # Front silhouette view
│       └── jbl_angle.png  # Three-quarter view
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
- Built strictly on the design tokens in `docs/DESIGN.md` (`#FF3300` JBL orange-red with `#000000` labels for WCAG AA contrast, `#0A0A0A` dark lower studio deck, `#F3F3F1` light upper bento deck, `Archivo Black` + `Inter` tabular typography, Lucide icons).
- On load, calls `GET /api/status` to hydrate every control directly from the live headphones (with a manual **Sync** button and clear error banner if the phone app is holding channel 21).
- Includes a dedicated **Protocol CLI** tab that logs every action with its equivalent `python ~/jbl.py ...` command and raw RACE TX hex frame.
