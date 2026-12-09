<div align="center">

# JBL Tune 770NC Control Center

**The JBL Headphones app experience on Linux, in your terminal, and on your phone.**

Reverse-engineered from the Airoha RACE protocol. Zero pip dependencies.<br>
Every feature verified on real hardware.

<br>

[![Release](https://img.shields.io/github/v/release/Wayn-Git/JBL-Phone-App-REA?style=for-the-badge&color=FF5A00&labelColor=0B0B0B&label=release)](https://github.com/Wayn-Git/JBL-Phone-App-REA/releases/latest)
[![Python](https://img.shields.io/badge/python-3.10+-FF5A00?style=for-the-badge&logo=python&logoColor=white&labelColor=0B0B0B)](#requirements-section)
[![Arch Linux](https://img.shields.io/badge/arch_linux-ready-FF5A00?style=for-the-badge&logo=archlinux&logoColor=white&labelColor=0B0B0B)](#requirements-section)
[![Dependencies](https://img.shields.io/badge/pip_dependencies-0-FF5A00?style=for-the-badge&labelColor=0B0B0B)](#requirements-section)
[![License](https://img.shields.io/badge/license-MIT-FF5A00?style=for-the-badge&labelColor=0B0B0B)](LICENSE)

<br>

[**Install**](#install-section) &nbsp;·&nbsp;
[**Screenshots**](#screenshots-section) &nbsp;·&nbsp;
[**Features**](#features-section) &nbsp;·&nbsp;
[**CLI**](#cli-section) &nbsp;·&nbsp;
[**How it works**](#how-section) &nbsp;·&nbsp;
[**Troubleshooting**](#troubleshooting-section) &nbsp;·&nbsp;
[**Docs**](#docs-section)

</div>

<br>

<a name="install-section"></a>

## <img src="web/assets/readme/icons/install.svg" width="22" alt=""> &nbsp;Install

```bash
curl -fsSL https://raw.githubusercontent.com/Wayn-Git/JBL-Phone-App-REA/main/install.sh | bash
```

The installer places `JBL-Tune-770NC-Control-Center-x86_64.AppImage` in `~/.local/bin/`, creates a `jbl-tune-770nc` desktop launcher, and verifies SHA-256 checksums.

The app then **keeps itself up to date**. Every push to `main` builds a new release, which the desktop app downloads, verifies, and stages in the background.

<!-- Phone build install instructions go here (APK link / build steps). -->

<br>

### Run from source

```bash
python server.py                     # start the bridge and open the UI
python server.py --demo              # no headphones needed
python server.py --reclaim-bridge    # free a stuck RFCOMM channel 21
```

The local bridge runs at `http://127.0.0.1:8770` and auto-detects your headset through `bluetoothctl`.

<details>
<summary><b>Desktop app flags</b></summary>
<br>

| Flag | Description |
| :--- | :--- |
| `--demo` | Full UI offline with a simulated headset |
| `--address <MAC>` | Target a specific device |
| `--raw` | Log raw RACE TX/RX hex frames |
| `--devtools` | Open DevTools on launch |
| `F11` | Toggle fullscreen (keyboard shortcut) |

Set `JBL_DISABLE_AUTO_UPDATE=1` to skip update checks for a session.

</details>

<br>

<a name="screenshots-section"></a>

## <img src="web/assets/readme/icons/screenshots.svg" width="22" alt=""> &nbsp;Screenshots

### Desktop

<table>
<tr>
<td colspan="2">
<img src="web/assets/readme/desktop-dashboard.png" alt="Desktop dashboard" width="100%">
<p align="center"><sub><b>Dashboard</b> · Battery, ambient sound, and live headset state</sub></p>
</td>
</tr>
<tr>
<td width="50%">
<img src="web/assets/readme/desktop-equalizer.png" alt="Desktop equalizer" width="100%">
<p align="center"><sub><b>Equalizer</b> · 6 presets and a custom 10-band PEQ</sub></p>
</td>
<td width="50%">
<img src="web/assets/readme/desktop-scenes.png" alt="Desktop scenes and automation" width="100%">
<p align="center"><sub><b>Scenes</b> · Profiles applied on startup or reconnect</sub></p>
</td>
</tr>
<tr>
<td width="50%">
<img src="web/assets/readme/desktop-settings.png" alt="Desktop settings" width="100%">
<p align="center"><sub><b>Settings</b> · Assistant, prompts, auto-off, LE Audio</sub></p>
</td>
<td width="50%">
<img src="web/assets/readme/desktop-tools.png" alt="Desktop tools" width="100%">
<p align="center"><sub><b>Tools</b> · Sleep timer, find my headphones, volume guard</sub></p>
</td>
</tr>
</table>

<br>

### Phone

<table>
<tr>
<td width="25%" align="center">
<img src="web/assets/readme/phone-home.jpeg" alt="Phone home screen" width="100%">
<br><sub><b>Home</b></sub>
</td>
<td width="25%" align="center">
<img src="web/assets/readme/phone-equalizer.jpeg" alt="Phone equalizer" width="100%">
<br><sub><b>Equalizer</b></sub>
</td>
<td width="25%" align="center">
<img src="web/assets/readme/phone-scenes.jpeg" alt="Phone scenes" width="100%">
<br><sub><b>Scenes</b></sub>
</td>
<td width="25%" align="center">
<img src="web/assets/readme/phone-settings.jpeg" alt="Phone settings" width="100%">
<br><sub><b>Settings</b></sub>
</td>
</tr>
</table>

<br>

<a name="features-section"></a>

## <img src="web/assets/readme/icons/features.svg" width="22" alt=""> &nbsp;Features

All features are verified on a real JBL Tune 770NC. Opcode-level details are in the [protocol reference](#protocol-section).

<table>
<tr>
<td width="50%" valign="top">

### <img src="web/assets/readme/icons/sound.svg" width="18" alt=""> &nbsp;Sound

- **Ambient Sound Control:** ANC, Ambient Aware, TalkThru, Off
- **10-band Equalizer:** 6 presets or custom gains from −6 to +6 dB, computed as pure-Python biquads
- **Smart Audio & Video:** prioritize quality or latency
- **Left / Right Balance:** −10 to +10
- **Max Volume Limiter**

</td>
<td width="50%" valign="top">

### <img src="web/assets/readme/icons/voice.svg" width="18" alt=""> &nbsp;Voice & Calls

- **VoiceAware sidetone:** low, mid, high
- **Voice Assistant:** native, Google, Alexa
- **Voice Prompts:** voice, tone, or off
- **Auto-Pause on TalkThru:** pauses media when TalkThru starts (from the UI or earcup) and resumes when it ends

</td>
</tr>
<tr>
<td width="50%" valign="top">

### <img src="web/assets/readme/icons/device.svg" width="18" alt=""> &nbsp;Device

- **Device info:** battery, color, serial number
- **Auto Power Off:** 1 to 1080 minutes
- **LE Audio toggle:** reboots the headset's Bluetooth stack
- **Remote Shutdown**
- **Live updates:** button presses, battery, and EQ changes appear in the UI instantly

</td>
<td width="50%" valign="top">

### <img src="web/assets/readme/icons/linux.svg" width="18" alt=""> &nbsp;Linux Integration

- **Auto-connect watchdog:** wakes the bridge via BlueZ D-Bus when the headset connects
- **Scenes:** save sound and power settings as a profile, applied on startup or reconnect
- **Multipoint switcher:** hand audio between PC and phone (BlueZ, PipeWire, optional ADB pause)
- **Sleep timer:** pauses media via MPRIS, then powers off
- **Find My Headphones:** plays a ramping chime
- **Volume guard:** warns after long, loud sessions (default: above 75% for 60 min)

</td>
</tr>
</table>

<br>

<a name="cli-section"></a>

## <img src="web/assets/readme/icons/cli.svg" width="22" alt=""> &nbsp;CLI

Everything the app does is also available from `jbl.py`.

```bash
python jbl.py status                          # read everything
python jbl.py anc on|ambient|talkthru|off
python jbl.py eq studio                       # or: bass, club, extreme_bass, vocal, jazz, off
```

<details>
<summary><b>Full command reference</b></summary>
<br>

```bash
# Equalizer
python jbl.py eq studio                                  # presets: studio, bass, club, extreme_bass, vocal, jazz
python jbl.py eq off                                     # bypass EQ (slot 0)
python jbl.py eq-custom --gains 6,4,2,0,-2,-4,0,3,5,6    # custom 10-band, -6..+6 dB
python jbl.py eq-dump                                    # read active EQ state + NVKey data

# VoiceAware (call sidetone)
python jbl.py voiceaware on --level low|mid|high
python jbl.py voiceaware off

# Smart Audio & Video
python jbl.py smart-av audio        # AAC 256 kbps, SBC 53, 150 ms
python jbl.py smart-av video        # AAC 197 kbps, SBC 46, 100 ms

# Left / Right balance (-10..+10)
python jbl.py balance on --offset 5
python jbl.py balance off

# Find & shutdown
python jbl.py find-me on|off        # Airoha 0x2C01 FindMe command
python jbl.py shutdown              # power off remotely

# System & audio
python jbl.py assistant native|google|alexa
python jbl.py voice-prompts voice|tone|off
python jbl.py max-volume on|off
python jbl.py auto-off on --minutes 30    # 1..1080 minutes
python jbl.py le-audio on|off             # headset reboots its Bluetooth stack
```

</details>

<details>
<summary><b>Use it as a Python module</b></summary>
<br>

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

</details>

<br>

<a name="how-section"></a>

## <img src="web/assets/readme/icons/how.svg" width="22" alt=""> &nbsp;How it works

```mermaid
flowchart LR
    H["JBL Tune 770NC<br/><sub>Airoha firmware</sub>"]
    J["jbl.py<br/><sub>RACE protocol</sub>"]
    S["server.py<br/><sub>HTTP bridge · :8770</sub>"]
    UI["Web UI / AppImage"]
    L["BlueZ · PipeWire · MPRIS"]

    H <-->|"RFCOMM ch. 21"| J
    J <--> S
    S <-->|"REST + SSE"| UI
    L -.->|"D-Bus events"| S
```

The headset speaks **Airoha RACE** over a Bluetooth Classic RFCOMM channel, and `jbl.py` implements that protocol using only the Python standard library.

`server.py` wraps it in a local HTTP bridge with a REST API and a Server-Sent Events stream for live updates. The web UI and Electron desktop app sit on top.

<br>

<a name="requirements-section"></a>

## <img src="web/assets/readme/icons/requirements.svg" width="22" alt=""> &nbsp;Requirements

- **Arch Linux**, or any distro with BlueZ and `bluetoothctl`
- **Python 3.10+**, standard library only
- A **JBL Tune 770NC**, paired and connected over Bluetooth Classic (BR/EDR)

<br>

<a name="troubleshooting-section"></a>

## <img src="web/assets/readme/icons/troubleshooting.svg" width="22" alt=""> &nbsp;Troubleshooting

<details>
<summary><b><code>[Errno 16] Device or resource busy</code></b></summary>
<br>

Another bridge process on this PC, such as an older `server.py` or a crashed wrapper, is still holding RFCOMM channel 21. Click **Reclaim Bridge** in the UI (calls `POST /api/bridge/reclaim`), or run:

```bash
python server.py --reclaim-bridge
```

The desktop app does this automatically at startup.

</details>

<details>
<summary><b><code>[Errno 111] Connection refused</code> while the headphones are connected</b></summary>
<br>

Airoha headsets allow **only one RFCOMM control connection at a time**. If your phone is connected via multipoint, the official JBL Headphones app may be holding channel 21 in the background.

Force-stop it with USB debugging enabled:

```bash
adb shell am force-stop jbl.stc.com
sleep 2
python jbl.py status
```

You can also briefly disconnect the headphones in your phone's Bluetooth settings.

</details>

<details>
<summary><b>Headset reboots after toggling LE Audio</b></summary>
<br>

This is expected. Toggling the LE Audio flag (`0x0093` `AA B1`) restarts the headset's Bluetooth stack. Wait a few seconds for it to reconnect before sending more commands.

</details>

<br>

<a name="protocol-section"></a>

## <img src="web/assets/readme/icons/protocol.svg" width="22" alt=""> &nbsp;Protocol reference

Reverse-engineered from the Airoha RACE RFCOMM protocol as used by **JBL Headphones v5.38.2**.

<details>
<summary><b>Hardware verification matrix: opcodes and NVKeys</b></summary>
<br>

| Feature | Read | Write | Verified via |
| :--- | :---: | :---: | :--- |
| Ambient Sound Control | ✓ | ✓ | `0x0901` / `0x0E06` |
| VoiceAware / Sidetone | ✓ | ✓ | `0x2C83` / `0x2C82` cfg `0x06` / `0x07` |
| Smart Audio & Video | ✓ | ✓ | `0x1101` `0x00A9` / `0x00A8` |
| Left / Right Balance | ✓ | ✓ | `0x0037` / `0x0036`, raw `90..110` |
| Voice Assistant | ✓ | ✓ | NVKey `0xF2EA` via `0x0A00` / `0x0A01` |
| Voice Prompts | ✓ | ✓ | `0x2C83` / `0x2C82` cfg `0x09` |
| LE Audio | ✓ | ✓ | `0x0093` Harman TLV `AA B1`, reboots headset |
| Max Volume Limiter | ✓ | ✓ | `0x0014` / `0x0015` |
| Auto Power Off | ✓ | ✓ | `0x2C83` / `0x2C82` cfg `0x01` |
| Battery · Color · Serial | ✓ | — | `0x0CD6`, `0x000E`, `0x0A0C` NVKey `0xF303` |
| Equalizer (10-band PEQ) | ✓ | ✓ | Biquads → `0x0E03` realtime DSP + `0x0A01` NVKey persistence + `0x0900` slot activation |
| Live Push Notifications | ✓ | — | Unsolicited `0x5C` / `0x5D` frames → `/api/events` SSE |
| Remote Shutdown | — | ✓ | `0x1101` payload `18 00` (status `00`) |
| Sleep Timer | ✓ | ✓ | `POST /api/sleep-timer`: MPRIS pause (`playerctl` / `gdbus`) + shutdown |
| Find My Headphones | ✓ | ✓ | `POST /api/find-ping`: 48 kHz stereo A2DP chime + optional `0x2C01`; restores sink volume |
| Volume Guard | ✓ | ✓ | `GET /api/volume-guard`: PipeWire playback tracking + `notify-send` |
| Auto-Connect Watchdog | ✓ | — | `org.bluez` `PropertiesChanged` via `gdbus monitor` |
| Auto-Pause on TalkThru | ✓ | ✓ | MPRIS players paused / resumed on TalkThru |
| Multipoint Switcher | ✓ | ✓ | BlueZ handoff, PipeWire sink switching, optional ADB pause |
| Scenes & Startup Automation | ✓ | ✓ | Combined profiles applied on startup / reconnect |
| Desktop AppImage & Auto-Update | — | ✓ | Electron, SHA-256-verified GitHub Release updates |

</details>

<br>

<a name="docs-section"></a>

## <img src="web/assets/readme/icons/docs.svg" width="22" alt=""> &nbsp;Documentation

| Document | Contents |
| :--- | :--- |
| [**PROTOCOL.md**](docs/PROTOCOL.md) | The complete Airoha RACE spec: opcodes, NVKeys, and PEQ findings |
| [**ARCHITECTURE.md**](docs/ARCHITECTURE.md) | Codebase layout, bridge REST API, and frontend/backend integration |
| [**DESIGN.md**](docs/DESIGN.md) | The JBL design language and visual identity used for the UI |

<br>

---

<div align="center">

**MIT Licensed** · see [`LICENSE`](LICENSE)

<sub>Not affiliated with or endorsed by HARMAN International or JBL.</sub>

</div>
## Project notes
- 2026-12-10: clarified setup and usage notes
- 2026-12-10: clarified setup and usage notes
- 2026-12-10: clarified setup and usage notes
