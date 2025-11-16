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

### 3.12 Equalizer (Airoha PEQ Architecture)
- **Active Slot Read/Write**: `0x0901` (`00 00`) / `0x0900` (`00 00 <slot:u8>`)
  - Hardware-verified slots on Tune 770NC: `0` (Off), `1` (Default), `3` (Active App EQ slot).
- **10-Band UI Metadata**: NVKey `0xEF00 + slot` (`0xEF03` = 185 bytes: 5-byte header + 10 × 18-byte `PeqBandInfo` records containing `enable`, `type`, `freq*100`, `gain*100`, `bw*100`, `q*100`).
- **Custom Biquad Coefficients (Future Work)**: The Android app computes fixed-point biquad filter coefficients in `libnative-peq.so` (`com.airoha.libNativePeq.NativePeq`) and pushes them via `0x0E03` (`DSP_REALTIME_PEQ`) + `0x0A01` NVKey save.
