# JBL Tune 770NC — Linux Control Center & CLI

An open-source, zero-dependency **Arch Linux** companion app and Python CLI for the **JBL Tune 770NC** over-ear wireless headphones, reverse-engineered from the Airoha RACE RFCOMM protocol used by JBL Headphones v5.38.2.

## Features & Hardware Verification Status

| Feature | Read | Write | Verified on JBL Tune 770NC |
| :--- | :---: | :---: | :--- |
| **Ambient Sound Control** (`on`, `ambient`, `talkthru`, `off`) | Yes | Yes | Verified (`0x0901` / `0x0E06`) |
| **VoiceAware / Sidetone** (`on`/`off`, `low`, `mid`, `high`) | Yes | Yes | Verified (`0x2C83` / `0x2C82` cfg `0x06`/`0x07`) |
| **Smart Audio & Video** (`audio`, `video`) | Yes | Yes | Verified (`0x1101` `0x00A9` / `0x00A8`) |
| **Left / Right Sound Balance** (`on`/`off`, `-10` to `+10`) | Yes | Yes | Verified (`0x0037` / `0x0036`, raw `90..110`) |
| **Voice Assistant** (`native`, `google`, `alexa`) | Yes | Yes | Verified (NVKey `0xF2EA` via `0x0A00`/`0x0A01`) |
| **Voice Prompts** (`voice`, `tone`, `off`) | Yes | Yes | Verified (`0x2C83` / `0x2C82` cfg `0x09`) |
| **LE Audio** (`on`/`off`) | Yes | Yes | Verified (`0x0093` Harman TLV `AA B1`; **reboots headset**) |
| **Max Volume Limiter** (`on`/`off`) | Yes | Yes | Verified (`0x0014` / `0x0015`) |
| **Auto Power Off** (`on`/`off`, `1`–`1080` min) | Yes | Yes | Verified (`0x2C83` / `0x2C82` cfg `0x01`) |
| **Battery, Device Color, Serial Number** | Yes | — | Verified (`0x0CD6`, `0x000E`, `0x0A0C` NVKey `0xF303`) |
| **Equalizer** (10-band PEQ: `off`, `studio`, `bass`, `club`, `extreme_bass`, `vocal`, `jazz`, custom) | Yes | Yes | Verified: Pure-Python biquad coefficients → `0x0E03` realtime DSP + `0x0A01` NVKey persistence + `0x0900` slot activation. All 6 presets + custom gains audibly change DSP output on hardware. |
| **Live Push Notifications** (physical button sync via SSE) | Yes | — | Verified: Persistent RFCOMM listener receives unsolicited `0x5C`/`0x5D` frames (ANC button, battery, EQ changes). Streamed to UI via `/api/events` SSE. |
| **Remote Shutdown** (`POST /api/shutdown`) | — | Yes | Verified: `0x1101` payload `18 00` powers off headset (status `00`). |
| **Host-Side Sleep Timer** (`POST /api/sleep-timer`) | Yes | Yes | Verified: Countdown timer with media pause (`playerctl` / MPRIS `gdbus`) + remote shutdown. |
| **Find My Headphones Ping** (`POST /api/find-ping`) | Yes | Yes | Plays ramping 48 kHz stereo A2DP chime over Bluetooth sink + optional `0x2C01`; restores sink volume on stop. |
| **Listening-Time Volume Guard** (`GET /api/volume-guard`) | Yes | Yes | Tracks continuous active PipeWire playback above threshold (`>75%` / `60 min` default) + desktop `notify-send`. |
| **BlueZ D-Bus Auto-Connect Watchdog** | Yes | — | Watches `org.bluez` `PropertiesChanged` via `gdbus monitor`, wakes RFCOMM immediately, and applies startup/reconnect scenes. |
| **Auto-Pause on TalkThru** | Yes | Yes | Automatically pauses active MPRIS players when TalkThru engages (UI or earcup button) and resumes on exit. |
| **Multipoint Audio Switcher** | Yes | Yes | Switches active audio host between PC and paired devices (BlueZ handoff, PipeWire sink switching, and optional ADB phone pause). |
| **Scenes & Startup Automation** | Yes | Yes | Save and apply combined ANC, EQ, VoiceAware, Smart A/V, Balance, Max Volume, and Auto Off profiles on startup or reconnect. |
| **Desktop AppImage & Auto-Update** (`electron/`) | — | Yes | Frameless Linux desktop app (`F11` fullscreen, `--demo`, `--devtools`) with background SHA-256 GitHub Release updates. |

## Requirements

- **Arch Linux** (or any Linux distro with BlueZ and `bluetoothctl`)
- **Python 3.10+** — zero third-party `pip` packages required (pure standard library: `socket.AF_BLUETOOTH`, `http.server`, `struct`, `json`)
- JBL Tune 770NC paired and connected via Bluetooth Classic (BR/EDR)

## Quick Start

