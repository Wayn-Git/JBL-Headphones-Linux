# JBL Tune 770NC — Airoha RACE Protocol Documentation

This document records the reverse-engineered Bluetooth RFCOMM / Airoha RACE protocol used by the **JBL Tune 770NC** (decompiled from `jbl.stc.com` v5.38.2: `Tune770ncControl`, `AirohaAB1562DeviceStatusControl`, `ab1562_command_race.xml`, `GetSetFeatureCmd`, and `com.airoha.libpeq` / `libmmi1562`).

## 1. Transport Layer

- **Protocol**: Bluetooth Classic (BR/EDR) RFCOMM / SPP
- **Service UUID**: `00000000-0000-0000-0099-aabbccddeeff` (Airoha SPP)
- **RFCOMM Channel**: `21`
- **Concurrency Limit**: Single active SPP client. If the Android/iOS JBL Headphones app is connected via multipoint, Linux receives `ECONNREFUSED (111)` until the phone app is closed (`adb shell am force-stop jbl.stc.com`).

## 2. Airoha RACE Frame Format

All fields are **little-endian**:

```text
Offset  Size  Field        Description
0       1     packet_type  Always 0x05
1       1     race_type    0x5A = Request, 0x5B = Response, 0x5C = Notify, 0x5D = Indication
2       2     packet_len   uint16 = 2 + len(payload)
4       2     race_id      uint16 opcode
6       N     payload      Command-specific bytes
```

## 3. Verified Command & Opcode Reference

### 3.1 Ambient Sound Control (ANC / Ambient Aware / TalkThru / Off)
- **Read**: `0x0901`, payload `05 00` -> reply `0x5B`: `05 00 <status:u8> <mode:u8> ...`
  - `0x00` = Off, `0x01` = ANC On, `0x0A` = Ambient Aware, `0x0B` = TalkThru (`0x09` on older firmware variants)
- **Write**: `0x0E06` -> reply `0x5B`
  - ANC On: `00 0a 01`
  - Ambient Aware: `00 0a 0a`
  - TalkThru: `00 0a 0b` (`00 0a 09` fallback)
  - Off: `00 0b`
- **Ambient Level**:
  - Read: `0x0901`, payload `07 00` -> reply `0x5B`: `07 00 <status:u8> <level:i16>`
  - Write: `0x0E06`, payload `00 1e <level:i16>` (`MmiStage_SetAncAaLevel62`)

### 3.2 Battery
- **Read**: `0x0CD6`, payload `00` -> reply `0x5D` (Indication): `<status:u8> <role:u8> <percent:u8>`
  - Example: `00 00 32` -> `50%`

### 3.3 VoiceAware (Call Sidetone)
Uses Airoha MMI Common Config (`0x2C83` get / `0x2C82` set):
- **On/Off** (config `0x0007`):
  - Read: `0x2C83` payload `07 00` -> reply `0x5B`: `00 07 00 <on:u8>`
  - Write: `0x2C82` payload `07 00 <on:u8>` (`0x00` = off, `0x01` = on)
- **Level** (config `0x0006`):
  - Read: `0x2C83` payload `06 00` -> reply `0x5B`: `00 06 00 <level:u16>`
  - Write: `0x2C82` payload `06 00 <level:u16>`
  - Verified levels: `1` = Low, `2` = Mid, `3` = High

### 3.4 Smart Audio & Video (Smart Switch)
- **Read**: `0x1101`, payload `a9 00` -> reply `0x5B`: `<status:u8> <key:u16> <aac:u16> <sbc:u16> <lat1:u32> <lat2:u32>`
- **Write**: `0x1101`, payload `a8 00 <aac:u16> <sbc:u16> <lat1:u32> <lat2:u32>` -> reply `0x5B`: `00`
- **Verified Presets**:
  - **Audio Mode**: `aac=256, sbc=53, lat1=150, lat2=250` (`00 01 35 00 96 00 00 00 fa 00 00 00`)
  - **Video Mode**: `aac=197, sbc=46, lat1=100, lat2=250` (`c5 00 2e 00 64 00 00 00 fa 00 00 00`)

