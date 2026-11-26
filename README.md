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
| **Auto Power Off** (`on`/`off`, `30`/`60`/`120` min) | Yes | Yes | Verified (`0x2C83` / `0x2C82` cfg `0x01`) |
| **Battery, Device Color, Serial Number** | Yes | — | Verified (`0x0CD6`, `0x000E`, `0x0A0C` NVKey `0xF303`) |
| **Equalizer** (`off` / `studio` slot 3 + 10-band UI read) | Yes | Partial | Slot switching (`0`/`1`/`3`) + `0xEF03` read verified; custom biquad write (`0x0E03`) WIP |

## Requirements

- **Arch Linux** (or any Linux distro with BlueZ and `bluetoothctl`)
- **Python 3.10+** — zero third-party `pip` packages required (pure standard library: `socket.AF_BLUETOOTH`, `http.server`, `struct`, `json`)
- JBL Tune 770NC paired and connected via Bluetooth Classic (BR/EDR)

## Quick Start

### 1. Run the Web Control Center
```bash
python server.py
```
This starts the local bridge at `http://127.0.0.1:8770`, auto-detects your JBL Tune 770NC via `bluetoothctl`, and opens the UI in your browser.

To preview the UI without headphones connected:
```bash
python server.py --demo
```

### 2. Use the CLI Directly
```bash
# Read all headset states
python jbl.py status

# Ambient Sound Control
python jbl.py anc on          # Active Noise Cancelling
python jbl.py anc ambient     # Ambient Aware
python jbl.py anc talkthru    # TalkThru
python jbl.py anc off         # Off

# VoiceAware (Call Sidetone)
python jbl.py voiceaware on --level low|mid|high
python jbl.py voiceaware off

# Smart Audio & Video
python jbl.py smart-av audio  # AAC 256 kbps, SBC 53, 150ms
python jbl.py smart-av video  # AAC 197 kbps, SBC 46, 100ms

# Left / Right Balance (-10..+10)
python jbl.py balance on --offset 5
python jbl.py balance off

# System & Audio
python jbl.py assistant native|google|alexa
python jbl.py voice-prompts voice|tone|off
python jbl.py max-volume on|off
python jbl.py auto-off on --minutes 30|60|120
python jbl.py le-audio on|off   # Note: headset reboots Bluetooth stack
```

### 3. Import as a Python Module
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