### 1. Install Desktop AppImage (Auto-Updating)
```bash
curl -fsSL https://raw.githubusercontent.com/Wayn-Git/JBL-Phone-App-REA/main/install.sh | bash
```
Installs `JBL-Tune-770NC-Control-Center-x86_64.AppImage` to `~/.local/bin/`, creates a desktop launcher (`jbl-tune-770nc`), and verifies SHA-256 checksums. Every push to `main` touching app code triggers GitHub Actions to build and publish a new release (`latest.json` + AppImage), and the desktop app automatically downloads, verifies, and stages updates in the background.

Supported desktop launch flags:
- `--demo` — Preview the full UI offline with simulated headset state
- `--address <MAC>` — Target a specific Bluetooth MAC address
- `--raw` — Log raw RACE TX/RX hex frames in backend output
- `--devtools` — Open Chrome DevTools on launch (`F11` toggles fullscreen)
- `JBL_DISABLE_AUTO_UPDATE=1` — Disable background update polling for the session

### 2. Run the Web Control Center from Source
```bash
python server.py
```
This starts the local bridge at `http://127.0.0.1:8770`, auto-detects your JBL Tune 770NC via `bluetoothctl`, and opens the UI in your browser. Pass `--reclaim-bridge` to stop stale local `server.py` processes still holding RFCOMM channel 21.

To preview the UI without headphones connected:
```bash
python server.py --demo
```

### 3. Use the CLI Directly
```bash
# Read all headset states
python jbl.py status

# Ambient Sound Control
python jbl.py anc on          # Active Noise Cancelling
python jbl.py anc ambient     # Ambient Aware
python jbl.py anc talkthru    # TalkThru
python jbl.py anc off         # Off

# Equalizer
python jbl.py eq studio       # Official presets: studio, bass, club, extreme_bass, vocal, jazz
python jbl.py eq off           # Bypass EQ (slot 0)
python jbl.py eq-custom --gains 6,4,2,0,-2,-4,0,3,5,6  # Custom 10-band (-6..+6 dB)
python jbl.py eq-dump          # Read active EQ state + NVKey data

# VoiceAware (Call Sidetone)
python jbl.py voiceaware on --level low|mid|high
python jbl.py voiceaware off

# Smart Audio & Video
python jbl.py smart-av audio  # AAC 256 kbps, SBC 53, 150ms
python jbl.py smart-av video  # AAC 197 kbps, SBC 46, 100ms

# Left / Right Balance (-10..+10)
python jbl.py balance on --offset 5
python jbl.py balance off

# Remote Shutdown & Find My Headphones
python jbl.py find-me on       # Attempt Airoha 0x2C01 FindMe command
python jbl.py find-me off
python jbl.py shutdown         # Power off headset remotely

# System & Audio
python jbl.py assistant native|google|alexa
python jbl.py voice-prompts voice|tone|off
python jbl.py max-volume on|off
python jbl.py auto-off on --minutes 30   # Custom timeout: 1..1080 minutes
python jbl.py le-audio on|off   # Note: headset reboots Bluetooth stack
```

### 4. Import as a Python Module
```python
import socket
import jbl

addr = jbl.find_address()
with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM) as sock:
    sock.connect((addr, jbl.CHANNEL))
    sock.settimeout(0.25)
    headset = jbl.JBL770NC(jbl.RaceTransport(sock))
    print(headset.get_battery())
    headset.set_anc_mode("ambient")
```

## Troubleshooting

### `[Errno 16] Device or resource busy`
Another local bridge process on this PC (such as an older `server.py` instance or crashed wrapper) is already holding RFCOMM channel 21. Click **Reclaim Bridge** in the UI (calls `POST /api/bridge/reclaim`) or launch from CLI with:
```bash
python server.py --reclaim-bridge
```
The Electron desktop wrapper passes `--reclaim-bridge` automatically at startup.

### `[Errno 111] Connection refused` while headphones are connected
Airoha headsets only allow **one active RFCOMM/SPP control connection** at a time. If your phone is also connected via multipoint and the official JBL Headphones app is running in the background, it holds RFCOMM channel 21.

Fix it by force-stopping the JBL app on your phone (if connected via USB debugging):
```bash
adb shell am force-stop jbl.stc.com
sleep 2
python jbl.py status
```
Or briefly disconnect the headphones from your phone's Bluetooth settings.

### Headset reboots after toggling LE Audio
This is expected firmware behavior—toggling the LE Audio flag (`0x0093` `AA B1`) restarts the headset's Bluetooth stack. Wait a few seconds for it to reconnect before sending further commands.

## Documentation

- [`docs/PROTOCOL.md`](docs/PROTOCOL.md) — Complete reverse-engineered Airoha RACE protocol specification, opcodes, NVKeys, and PEQ findings.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — Codebase layout, HTTP bridge REST API, and frontend/backend integration guide.
- [`docs/DESIGN.md`](docs/DESIGN.md) — JBL design language and visual identity reference used for the UI.

## License

MIT — see [`LICENSE`](LICENSE). Not affiliated with or endorsed by HARMAN International or JBL.