### 3.5 Left / Right Sound Balance
- **Read**: `0x0037`, empty payload -> reply `0x5B`: `<status:u8> <on_off:u8> <level:u8>`
- **Write**: `0x0036`, payload `<on_off:u8> <level:u8>` -> reply `0x5B`: `<status:u8>`
- **Valid Range**: Center is `100` (`0x64`, offset `0`). Verified valid values `95`..`105` (clamped `90..110` for `-10..+10`). Values like `120` are rejected with status `0xFF`.

### 3.6 Voice Assistant (Multi-AI)
Stored in NVKey `0xF2EA` (`MmiStageGetVaIndex` / `MmiStageSetVaIndex`):
- **Read**: `0x0A00`, payload `ea f2 64 00` -> reply `0x5B`: `<len:u16> <index:u8>`
- **Write**: `0x0A01`, payload `ea f2 <index:u8>` -> reply `0x5B`: `00`
- **Values**: `0x00` = Amazon Alexa, `0x01` = Google Assistant, `0x02` = Xiaowei, `0x03` = XiaoAI, `0xFF` (`-1`) = Native / Default

### 3.7 Voice Prompts
- **Read**: `0x2C83`, payload `09 00` -> reply `0x5B`: `00 09 00 <lang_idx:u8>`
- **Write**:
  - English / Voice: `0x2C82` payload `09 00 00`
  - Tone Only: `0x2C82` payload `09 00 ff`
  - Off: `0x0900` payload `01 00 00`

### 3.8 LE Audio (Harman TLV Feature Wrapper)
Wrapped inside `WRITE_HM_CMD` (`0x0093`) using `GetSetFeatureCmd` (`0xAA 0xB1`):
- **Read**: `0x0093`, payload `aa b1 03 00 01 00` -> reply `0x5B`: `00 aa b1 04 02 01 01 <val:u8>`
- **Write**: `0x0093`, payload `aa b1 04 01 01 01 <0|1>` -> reply `0x5B`: `00 aa b1 04 02 01 01 <0|1>`
- **Hardware Quirk**: Toggling LE Audio restarts the headset's Bluetooth stack after ~1–2 seconds.

### 3.9 Max Volume Limiter (Safe Sound)
- **Read**: `0x0014`, empty payload -> reply `0x5B`: `00 <mode:u8>`
- **Write**: `0x0015`, payload `<mode:u8>` (`0` = off, `1` = on) -> reply `0x5B`: `00 <mode:u8>`

### 3.10 Auto Power Off
- **Read**: `0x2C83`, payload `01 00` -> reply `0x5B`: `00 01 00 <en:u16> <sec:u16> ...`
- **Write**: `0x2C82`, payload `01 00 <en:u16> <sec:u16>` -> reply `0x5B`: `00 01 00`
- **Range & Presets**: Supports custom `1`–`1080` min (`60`–`64800`s); built-in presets `30 min` = `1800s`, `1 hr` = `3600s`, `2 hr` = `7200s`

### 3.11 Device Info (Color & Serial Number)
- **Color ID**: `0x000E`, empty payload -> reply `0x5D`: `00 <color_id:u8>` (`0` = Black)
- **Serial Number**: `0x0A0C`, payload `03 f3 e8 03` (NVKey `0xF303`, len `1000`) -> reply `0x5B`:
  - `00 03 f3 <len:u16> <4B hdr> <sn_len:u8> <ASCII serial> <ver_len:u8> <ASCII hw_version>`

### 3.12 Equalizer (Airoha PEQ Architecture — `AB1568_V3` / `AB1565_Headset`)

**Device Architecture Verification**:
- `0x1002` reads `AB1565_Headset` and `0x1001` reads NVDM version `3` (`AB1568_V3`).
- On `AB1568_V3` (`AirohaPEQControl1568`), the active App PEQ slot is `3` while the flash storage offset (`peqNvOffset`) is fixed at `0`.

**Active Slot Read/Write**: `0x0901` (`00 00`) / `0x0900` (`00 00 <slot:u8>`)
- Hardware-verified slots on Tune 770NC: `0` (Off/Bypass), `1` (Default), `3` (Active App EQ slot).

**PEQ Audio Path & Subset Mapping (`AB1568_V3`)**:
- Audio Path NVKey `0xE401`: `02 00  00 00 02 e4  01 00 03 e4` (Path `0` = A2DP -> `0xE402`).
- A2DP Subset NVKey `0xE402`: variable-length entries `[count:u16] + repeat([num_items:u16] + num_items * [role:u16, coef_nvkey:u16])`; slot 3 custom entry uses `0xE42C` (`0xE410 + 28`).
- (Legacy AB155x fallback uses `0xF233` / `0xF234` / `0xF27C + slot`.)

**10-Band UI Metadata**: NVKey `0xEF00` (`peqNvOffset = 0` on `AB1568_V3`)
- 185 bytes: 5-byte header + 10 × 18-byte `PeqBandInfo` records (`enable:u8`, `type:u8`, `freq*100:i32`, `gain*100:i32`, `bw*100:i32`, `q*100:i32`).

**Extended UI Data**: NVKey `0xEF10` (`peqNvOffset = 0`)
- 18 bytes: `CategoryID:u32`, `PayloadID:u32`, `SampleRate:u32`, `BandCount:u16`, `MasterGain:u32`.

**Peak Data**: NVKey `0xEF20` (`peqNvOffset = 0`)
- 4 bytes: peak value × 100 as `i32`.

**Custom Biquad Coefficients**: Pure-Python Audio EQ Cookbook biquad synthesis matching Airoha's `libnative-peq.so` fixed-point format:
- `b0`, `b2`, `a2` in Q23 (`round(x * 2^23)`, clamped `[-8388608, 8388607]`, left-shifted `<< 8` to `int32`, split as two `uint16_le` shorts)
- `b1`, `a1` in Q22 (same packing with `2^22`)
- Output rescale in Q18→Q26 (`2^26 / prod_div`)
- 103 shorts per sample rate × 2 rates (44100 Hz + 48000 Hz) = 206 shorts = 412 bytes + 4-byte header + 8-byte rate headers = 424 bytes per NVKey (verified bit-for-bit against Tune 770NC flash `0xE42C`).

**Realtime DSP Update**: `0x0E03` (`DSP_REALTIME_PEQ`)
- Payload: `01 02 00 00` (`lead=0x01` on `AB1568_V3`, `num_rates=2`, `reserved=0`) + `<rate1_coef:210B>` + `<rate2_coef:210B>` = 425 bytes.
- Reply `0x5B`: status `00` = applied (`01` = rejected; legacy AB155x uses `lead=0x00`).
- Hardware-verified: Applies immediately to DSP before flash persistence.

**NVKey Coefficient Persistence**: `0x0A01` write to NVKey `0xE42C` (`0xE410 + 28`, offset `0`)
- 424 bytes: `02 00 00 00` + `<rate1_id:u16=1> <shorts:u16=103> <rate1_coef:206B>` + `<rate2_id:u16=2> <shorts:u16=103> <rate2_coef:206B>`.

**Save Status Notification**: `0x09FD` (`RACE_HOSTAUDIO_PEQ_SAVE_STATUS`)
- Payload: `00 2c e4` (`00 <coef_nvkey:u16_le>` = `0xE42C`) -> reply `0x5B` status `00`.

**Slot Activation After Save**: `0x0900` payload `00 00 03` activates slot 3.

**Official JBL Presets** (from `jbl_tune_670nc.json`, bands `[32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]` Hz, Q=1.0):
| Preset | Gains (dB) |
|---|---|
| Studio | -2.0, -1.0, -1.0, 0, 0, 0, 0, 0, 0, 0 |
| Bass | 4.0, 4.0, 3.0, 2.5, 0.5, 0, 0, 0, 0, 0 |
| Club | 1.0, 1.0, 1.0, 0, 0, 0, 0, 1.0, 1.0, 1.0 |
| Extreme Bass | 4.0, 4.5, 4.5, 3.5, -1.0, 0, 0, 2.0, 2.0, 0 |
| Vocal | -1.5, -3.0, -3.0, 1.0, 3.5, 3.5, 3.0, 1.5, 0, -1.5 |
| Jazz | 4.0, 2.0, 1.0, 2.5, -1.5, -1.5, 0, 1.0, 2.0, 4.0 |

### 3.13 Unsolicited Push Notifications (`0x5C` Notify / `0x5D` Indication)

The headset sends unsolicited RACE frames on the persistent RFCOMM connection:

**`0x0901` Notification** (payload `<mod_lo:u8> <mod_hi:u8> <status:u8> ...`):
- Module `5` (`NOTIFY_ANC_STATUS`): ANC mode changed (physical earcup button press).
- Module `28` (`NOTIFY_EQ_UI_PARAM`): EQ preset changed externally.
- Module `101` (`NOTIFY_AGENT_BATTERY`): Battery level update.
- Module `206`/`207`/`208`: VoiceAware / sidetone status.

**`0x2C82` Config Notification** (`0x5C`/`0x5D`):
- Config `0x01`: Auto Power Off changed.
- Config `0x06`/`0x07`: VoiceAware level/enabled changed.
- Config `0x09`: Voice Prompts changed.

**`0x0CD6` Battery Indication** (`0x5D`): `<status:u8> <role:u8> <percent:u8>`.

### 3.14 Remote Shutdown (Power Off)
- **Write**: `0x1101` (`RACE_MMI_KEY_EVENT`), payload `18 00` (`KEY_POWER_OFF = 0x0018`).
- Reply `0x5B`: status `00` = headset powering off.
- Hardware-verified: Headset shuts down and disconnects RFCOMM immediately.

### 3.15 Find My Headphones (`0x2C00` / `0x2C01` & A2DP Locator Chime)
- **Airoha Query**: `0x2C00` (`RACE_FIND_ME_QUERY_STATE`), empty payload.
- **Airoha Write**: `0x2C01` (`RACE_FIND_ME`), 3-byte payload `[blink:u8, ring:u8, target:u8]` (e.g., `01 01 01` on, `00 00 00` off).
- **Tune 770NC Hardware Finding**: Probing `0x2C00` on the Tune 770NC returns status `0x02` (`44`, consistent with `FindMyBuds` being omitted in `jbl_tune_770nc.json`). The host bridge attempts `0x2C01` best-effort (`jbl.py find-me on|off`) and primarily plays a synthesized 48 kHz stereo locator WAV chime over the active PipeWire/PulseAudio `bluez_output.<MAC>` A2DP sink (`pw-play` / `paplay`) with optional volume ramping (`40% -> 58% -> 76% -> 92%`), restoring original sink volume and mute state on stop.

### 3.16 Host Integrations (BlueZ D-Bus, Volume Guard, TalkThru Media)
- **BlueZ D-Bus Auto-Connect Watchdog**: `server.py` monitors `gdbus monitor --system --dest org.bluez` for `Connected`/`ServicesResolved` `PropertiesChanged` events matching the Tune 770NC device path, immediately wakes the RFCOMM keeper after ACL bring-up, streams `bluez_connected` / `scene_applied` SSE events, and applies any configured startup or reconnect scene server-side.
- **Listening-Time Volume Guard**: Polls PipeWire (`pactl` / `wpctl`) for active (`RUNNING`, unmuted) A2DP sink playback above a configurable percentage threshold (default `>75%` for `60 min`) and emits `notify-send` desktop alerts plus `volume_guard` / `volume_guard_alert` SSE updates.
- **Auto-Pause on TalkThru**: Transitions into `talkthru` (via HTTP `POST /api/anc` or unsolicited physical earcup `0x0901` notifications) pause active MPRIS players via `playerctl` or native `gdbus` session calls (`org.mpris.MediaPlayer2.Player.Pause`), and transitioning back out of `talkthru` resumes only those paused players.
