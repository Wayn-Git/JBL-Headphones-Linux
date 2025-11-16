#!/usr/bin/env python3
"""jbl.py — Linux RFCOMM / Airoha RACE controller for JBL Tune 770NC.

Usable both as a CLI tool and as an importable Python module (`from jbl import JBL770NC`).
Hardware-verified against JBL Tune 770NC (JBL Headphones v5.38.2 protocol).

Examples:
  python jbl.py status
  python jbl.py anc on|off|ambient|talkthru
  python jbl.py ambient-level 0
  python jbl.py eq studio|off|0..8
  python jbl.py voiceaware on --level low|mid|high
  python jbl.py voiceaware off
  python jbl.py smart-av audio|video
  python jbl.py balance on --offset 5     # -10..+10 (or --level 90..110)
  python jbl.py balance off
  python jbl.py assistant native|google|alexa
  python jbl.py voice-prompts voice|tone|off
  python jbl.py le-audio on|off           # NOTE: may reboot headset
  python jbl.py max-volume on|off
  python jbl.py auto-off on --minutes 30|60|120
"""
from __future__ import annotations

import argparse
import math
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

CHANNEL = 21
REQUEST, RESPONSE, NOTIFY, INDICATION = 0x5A, 0x5B, 0x5C, 0x5D

# RACE opcodes (uint16 little-endian on wire)
OP_DEVICE_COLOR = 0x000E      # resp 0x5D
OP_GET_SAFE_SOUND = 0x0014    # resp 0x5B
OP_SET_SAFE_SOUND = 0x0015    # resp 0x5B
OP_SET_LR_BALANCE = 0x0036    # resp 0x5B
OP_GET_LR_BALANCE = 0x0037    # resp 0x5B
OP_WRITE_HM_CMD = 0x0093      # resp 0x5B (Harman TLV wrapper, e.g. LE Audio)
OP_SET_CONFIG = 0x0900        # resp 0x5B (module u16 + value)
OP_GET_CONFIG = 0x0901        # resp 0x5B (module u16)
OP_HOSTAUDIO_PEQ_SAVE_STATUS = 0x09FD  # resp 0x5B (persist PEQ coef NVKey to DSP)
OP_NVKEY_READ = 0x0A00        # resp 0x5B (nvkey u16 + len u16)
OP_NVKEY_WRITE = 0x0A01       # resp 0x5B (nvkey u16 + data)
OP_GET_SERIAL = 0x0A0C        # resp 0x5B (nvkey 0xF303 + len 0x03E8)
OP_GET_BATTERY = 0x0CD6       # resp 0x5D
OP_DSP_REALTIME_PEQ = 0x0E03  # resp 0x5B (live biquad PEQ update)
OP_SET_ANC = 0x0E06           # resp 0x5B
OP_SYNC_PEQ_UI_WITH_FW = 0x0E2B  # resp 0x5B
OP_SMART_SWITCH = 0x1101      # resp 0x5B (0x00A9 get, 0x00A8 set)
OP_MMI_KEY_EVENT = 0x1101     # resp 0x5B (0x0018 = SHUTDOWN_DEVICE)
OP_GET_FW_VERSION = 0x1C07    # resp 0x5D (payload: 01 ff)
OP_FIND_ME_QUERY = 0x2C00     # resp 0x5B (query FindMe state; status 0x02 if unsupported)
OP_FIND_ME = 0x2C01           # resp 0x5B (blink, ring, target; Airoha FindMy)
OP_SET_COMMON_CFG = 0x2C82    # resp 0x5B (config_type u16 + value)
OP_GET_COMMON_CFG = 0x2C83    # resp 0x5B (config_type u16)

# 0x0900 / 0x0901 module IDs
MOD_PEQ_GROUP = 0x0000
MOD_VP_ONOFF = 0x0001
MOD_ANC_MODE = 0x0005
MOD_AMBIENT_LEVEL = 0x0007

# Airoha Notify module IDs (0x5C / 0x5D unsolicited frames)
NOTIFY_ANC_STATUS = 5
NOTIFY_EQ_UI_PARAM = 28
NOTIFY_AGENT_BATTERY = 101
NOTIFY_AWS_STATE = 104
NOTIFY_AUTO_PLAY_PAUSE = 202
NOTIFY_VOICE_AWARE_LEVEL = 206
NOTIFY_VOICE_AWARE_STATUS = 207
NOTIFY_SIDE_TONE_LEVEL = 208

# 0x1101 MMI key events
KEY_POWER_OFF = 0x0018

# 0x2C82 / 0x2C83 common config types
CFG_AUTO_POWER_OFF = 0x0001
CFG_SIDETONE_LEVEL = 0x0006
CFG_SIDETONE_ONOFF = 0x0007
CFG_VP_LANG_INDEX = 0x0009

# NVKeys
NVKEY_VA_INDEX = 0xF2EA       # Voice Assistant index
NVKEY_SERIAL = 0xF303
# Legacy AB155x PEQ NVKeys (default in AirohaPeqMgr)
NVKEY_PEQ_AUDIO_PATH = 0xF233   # maps audio path (0=A2DP) -> PEQ subset NVKey
NVKEY_PEQ_SUBSET_BASE = 0xF234  # lists active PEQ slots & their coef NVKeys
NVKEY_PEQ_COEF_CUSTOM_BASE = 0xF27C  # 0xF260 + 28 -> + offset
# AB1568_V3 / AB1565_Headset / AB158x PEQ NVKeys (hardware-verified on Tune 770NC flash)
NVKEY_PEQ_V3_AUDIO_PATH = 0xE401
NVKEY_PEQ_V3_SUBSET_BASE = 0xE402
NVKEY_PEQ_V3_COEF_CUSTOM_BASE = 0xE42C  # 0xE410 + 28 -> + offset (offset=0 on 1568)
NVKEY_PEQ_UI_BASE = 0xEF00      # + nv_offset -> 10-band UI curve data (offset=0 on 1568)
NVKEY_PEQ_UI_EXT_BASE = 0xEF10  # + nv_offset -> PeqUiExtDataStru metadata
NVKEY_PEQ_UI_PEAK_BASE = 0xEF20 # + nv_offset -> int32(peak_db * 100)

# 1. Noise control mappings (100% hardware-verified on Tune 770NC)
ANC_MODES = {
    0x00: "off",
    0x01: "on (noise cancelling)",
    0x09: "talkthru",
    0x0A: "ambient",
    0x0B: "talkthru",
}
ANC_CODE_TO_KEY = {
    0x00: "off",
    0x01: "on",
    0x02: "on",
    0x03: "on",
    0x04: "on",
    0x09: "talkthru",
    0x0A: "ambient",
    0x0B: "talkthru",
}
ANC_WRITES = {
    "on": bytes.fromhex("00 0a 01"),
    "off": bytes.fromhex("00 0b"),
    "ambient": bytes.fromhex("00 0a 0a"),
    "talkthru": bytes.fromhex("00 0a 0b"),
}
ANC_EXPECTED = {"on": {0x01}, "off": {0x00}, "ambient": {0x0A}, "talkthru": {0x0B, 0x09}}

# 2. VoiceAware levels (100% hardware-verified on Tune 770NC)
VOICEAWARE_LEVELS = {"low": 1, "mid": 2, "high": 3}
VOICEAWARE_NAMES = {v: k for k, v in VOICEAWARE_LEVELS.items()}

# 3. Smart Audio & Video presets (hardware-verified tuples: aac, sbc, lat1, lat2)
SMART_AV_PRESETS = {
    "audio": (256, 53, 150, 250),
    "video": (197, 46, 100, 250),
}
SMART_AV_BY_TUPLE = {v: k for k, v in SMART_AV_PRESETS.items()}

# 4. EQ presets (Tune 770NC uses slot 0=Off, 1=Default, 3=Active App PEQ slot)
# Official curves extracted from JBL Headphones v5.38.2 (assets/eq/jbl_tune_670nc.json
# referenced by product_list.json for JBL Tune 770NC, eqGainRange=[-6, 6]).
PEQ_APP_SLOT = 3
PEQ_STANDARD_FREQS = (32.0, 64.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)
PEQ_GAIN_MIN = -6.0
PEQ_GAIN_MAX = 6.0

OFFICIAL_EQ_PRESETS: dict[str, dict[str, Any]] = {
    "studio": {
        "name": "STUDIO",
        "category": 7,
        "payload_id": 20,
        "freqs": list(PEQ_STANDARD_FREQS),
        "gains": [-2.0, -1.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "q": [1.0] * 10,
    },
    "bass": {
        "name": "BASS",
        "category": 3,
        "payload_id": 3,
        "freqs": list(PEQ_STANDARD_FREQS),
        "gains": [4.0, 4.0, 3.0, 2.5, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0],
        "q": [1.0] * 10,
    },
    "club": {
        "name": "CLUB",
        "category": 6,
        "payload_id": 19,
        "freqs": list(PEQ_STANDARD_FREQS),
        "gains": [1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
        "q": [1.0] * 10,
    },
    "extreme_bass": {
        "name": "EXTREME BASS",
        "category": 9,
        "payload_id": 8,
        "freqs": list(PEQ_STANDARD_FREQS),
        "gains": [4.0, 4.5, 4.5, 3.5, -1.0, 0.0, 0.0, 2.0, 2.0, 0.0],
        "q": [1.0] * 10,
    },
    "vocal": {
        "name": "VOCAL",
        "category": 2,
        "payload_id": 2,
        "freqs": list(PEQ_STANDARD_FREQS),
        "gains": [-1.5, -3.0, -3.0, 1.0, 3.5, 3.5, 3.0, 1.5, 0.0, -1.5],
        "q": [1.0] * 10,
    },
    "jazz": {
        "name": "JAZZ",
        "category": 1,
        "payload_id": 1,
        "freqs": list(PEQ_STANDARD_FREQS),
        "gains": [4.0, 2.0, 1.0, 2.5, -1.5, -1.5, 0.0, 1.0, 2.0, 4.0],
        "q": [1.0] * 10,
    },
}

EQ_PRESETS = {
    "off": 0,
    "slot1": 1,
    "studio": 3,
    "bass": 3,
    "club": 3,
    "extreme_bass": 3,
    "vocal": 3,
    "jazz": 3,
    "custom": 3,
}
EQ_NAMES = {0: "off", 1: "slot1", 3: "custom"}

# 5. Voice Assistant indices (hardware-verified: native=0xFF, google=1)
AI_MODES = {
    "alexa": 0,
    "google": 1,
    "xiaowei": 2,
    "xiaoai": 3,
    "native": 0xFF,
}
AI_NAMES = {v: k for k, v in AI_MODES.items()}

# 6. GetSetFeatureCmd (0xAA 0xB1 <len> <subcmd> ...)
HM_FEATURE_LE_AUDIO = 0x01

# 7. L/R Balance bounds (hardware-verified: 95/100/105 OK, 120 rejected with 0xFF)
BALANCE_CENTER = 100
BALANCE_MIN = 90
BALANCE_MAX = 110


def build_frame(opcode: int, payload: bytes = b"", kind: int = REQUEST) -> bytes:
    """Build a single Airoha RACE frame."""
    return struct.pack("<BBHH", 0x05, kind, 2 + len(payload), opcode) + payload


def build_hm_feature_get(feature_id: int) -> bytes:
    """Build Harman GetSetFeatureCmd GET payload (AA B1 03 00 <key> 00)."""
    inner = bytes([0x00, feature_id & 0xFF, 0x00])
    return bytes([0xAA, 0xB1, len(inner)]) + inner


def build_hm_feature_set(feature_id: int, enabled: bool) -> bytes:
    """Build Harman GetSetFeatureCmd SET payload (AA B1 04 01 <key> 01 <val>)."""
    inner = bytes([0x01, feature_id & 0xFF, 0x01, 0x01 if enabled else 0x00])
    return bytes([0xAA, 0xB1, len(inner)]) + inner


def parse_serial_payload(body: bytes) -> Optional[dict]:
    """Parse NVKey 0xF303 serial payload: status + nvkey(u16) + len(u16) + 4B hdr + len-prefixed strings."""
    if len(body) < 10 or body[0] != 0:
        return None
    total_len = struct.unpack_from("<H", body, 3)[0]
    data = body[5 : 5 + total_len]
    # Header is 4 bytes (e.g. 01 01 00 00), followed by length-prefixed ASCII fields
    pos = 4
    fields = []
    while pos < len(data):
        flen = data[pos]
        pos += 1
        if flen == 0 or pos + flen > len(data):
            break
        fields.append(data[pos : pos + flen].decode("ascii", errors="replace"))
        pos += flen
    if not fields:
        return None
    return {
        "serial": fields[0],
        "hw_version": fields[1] if len(fields) > 1 else None,
        "raw": body,
    }


def normalize_eq_preset_name(preset: str) -> str:
    key = preset.strip().lower().replace("-", "_").replace(" ", "_")
    if key == "extremebass":
        return "extreme_bass"
    return key


def normalize_eq_bands(
    bands: Optional[list[dict[str, Any]]] = None,
    freqs: Optional[list[float]] = None,
    gains: Optional[list[float]] = None,
    qs: Optional[list[float]] = None,
) -> list[dict[str, Any]]:
    """Normalize 10 PEQ bands to finite clamped dict records."""
    out: list[dict[str, Any]] = []
    for i in range(10):
        raw_b = bands[i] if bands and i < len(bands) and isinstance(bands[i], dict) else {}
        default_fc = PEQ_STANDARD_FREQS[i]
        fc = float(freqs[i] if freqs and i < len(freqs) else raw_b.get("freq", default_fc))
        fc = max(20.0, min(20000.0, fc))
        g = float(gains[i] if gains and i < len(gains) else raw_b.get("gain", 0.0))
        g = max(PEQ_GAIN_MIN, min(PEQ_GAIN_MAX, round(g, 2)))
        q = float(qs[i] if qs and i < len(qs) else raw_b.get("q", 1.0))
        q = max(0.25, min(10.0, round(q, 2)))
        bw = round(fc / q, 2)
        out.append({
            "enable": bool(raw_b.get("enable", True)),
            "type": int(raw_b.get("type", 2)),
            "freq": round(fc, 2),
            "gain": g,
            "bw": bw,
            "q": q,
        })
    return out


def identify_eq_preset(bands: list[dict[str, Any]], slot: int) -> str:
    """Match a 10-band PEQ curve against the official Tune 770NC presets."""
    if slot == 0:
        return "off"
    if slot == 1:
        return "slot1"
    if len(bands) != 10:
        return "custom"
    for key, spec in OFFICIAL_EQ_PRESETS.items():
        if all(
            abs(float(b.get("gain", 0.0)) - g) <= 0.06
            and abs(float(b.get("freq", 0.0)) - f) <= 1.0
            for b, f, g in zip(bands, spec["freqs"], spec["gains"])
        ):
            return key
    return "custom"


def _quant24(val: float, qbits: int) -> int:
    """Match libnative-peq.so 24-bit saturation + half-up floor quantization."""
    scaled = val * float(1 << qbits) + 0.5
    if scaled <= -8388608.0:
        q = -8388608
    elif scaled >= 8388607.0:
        q = 8388607
    else:
        q = math.floor(scaled)
    return int(q)


def _peaking_biquad(fc: float, gain_db: float, bw: float, fs: float) -> tuple[float, float, float, float, float]:
    """Audio EQ Cookbook peaking IIR normalized to H(z) = (b0+b1 z^-1+b2 z^-2)/(1+a1 z^-1+a2 z^-2)."""
    if fc <= 0.0 or fc >= fs * 0.499 or bw <= 0.0:
        return (1.0, 0.0, 0.0, 0.0, 0.0)
    q = fc / bw
    w0 = 2.0 * math.pi * fc / fs
    A = 10.0 ** (gain_db / 40.0)
    alpha = math.sin(w0) / (2.0 * q)
    a0 = 1.0 + alpha / A
    b0 = (1.0 + alpha * A) / a0
    b1 = (-2.0 * math.cos(w0)) / a0
    b2 = (1.0 - alpha * A) / a0
    a2 = (1.0 - alpha / A) / a0
    return (b0, b1, b2, b1, a2)


def _eval_mag_at_freq(biquads: list[tuple[float, float, float, float, float]], freq: float, fs: float) -> float:
    w = 2.0 * math.pi * freq / fs
    c1 = math.cos(w)
    s1 = math.sin(w)
    c2 = 2.0 * c1 * c1 - 1.0
    s2 = 2.0 * s1 * c1
    mag2 = 1.0
    for b0, b1, b2, a1, a2 in biquads:
        nr = b0 + b1 * c1 + b2 * c2
        ni = -b1 * s1 - b2 * s2
        dr = 1.0 + a1 * c1 + a2 * c2
        di = -a1 * s1 - a2 * s2
        den = dr * dr + di * di
        if den > 1e-30:
            mag2 *= (nr * nr + ni * ni) / den
    return math.sqrt(mag2)


def _peak_response_mag(
    biquads: list[tuple[float, float, float, float, float]],
    centers: list[float],
    fs: float,
) -> float:
    """Estimate peak linear magnitude across [0, fs/2) matching libnative-peq's 1 Hz FFT scan."""
    nyquist = int(fs // 2)
    sample_freqs: set[int] = set(range(0, nyquist, 8))
    for f0 in centers:
        ci = int(round(f0))
        lo = max(0, ci - 40)
        hi = min(nyquist, ci + 41)
        sample_freqs.update(range(lo, hi))
    peak = 0.0
    peak_f = 0
    for f in sample_freqs:
        m = _eval_mag_at_freq(biquads, float(f), fs)
        if m > peak:
            peak = m
            peak_f = f
    for f in range(max(0, peak_f - 16), min(nyquist, peak_f + 17)):
        m = _eval_mag_at_freq(biquads, float(f), fs)
        if m > peak:
            peak = m
    return max(peak, 1e-6)


def synthesize_rate_coef_struct(
    rate_id: int,
    fs: float,
    bands: list[dict[str, Any]],
    master_gain_db: float = 0.0,
) -> tuple[bytes, float]:
    """Build Airoha CoefParamStruct bytes matching libnative-peq.so fixed-point Q23/Q22/Q26 scaling."""
    enabled = [b for b in bands if b.get("enable", True)]
    if not enabled:
        enabled = normalize_eq_bands()
    biquads = [
        _peaking_biquad(float(b["freq"]), float(b["gain"]), float(b["bw"]), fs)
        for b in enabled
    ]
    centers = [float(b["freq"]) for b in enabled]
    peak_mag = _peak_response_mag(biquads, centers, fs)
    peak_db = 20.0 * math.log10(peak_mag)
    peak_scale = (peak_mag * 0.25) if peak_mag > 4.0 else 1.0

    shorts: list[int] = [len(biquads)]
    prod_div = 1.0
    cum_peak_stages: list[tuple[float, float, float, float, float]] = []

    for idx, (b0, b1, b2, a1, a2) in enumerate(biquads):
        max_coef = max(abs(b0), abs(0.5 * b1), abs(b2))
        if idx == 0:
            div_k = peak_scale * max_coef * 1.19
            h0_peak = _peak_response_mag([(b0, b1, b2, a1, a2)], [centers[0]], fs)
            if (h0_peak / max(div_k, 1e-12)) > 4.0:
                div_k = peak_scale * max(1.0, max_coef) * 1.19
            prod_div *= div_k
        else:
            div_k = max_coef
            cum_peak_stages.append((b0, b1, b2, a1, a2))
            if (_peak_response_mag([biquads[0], *cum_peak_stages], centers[: idx + 1], fs) / max(prod_div * div_k, 1e-12)) > 1.0:
                div_k = max(1.0, div_k)
            prod_div *= div_k

        b0_i32 = _quant24(b0 / div_k, 23) << 8
        b1_i32 = _quant24(b1 / div_k, 22) << 8
        b2_i32 = _quant24(b2 / div_k, 23) << 8
        a1_i32 = _quant24(a1, 22) << 8
        a2_i32 = _quant24(a2, 23) << 8
        for w in (b0_i32, b1_i32, b2_i32, a1_i32, a2_i32):
            shorts.append((w >> 16) & 0xFFFF)
            shorts.append(w & 0xFFFF)

    # change_rescale_cofe(mode=1) + get_cofe_count Q18->Q26 packing
    rescaling_db = master_gain_db
    if peak_mag <= 8.0:
        max_headroom = 18.0618 - peak_db
        if max_headroom < rescaling_db:
            rescaling_db = max_headroom
        mag_cap = 1.0
    else:
        mag_cap = 8.0 / peak_mag
    output_gain = (10.0 ** (rescaling_db / 20.0)) * prod_div * mag_cap
    rescale_i32 = _quant24(output_gain, 18) << 8
    shorts.append((rescale_i32 >> 16) & 0xFFFF)
    shorts.append(rescale_i32 & 0xFFFF)

    coef_bytes = struct.pack(f"<{len(shorts)}H", *shorts)
    return struct.pack("<HH", rate_id, len(shorts)) + coef_bytes, peak_db


def synthesize_peq_payloads(
    bands: list[dict[str, Any]],
    master_gain_db: float = 0.0,
    realtime_lead: int = 0x01,
) -> tuple[bytes, bytes, float]:
    """Return (realtime_0x0E03_payload, save_coef_nvkey_payload, peak_db) for 44.1 kHz and 48 kHz."""
    c441, peak441 = synthesize_rate_coef_struct(1, 44100.0, bands, master_gain_db)
    c480, peak480 = synthesize_rate_coef_struct(2, 48000.0, bands, master_gain_db)
    body = struct.pack("<HH", 2, 0) + c441 + c480
    return bytes([realtime_lead & 0xFF]) + body, body, max(peak441, peak480)


def parse_peq_subset_records(raw: Optional[bytes]) -> list[bytes]:
    """Parse variable-length PEQ subset table records (AirohaPeqMgr.getPeqDefaultGroupNum format)."""
    if not raw or len(raw) < 2:
        return []
    count = struct.unpack_from("<H", raw, 0)[0]
    off = 2
    records: list[bytes] = []
    for _ in range(count):
        if off + 2 > len(raw):
            break
        num_items = struct.unpack_from("<H", raw, off)[0]
        rec_len = 2 + num_items * 4
        if num_items <= 0 or off + rec_len > len(raw):
            break
        records.append(raw[off : off + rec_len])
        off += rec_len
    return records


def build_peq_ui_data(bands: list[dict[str, Any]]) -> bytes:
    """Serialize 10-band PeqUiDataStru (5B header + 10 * 18B = 185 bytes)."""
    chunks = [b"\x01\x00\x00\x00\x00"]
    for b in normalize_eq_bands(bands):
        fc = float(b["freq"])
        g = float(b["gain"])
        q = float(b["q"])
        bw = float(b["bw"]) if "bw" in b else (fc / max(q, 0.1))
        chunks.append(struct.pack(
            "<BBiiii",
            1 if b.get("enable", True) else 0,
            int(b.get("type", 2)) & 0xFF,
            int(round(fc * 100.0)),
            int(round(g * 100.0)),
            int(round(bw * 100.0)),
            int(round(q * 100.0)),
        ))
    return b"".join(chunks)


def build_peq_ui_ext_data(
    category_id: int = 104,
    payload_id: int = 104,
    sample_rate: int = 48000,
    band_count: int = 10,
    master_gain_db: float = 0.0,
) -> bytes:
    """Serialize PeqUiExtDataStru (18 bytes) for NVKey 0xEF10+slot."""
    return struct.pack(
        "<iiiHi",
        int(category_id),
        int(payload_id),
        int(sample_rate),
        int(band_count),
        int(round(master_gain_db * 100.0)),
    )


def parse_peq_ui_data(data: bytes) -> Optional[dict]:
    """Parse Airoha PeqUiDataStru (5B header + N * 18B PeqBandInfo records)."""
    if len(data) < 23:
        return None
    keep_rescale = data[0]
    rescale_raw = data[1:5].hex(" ")
    bands = []
    for off in range(5, len(data) - 17, 18):
        enable, btype = data[off], data[off + 1]
        freq, gain, bw, q = struct.unpack_from("<iiii", data, off + 2)
        bands.append({
            "enable": bool(enable),
            "type": btype,
            "freq": round(freq / 100.0, 2),
            "gain": round(gain / 100.0, 2),
            "bw": round(bw / 100.0, 2),
            "q": round(q / 100.0, 2),
        })
    return {"keep_rescale": keep_rescale, "rescale_raw": rescale_raw, "bands": bands}


def parse_race_notification(kind: int, opcode: int, payload: bytes) -> Optional[dict[str, Any]]:
    """Decode unsolicited 0x5C (NOTIFY) and 0x5D (INDICATION) RACE frames."""
    if kind not in (NOTIFY, INDICATION):
        return None
    if opcode == OP_GET_CONFIG and len(payload) >= 4 and payload[2] == 0:
        mod = struct.unpack_from("<H", payload, 0)[0]
        val = payload[3]
        if mod == MOD_ANC_MODE:
            return {
                "type": "anc",
                "code": val,
                "anc": ANC_CODE_TO_KEY.get(val),
                "mode": ANC_MODES.get(val, f"0x{val:02x}"),
            }
        if mod == NOTIFY_AGENT_BATTERY and val <= 100:
            return {"type": "battery", "battery": val}
        if mod == NOTIFY_EQ_UI_PARAM:
            parsed: dict[str, Any] = {"type": "eq", "index": val}
            if len(payload) >= 7:
                ui_len = struct.unpack_from("<H", payload, 4)[0]
                if 6 + ui_len <= len(payload):
                    ui = parse_peq_ui_data(payload[6 : 6 + ui_len])
                    if ui:
                        parsed["bands"] = ui["bands"][:10]
                        parsed["preset"] = identify_eq_preset(parsed["bands"], val)
            return parsed
        if mod == NOTIFY_VOICE_AWARE_STATUS:
            return {"type": "voiceaware", "enabled": bool(val)}
        if mod in (NOTIFY_VOICE_AWARE_LEVEL, NOTIFY_SIDE_TONE_LEVEL):
            level = VOICEAWARE_NAMES.get(val)
            return {"type": "voiceaware", "level_code": val, "level": level}
        return {"type": "config_notify", "module": mod, "value": val}

    if opcode == OP_SET_COMMON_CFG:
        # 0x2C82 common config push (0x5D: [00, mod_lo, mod_hi, val]; 0x5C: [mod_lo, mod_hi, val..])
        if kind == INDICATION and len(payload) >= 4 and payload[0] == 0:
            mod = struct.unpack_from("<H", payload, 1)[0]
            val = payload[3]
        elif kind == NOTIFY and len(payload) >= 3:
            mod = struct.unpack_from("<H", payload, 0)[0]
            val = struct.unpack_from("<h", payload, 2)[0] if (mod == CFG_SIDETONE_LEVEL and len(payload) >= 4) else payload[2]
        else:
            return None
        if mod == CFG_SIDETONE_ONOFF:
            return {"type": "voiceaware", "enabled": bool(val)}
        if mod == CFG_SIDETONE_LEVEL:
            return {"type": "voiceaware", "level_code": val, "level": VOICEAWARE_NAMES.get(val)}
        return {"type": "common_notify", "cfg_type": mod, "value": val}

    if opcode == OP_GET_BATTERY and len(payload) >= 3 and payload[0] == 0 and payload[2] <= 100:
        return {"type": "battery", "battery": payload[2]}
    return None


class RaceTransport:
    """Thread-safe RFCOMM RACE frame transport with optional continuous RX listener."""

    def __init__(
        self,
        sock: socket.socket,
        raw: bool = False,
        on_notify: Optional[Callable[[int, int, bytes], None]] = None,
        on_disconnect: Optional[Callable[[Optional[Exception]], None]] = None,
    ):
        self.sock = sock
        self.raw = raw
        self.on_notify = on_notify
        self.on_disconnect = on_disconnect
        self.buf = b""
        self._cmd_lock = threading.Lock()
        self._rx_lock = threading.Lock()
        self._closed = False
        self._reader_thread: Optional[threading.Thread] = None
        self._pending: Optional[dict[str, Any]] = None

    def _frames(self):
        while True:
            start = self.buf.find(0x05)
            if start < 0:
                self.buf = b""
                return
            self.buf = self.buf[start:]
            if len(self.buf) < 6:
                return
            kind, length, opcode = struct.unpack_from("<BHH", self.buf, 1)
            if kind not in (REQUEST, RESPONSE, NOTIFY, INDICATION) or length < 2:
                self.buf = self.buf[1:]
                continue
            if len(self.buf) < 4 + length:
                return
            payload = self.buf[6 : 4 + length]
            self.buf = self.buf[4 + length :]
            yield kind, opcode, payload

    def _emit_notify(self, kind: int, opcode: int, body: bytes) -> None:
        if self.on_notify and kind in (NOTIFY, INDICATION):
            try:
                self.on_notify(kind, opcode, body)
            except Exception:
                pass

    def _dispatch_frame(self, kind: int, opcode: int, body: bytes) -> Optional[bytes]:
        matched = False
        pend = self._pending
        if (
            pend is not None
            and not pend["done"]
            and (pend["want"] is None or kind == pend["want"])
            and opcode == pend["opcode"]
            and (pend["match"] is None or pend["match"](body))
        ):
            pend["result"] = body
            pend["done"] = True
            pend["event"].set()
            matched = True
        if not matched and kind in (NOTIFY, INDICATION):
            self._emit_notify(kind, opcode, body)
        return body if matched else None

    def start_reader(self) -> None:
        """Spawn a background thread reading all inbound RACE frames continuously."""
        if self._reader_thread is not None and self._reader_thread.is_alive():
            return

        def _loop() -> None:
            disc_err: Optional[Exception] = None
            while not self._closed:
                try:
                    chunk = self.sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError as err:
                    if not self._closed:
                        disc_err = err
                    break
                if not chunk:
                    if not self._closed:
                        disc_err = ConnectionError("The headset closed the connection.")
                    break
                if self.raw:
                    print("  rx", chunk.hex(" "))
                with self._rx_lock:
                    self.buf += chunk
                    for kind, got, body in self._frames():
                        self._dispatch_frame(kind, got, body)

            with self._rx_lock:
                pend = self._pending
                if pend is not None and not pend["done"]:
                    pend["error"] = disc_err or ConnectionError("Transport closed.")
                    pend["done"] = True
                    pend["event"].set()
            if not self._closed and self.on_disconnect:
                try:
                    self.on_disconnect(disc_err)
                except Exception:
                    pass

        self._reader_thread = threading.Thread(target=_loop, name="race-rx", daemon=True)
        self._reader_thread.start()

    def close(self) -> None:
        self._closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        t = self._reader_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def request(
        self,
        opcode: int,
        payload: bytes = b"",
        want: Optional[int] = RESPONSE,
        match: Optional[Callable[[bytes], bool]] = None,
        timeout: float = 1.5,
    ) -> Optional[bytes]:
        """Send one RACE command and return the first matching reply payload."""
        frame = build_frame(opcode, payload)
        with self._cmd_lock:
            if self._closed:
                raise ConnectionError("Transport closed.")
            if self._reader_thread is not None and self._reader_thread.is_alive():
                pend: dict[str, Any] = {
                    "want": want,
                    "opcode": opcode,
                    "match": match,
                    "event": threading.Event(),
                    "result": None,
                    "error": None,
                    "done": False,
                }
                with self._rx_lock:
                    self._pending = pend
                try:
                    if self.raw:
                        print("  tx", frame.hex(" "))
                    self.sock.sendall(frame)
                    pend["event"].wait(timeout=timeout)
                    if pend["error"] is not None:
                        raise pend["error"]
                    return pend["result"]
                finally:
                    with self._rx_lock:
                        if self._pending is pend:
                            self._pending = None

            if self.raw:
                print("  tx", frame.hex(" "))
            self.sock.sendall(frame)
            end = time.monotonic() + timeout
            found = None
            while found is None and time.monotonic() < end:
                try:
                    chunk = self.sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    raise ConnectionError("The headset closed the connection.")
                if self.raw:
                    print("  rx", chunk.hex(" "))
                self.buf += chunk
                for kind, got, body in self._frames():
                    if (
                        found is None
                        and (want is None or kind == want)
                        and got == opcode
                        and (match is None or match(body))
                    ):
                        found = body
                    elif kind in (NOTIFY, INDICATION):
                        self._emit_notify(kind, got, body)
            return found


class JBL770NC:
    """High-level controller for JBL Tune 770NC features."""

    def __init__(self, transport: RaceTransport):
        self.tx = transport
        self._peq_layout: Optional[dict[str, Any]] = None
        self._ensured_subset_coefs: set[int] = set()
        self._active_eq_slot: Optional[int] = None

    def _get_config(self, module: int) -> Optional[bytes]:
        key = struct.pack("<H", module)
        return self.tx.request(
            OP_GET_CONFIG,
            key,
            match=lambda b: len(b) >= 3 and b[:2] == key,
        )

    def _get_common(self, cfg_type: int) -> Optional[bytes]:
        key = struct.pack("<H", cfg_type)
        return self.tx.request(
            OP_GET_COMMON_CFG,
            key,
            match=lambda b: len(b) >= 3 and b[1:3] == key,
        )

    # --- 1. Ambient Sound Control ---
    def get_anc_mode(self) -> Optional[dict]:
        b = self._get_config(MOD_ANC_MODE)
        if b is None or len(b) < 4 or b[2] != 0:
            return None
        code = b[3]
        return {"code": code, "mode": ANC_MODES.get(code, f"unknown (0x{code:02x})"), "raw": b}

    def set_anc_mode(self, mode: str, verify: bool = True) -> dict:
        reply = self.tx.request(OP_SET_ANC, ANC_WRITES[mode])
        if not verify and mode != "talkthru":
            return {"reply": reply, "after": None, "ok": reply is not None and (len(reply) == 0 or reply[0] == 0)}
        time.sleep(0.18 if mode == "talkthru" else 0.12)
        after = self.get_anc_mode()
        expected = ANC_EXPECTED[mode]
        if mode == "talkthru" and (after is None or after["code"] not in expected):
            # Fallback for firmware variants that expose TalkThru on filter 0x09.
            reply = self.tx.request(OP_SET_ANC, bytes.fromhex("00 0a 09"))
            time.sleep(0.2)
            after = self.get_anc_mode()
        return {"reply": reply, "after": after, "ok": after is not None and after["code"] in expected}

    def get_ambient_level(self) -> Optional[dict]:
        b = self._get_config(MOD_AMBIENT_LEVEL)
        if b is None or len(b) < 5 or b[2] != 0:
            return None
        level = struct.unpack_from("<h", b, 3)[0]
        return {"level": level, "raw": b}

    def set_ambient_level(self, level: int) -> Optional[bytes]:
        payload = struct.pack("<BBh", 0x00, 0x1E, level)
        return self.tx.request(OP_SET_ANC, payload)

    # --- 2. Battery ---
    def get_battery(self) -> Optional[dict]:
        b = self.tx.request(OP_GET_BATTERY, b"\x00", want=INDICATION)
        if b is None or len(b) < 3 or b[0] != 0 or b[2] > 100:
            return None
        return {"percent": b[2], "raw": b}

    # --- 3. Equalizer (Presets + 10-Band Custom PEQ Write) ---
    def get_eq_preset(self) -> Optional[dict]:
        b = self._get_config(MOD_PEQ_GROUP)
        if b is None or len(b) < 4 or b[2] != 0:
            return None
        idx = b[3]
        self._active_eq_slot = idx
        return {"index": idx, "name": EQ_NAMES.get(idx, f"preset #{idx}"), "raw": b}

    def set_eq_preset(self, index: int) -> Optional[bytes]:
        payload = struct.pack("<HB", MOD_PEQ_GROUP, index & 0xFF)
        rep = self.tx.request(OP_SET_CONFIG, payload)
        if rep is not None:
            self._active_eq_slot = index & 0xFF
        return rep

    def write_nvkey(self, nvkey_id: int, data: bytes) -> Optional[bytes]:
        """Write an NVKey via RACE_NVKEY_WRITEFULLKEY (0x0A01)."""
        payload = struct.pack("<H", nvkey_id & 0xFFFF) + data
        return self.tx.request(OP_NVKEY_WRITE, payload, timeout=2.0)

    def detect_peq_layout(self) -> dict[str, Any]:
        """Detect AB1568_V3/AB158x (0xE4xx + offset 0) vs legacy AB155x (0xF2xx) PEQ NVKey layout."""
        if self._peq_layout is not None:
            return dict(self._peq_layout)
        e401 = self.read_nvkey(NVKEY_PEQ_V3_AUDIO_PATH, max_len=64)
        chip_raw = self.read_nvkey(0x1002, max_len=64) if (not e401 or len(e401) < 6) else None
        nvdm_raw = self.read_nvkey(0x1001, max_len=16) if chip_raw is not None else None
        chip_name = chip_raw.decode("ascii", errors="ignore").strip("\x00") if chip_raw else ""
        nvdm_ver = struct.unpack_from("<I", nvdm_raw, 0)[0] if (nvdm_raw and len(nvdm_raw) >= 4) else 0
        is_v3 = bool(e401 and len(e401) >= 6) or (
            nvdm_ver >= 2 and any(k in chip_name.upper() for k in ("AB1565", "AB1568", "AB158"))
        )
        if is_v3:
            layout = {
                "is_v3": True,
                "audio_path": NVKEY_PEQ_V3_AUDIO_PATH,
                "subset_base": NVKEY_PEQ_V3_SUBSET_BASE,
                "coef_custom_base": NVKEY_PEQ_V3_COEF_CUSTOM_BASE,
                "rt_lead": 0x01,
            }
        else:
            layout = {
                "is_v3": False,
                "audio_path": NVKEY_PEQ_AUDIO_PATH,
                "subset_base": NVKEY_PEQ_SUBSET_BASE,
                "coef_custom_base": NVKEY_PEQ_COEF_CUSTOM_BASE,
                "rt_lead": 0x00,
            }
        self._peq_layout = layout
        return dict(layout)

    def peq_nvkeys(self, slot: int = PEQ_APP_SLOT) -> dict[str, Any]:
        """Resolve exact NVKey addresses for the active chip architecture and slot."""
        layout = self.detect_peq_layout()
        # AirohaPEQControl1568 always stores the active App PEQ at peqNvOffset=0 (0xEF00 / 0xE42C)
        # even while active PEQ group index (0x0900 / 0x0901) is slot 3.
        nv_offset = 0 if (layout["is_v3"] or slot == 0) else int(slot)
        return {
            "is_v3": layout["is_v3"],
            "nv_offset": nv_offset,
            "audio_path": layout["audio_path"],
            "subset_base": layout["subset_base"],
            "ui": NVKEY_PEQ_UI_BASE + nv_offset,
            "ext": NVKEY_PEQ_UI_EXT_BASE + nv_offset,
            "peak": NVKEY_PEQ_UI_PEAK_BASE + nv_offset,
            "coef": layout["coef_custom_base"] + nv_offset,
            "rt_lead": layout["rt_lead"],
        }

    def _find_peq_subset_nvkey(self) -> tuple[int, Optional[bytes]]:
        layout = self.detect_peq_layout()
        audio_path_key = layout["audio_path"]
        subset_nvkey = layout["subset_base"]
        audio_path = self.read_nvkey(audio_path_key)
        if audio_path and len(audio_path) >= 6:
            count = struct.unpack_from("<H", audio_path, 0)[0]
            for i in range(count):
                off = 2 + i * 4
                if off + 4 <= len(audio_path):
                    path_id, target_key = struct.unpack_from("<HH", audio_path, off)
                    if path_id == 0:
                        subset_nvkey = target_key
                        break
        return subset_nvkey, self.read_nvkey(subset_nvkey)

    def _ensure_subset_coef_nvkey(self, coef_nvkey: int) -> None:
        if coef_nvkey in self._ensured_subset_coefs:
            return
        subset_nvkey, subset_raw = self._find_peq_subset_nvkey()
        if not subset_raw or len(subset_raw) < 2:
            return
        records = parse_peq_subset_records(subset_raw)
        if not records:
            return
        target_le = struct.pack("<H", coef_nvkey & 0xFFFF)
        for rec in records:
            num_items = struct.unpack_from("<H", rec, 0)[0]
            for j in range(num_items):
                off = 2 + j * 4
                if off + 4 <= len(rec) and rec[off + 2 : off + 4] == target_le:
                    self._ensured_subset_coefs.add(coef_nvkey)
                    return
        new_entry = b"\x01\x00\x00\x00" + target_le
        updated = struct.pack("<H", len(records) + 1) + b"".join(records) + new_entry
        if self.write_nvkey(subset_nvkey, updated) is not None:
            self._ensured_subset_coefs.add(coef_nvkey)

    def set_eq_custom(
        self,
        bands: list[dict[str, Any]],
        preset_name: str = "custom",
        category_id: int = 104,
        payload_id: int = 104,
        slot: int = PEQ_APP_SLOT,
        save: bool = True,
        activate: bool = True,
    ) -> dict[str, Any]:
        """Compute biquad coefficients, push realtime 0x0E03 update, and persist to NVKeys."""
        norm_bands = normalize_eq_bands(bands)
        keys = self.peq_nvkeys(slot)
        lead = int(keys["rt_lead"])
        rt_payload, coef_payload, peak_db = synthesize_peq_payloads(
            norm_bands, master_gain_db=0.0, realtime_lead=lead
        )
        ui_bytes = build_peq_ui_data(norm_bands)
        ext_bytes = build_peq_ui_ext_data(
            category_id=category_id,
            payload_id=payload_id,
            sample_rate=48000,
            band_count=len(norm_bands),
            master_gain_db=0.0,
        )
        ui_nvkey = keys["ui"]
        ext_nvkey = keys["ext"]
        peak_nvkey = keys["peak"]
        coef_nvkey = keys["coef"]

        was_slot_active = False
        if activate:
            if self._active_eq_slot is None:
                self.get_eq_preset()
            was_slot_active = self._active_eq_slot == slot
            if not was_slot_active:
                self.set_eq_preset(slot)

        rt_rep = self.tx.request(OP_DSP_REALTIME_PEQ, rt_payload, timeout=2.0)
        if rt_rep is None or len(rt_rep) < 1 or rt_rep[0] != 0:
            alt_lead = 0 if lead != 0 else 1
            alt_rep = self.tx.request(OP_DSP_REALTIME_PEQ, bytes([alt_lead]) + coef_payload, timeout=2.0)
            if alt_rep and len(alt_rep) >= 1 and alt_rep[0] == 0:
                rt_rep = alt_rep
                if self._peq_layout is not None:
                    self._peq_layout["rt_lead"] = alt_lead

        save_reps: dict[str, Optional[bytes]] = {}
        if save:
            save_reps["ui"] = self.write_nvkey(ui_nvkey, ui_bytes)
            save_reps["ext"] = self.write_nvkey(ext_nvkey, ext_bytes)
            save_reps["peak"] = self.write_nvkey(peak_nvkey, struct.pack("<i", int(round(peak_db * 100.0))))
            save_reps["coef"] = self.write_nvkey(coef_nvkey, coef_payload)
            self._ensure_subset_coef_nvkey(coef_nvkey)
            save_reps["hostaudio"] = self.tx.request(
                OP_HOSTAUDIO_PEQ_SAVE_STATUS,
                b"\x00" + struct.pack("<H", coef_nvkey & 0xFFFF),
                timeout=2.0,
            )
            if activate:
                save_reps["activate"] = self.set_eq_preset(slot)

        rt_ok = bool(rt_rep and len(rt_rep) >= 1 and rt_rep[0] == 0)
        coef_ok = bool(save_reps.get("coef") and save_reps["coef"][0] == 0) if save else True
        ha_ok = bool(save_reps.get("hostaudio") and save_reps["hostaudio"][0] == 0) if save else True

        return {
            "ok": (rt_ok or not activate) and (not save or (coef_ok and ha_ok)),
            "slot": slot,
            "preset": preset_name,
            "peak_db": round(peak_db, 2),
            "ui_nvkey": f"0x{ui_nvkey:04X}",
            "coef_nvkey": f"0x{coef_nvkey:04X}",
            "bands": norm_bands,
            "rt_reply": rt_rep,
            "save_replies": save_reps,
        }

    def set_eq_preset_profile(self, preset: str, save: bool = True) -> dict[str, Any]:
        """Apply Off, Slot 1, or one of the 6 official JBL presets via slot 3."""
        key = normalize_eq_preset_name(preset)
        if key == "off" or key == "0":
            rep = self.set_eq_preset(0)
            return {
                "ok": rep is not None,
                "slot": 0,
                "preset": "off",
                "bands": normalize_eq_bands(gains=[0.0] * 10),
                "reply": rep,
            }
        if key in ("slot1", "1"):
            rep = self.set_eq_preset(1)
            return {"ok": rep is not None, "slot": 1, "preset": "slot1", "reply": rep}
        if key in OFFICIAL_EQ_PRESETS:
            spec = OFFICIAL_EQ_PRESETS[key]
            bands = normalize_eq_bands(freqs=spec["freqs"], gains=spec["gains"], qs=spec["q"])
            return self.set_eq_custom(
                bands,
                preset_name=key,
                category_id=int(spec["category"]),
                payload_id=int(spec["payload_id"]),
                slot=PEQ_APP_SLOT,
                save=save,
                activate=True,
            )
        raise ValueError(f"Unknown EQ preset: {preset}")

    # --- 4. VoiceAware (Sidetone) ---
    def get_voiceaware(self) -> Optional[dict]:
        st = self._get_common(CFG_SIDETONE_ONOFF)
        lv = self._get_common(CFG_SIDETONE_LEVEL)
        if st is None and lv is None:
            return None
        enabled = bool(st[3]) if (st and len(st) >= 4 and st[0] == 0) else None
        level = struct.unpack_from("<H", lv, 3)[0] if (lv and len(lv) >= 5 and lv[0] == 0) else None
        level_name = VOICEAWARE_NAMES.get(level, str(level)) if level is not None else None
        return {"enabled": enabled, "level": level, "level_name": level_name, "raw_status": st, "raw_level": lv}

    def set_voiceaware(self, enabled: bool, level: Optional[int] = None) -> dict:
        r_status = self.tx.request(
            OP_SET_COMMON_CFG, struct.pack("<HB", CFG_SIDETONE_ONOFF, 1 if enabled else 0)
        )
        r_level = None
        if level is not None:
            r_level = self.tx.request(
                OP_SET_COMMON_CFG, struct.pack("<HH", CFG_SIDETONE_LEVEL, level & 0xFFFF)
            )
        return {"status_reply": r_status, "level_reply": r_level}

    # --- 5. Smart Audio & Video (Smart Switch) ---
    def get_smart_av(self) -> Optional[dict]:
        b = self.tx.request(OP_SMART_SWITCH, struct.pack("<H", 0x00A9))
        if b is None or len(b) < 15 or b[0] != 0:
            return {"raw": b} if b is not None else None
        data = b[1:]
        aac, sbc = struct.unpack_from("<HH", data, 2)
        lat1, lat2 = struct.unpack_from("<II", data, 6)
        tup = (aac, sbc, lat1, lat2)
        mode = SMART_AV_BY_TUPLE.get(tup, "custom")
        return {"mode": mode, "aac": aac, "sbc": sbc, "latency": lat1, "latency2": lat2, "raw": b}

    def set_smart_av(self, aac: int, sbc: int, latency: int, latency2: int) -> Optional[bytes]:
        payload = struct.pack("<HHHII", 0x00A8, aac, sbc, latency, latency2)
        return self.tx.request(OP_SMART_SWITCH, payload)

    def set_smart_av_mode(self, mode: str) -> Optional[bytes]:
        return self.set_smart_av(*SMART_AV_PRESETS[mode])

    # --- 6. Left / Right Sound Balance ---
    def get_lr_balance(self) -> Optional[dict]:
        b = self.tx.request(OP_GET_LR_BALANCE, b"")
        if b is None or len(b) < 3 or b[0] != 0:
            return None
        return {"enabled": bool(b[1]), "level": b[2], "offset": b[2] - BALANCE_CENTER, "raw": b}

    def set_lr_balance(self, enabled: bool, level: int = BALANCE_CENTER) -> Optional[bytes]:
        clamped = max(BALANCE_MIN, min(BALANCE_MAX, level))
        payload = struct.pack("<BB", 1 if enabled else 0, clamped)
        return self.tx.request(OP_SET_LR_BALANCE, payload)

    # --- 7. Voice Assistant (Multi-AI NVKey 0xF2EA) ---
    def get_voice_assistant(self) -> Optional[dict]:
        b = self.tx.request(OP_NVKEY_READ, struct.pack("<HH", NVKEY_VA_INDEX, 100))
        if b is None or len(b) < 2:
            return None
        nv_len = struct.unpack_from("<H", b, 0)[0]
        if nv_len >= 1 and len(b) >= 3:
            idx = b[2]
            return {"index": idx, "name": AI_NAMES.get(idx, f"unknown (0x{idx:02x})"), "raw": b}
        return {"index": None, "name": "unset", "raw": b}

    def set_voice_assistant(self, index: int) -> Optional[bytes]:
        payload = struct.pack("<HB", NVKEY_VA_INDEX, index & 0xFF)
        return self.tx.request(OP_NVKEY_WRITE, payload)

    # --- 8. Voice Prompts ---
    def get_voice_prompts(self) -> Optional[dict]:
        idx_reply = self._get_common(CFG_VP_LANG_INDEX)
        if idx_reply is None or len(idx_reply) < 4 or idx_reply[0] != 0:
            return None
        lang_idx = idx_reply[3]
        mode = "tone" if lang_idx == 0xFF else f"voice (lang index {lang_idx})"
        return {"mode": mode, "lang_index": lang_idx, "raw": idx_reply}

    def set_voice_prompts(self, mode: str) -> Optional[bytes]:
        if mode == "off":
            return self.tx.request(OP_SET_CONFIG, struct.pack("<HB", MOD_VP_ONOFF, 0))
        if mode == "tone":
            return self.tx.request(OP_SET_COMMON_CFG, struct.pack("<HB", CFG_VP_LANG_INDEX, 0xFF))
        if mode == "voice":
            return self.tx.request(OP_SET_COMMON_CFG, struct.pack("<HB", CFG_VP_LANG_INDEX, 0x00))
        raise ValueError(f"Unsupported voice-prompts mode: {mode}")

    # --- 9. LE Audio (GetSetFeatureCmd over 0x0093) ---
    def get_le_audio(self) -> Optional[dict]:
        b = self.tx.request(OP_WRITE_HM_CMD, build_hm_feature_get(HM_FEATURE_LE_AUDIO))
        if b is None:
            return None
        enabled = None
        pos = b.find(b"\xaa\xb1")
        if pos >= 0 and len(b) >= pos + 7:
            enabled = bool(b[pos + 6])
        return {"enabled": enabled, "raw": b}

    def set_le_audio(self, enabled: bool) -> Optional[bytes]:
        return self.tx.request(OP_WRITE_HM_CMD, build_hm_feature_set(HM_FEATURE_LE_AUDIO, enabled))

    # --- 10. Max Volume Limiter (Safe Sound) ---
    def get_max_volume(self) -> Optional[dict]:
        b = self.tx.request(OP_GET_SAFE_SOUND, b"")
        if b is None or len(b) < 2 or b[0] != 0:
            return None
        return {"enabled": bool(b[1]), "mode": b[1], "raw": b}

    def set_max_volume(self, enabled: bool) -> Optional[bytes]:
        return self.tx.request(OP_SET_SAFE_SOUND, bytes([1 if enabled else 0]))

    # --- 11. Auto Power Off ---
    def get_auto_off(self) -> Optional[dict]:
        b = self._get_common(CFG_AUTO_POWER_OFF)
        if b is None or len(b) < 7 or b[0] != 0:
            return None
        enabled, seconds = struct.unpack_from("<HH", b, 3)
        return {"enabled": bool(enabled), "seconds": seconds, "minutes": seconds // 60, "raw": b}

    def set_auto_off(self, enabled: bool, minutes: int = 30) -> Optional[bytes]:
        mins = max(0, min(1080, int(minutes)))
        seconds = mins * 60
        payload = struct.pack("<HHH", CFG_AUTO_POWER_OFF, 1 if enabled else 0, seconds)
        return self.tx.request(OP_SET_COMMON_CFG, payload)

    # --- 12. Device Info (Color / Serial) ---
    def get_device_color(self) -> Optional[dict]:
        b = self.tx.request(OP_DEVICE_COLOR, b"", want=INDICATION)
        if b is None or len(b) < 2 or b[0] != 0:
            return None
        return {"color_id": b[1], "raw": b}

    def get_serial_number(self) -> Optional[dict]:
        b = self.tx.request(OP_GET_SERIAL, struct.pack("<HH", NVKEY_SERIAL, 0x03E8))
        if b is None:
            return None
        return parse_serial_payload(b)

    # --- 13. Power Management & Locator ---
    def find_me(self, enable: bool = True, blink: bool = True, ring: bool = True, target: int = 0x01) -> dict[str, Any]:
        """Trigger native Airoha RACE FindMe (0x2C01) if supported by firmware."""
        payload = bytes([
            1 if (enable and blink) else 0,
            1 if (enable and ring) else 0,
            target & 0xFF,
        ])
        rep = self.tx.request(OP_FIND_ME, payload, timeout=1.2)
        supported = bool(rep and len(rep) >= 1 and rep[0] == 0)
        return {"ok": supported, "supported": supported, "reply": rep}

    def shut_down(self) -> dict[str, Any]:
        """Power off the headset immediately (RACE 0x1101 payload 18 00)."""
        payload = struct.pack("<H", KEY_POWER_OFF)
        try:
            rep = self.tx.request(OP_MMI_KEY_EVENT, payload, timeout=1.5)
        except ConnectionError:
            return {"ok": True, "reply": None, "disconnected": True}
        ok = rep is None or len(rep) == 0 or rep[0] == 0
        return {"ok": ok, "reply": rep, "disconnected": False}

    def read_nvkey(self, nvkey_id: int, max_len: int = 1000) -> Optional[bytes]:
        """Read a raw NVKey via RACE_NVKEY_READFULLKEY (0x0A00)."""
        b = self.tx.request(OP_NVKEY_READ, struct.pack("<HH", nvkey_id & 0xFFFF, max_len))
        if b is None or len(b) < 2:
            return None
        nv_len = struct.unpack_from("<H", b, 0)[0]
        return b[2 : 2 + nv_len]

    def get_eq_curve(self, slot: Optional[int] = None) -> dict[str, Any]:
        """Read active slot or specified slot's 10-band UI curve from chip-appropriate NVKey."""
        active = self.get_eq_preset()
        target_slot = slot if slot is not None else (active["index"] if active else 0)
        keys = self.peq_nvkeys(target_slot if target_slot > 0 else PEQ_APP_SLOT)
        if target_slot == 0:
            return {
                "ok": True,
                "index": 0,
                "preset": "off",
                "nvkey": f"0x{keys['ui']:04X}",
                "coef_nvkey": f"0x{keys['coef']:04X}",
                "has_data": True,
                "bypassed": True,
                "bands": normalize_eq_bands(gains=[0.0] * 10),
            }
        raw = self.read_nvkey(keys["ui"])
        parsed = parse_peq_ui_data(raw) if raw else None
        bands = parsed["bands"][:10] if (parsed and parsed.get("bands")) else []
        preset_name = identify_eq_preset(bands, target_slot)
        return {
            "ok": True,
            "index": target_slot,
            "preset": preset_name,
            "nvkey": f"0x{keys['ui']:04X}",
            "coef_nvkey": f"0x{keys['coef']:04X}",
            "has_data": bool(bands),
            "bypassed": False,
            "bands": bands,
        }

    def dump_peq_state(self) -> dict:
        """Read-only dump of active EQ slot, A2DP PEQ subset table, coef NVKey, and UI bands."""
        active = self.get_eq_preset()
        slot_idx = active["index"] if active else PEQ_APP_SLOT
        keys = self.peq_nvkeys(slot_idx if slot_idx > 0 else PEQ_APP_SLOT)
        subset_nvkey, subset_raw = self._find_peq_subset_nvkey()
        audio_path = self.read_nvkey(keys["audio_path"])
        ui_nvkey = keys["ui"]
        ui_raw = self.read_nvkey(ui_nvkey)
        ui_parsed = parse_peq_ui_data(ui_raw) if ui_raw else None
        coef_nvkey = keys["coef"]
        coef_raw = self.read_nvkey(coef_nvkey) if slot_idx >= 1 else None
        return {
            "active": active,
            "audio_path_nvkey": f"0x{keys['audio_path']:04X}",
            "audio_path_raw": audio_path.hex(" ") if audio_path else None,
            "subset_nvkey": f"0x{subset_nvkey:04X}",
            "subset_raw": subset_raw.hex(" ") if subset_raw else None,
            "ui_nvkey": f"0x{ui_nvkey:04X}",
            "ui_raw": ui_raw.hex(" ") if ui_raw else None,
            "ui_parsed": ui_parsed,
            "coef_nvkey": f"0x{coef_nvkey:04X}",
            "coef_len": len(coef_raw) if coef_raw else 0,
        }


def find_address() -> str:
    try:
        out = subprocess.run(
            ["bluetoothctl", "devices"], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.TimeoutExpired) as err:
        sys.exit(f"bluetoothctl failed ({err}). Pass --address.")
    found = re.findall(r"^Device ([0-9A-F:]{17}) .*Tune ?770NC", out, re.M | re.I)
    if len(found) != 1:
        sys.exit(f"Found {len(found)} Tune 770NC devices. Pass --address.")
    return found[0]


def _fmt_raw(raw: Optional[bytes]) -> str:
    return f"   [{raw.hex(' ')}]" if raw else ""


def cmd_status(dev: JBL770NC) -> None:
    def show(label: str, text: Optional[str], raw: Optional[bytes] = None) -> None:
        if text is None:
            print(f"{label:20} no reply")
        else:
            print(f"{label:20} {text}{_fmt_raw(raw)}")

    r = dev.get_anc_mode()
    show("Noise mode", r["mode"] if r else None, r["raw"] if r else None)

    r = dev.get_ambient_level()
    show("Ambient level", str(r["level"]) if r else None, r["raw"] if r else None)

    r = dev.get_battery()
    show("Battery", f"{r['percent']}%" if r else None, r["raw"] if r else None)

    r = dev.get_eq_preset()
    show("Equalizer", f"{r['name']} (idx {r['index']})" if r else None, r["raw"] if r else None)

    r = dev.get_voiceaware()
    if r:
        st = "on" if r["enabled"] else ("off" if r["enabled"] is False else "?")
        show("VoiceAware", f"{st}, {r['level_name']} ({r['level']})", r["raw_level"] or r["raw_status"])
    else:
        show("VoiceAware", None)

    r = dev.get_smart_av()
    if r and "aac" in r:
        show(
            "Smart Audio/Video",
            f"{r['mode']} (aac={r['aac']} sbc={r['sbc']} lat={r['latency']}/{r['latency2']})",
            r["raw"],
        )
    elif r:
        show("Smart Audio/Video", "raw reply", r["raw"])
    else:
        show("Smart Audio/Video", None)

    r = dev.get_lr_balance()
    if r:
        st = "on" if r["enabled"] else "off"
        show("L/R balance", f"{st}, offset {r['offset']:+d} (level={r['level']})", r["raw"])
    else:
        show("L/R balance", None)

    r = dev.get_voice_assistant()
    show("Voice Assistant", r["name"] if r else None, r["raw"] if r else None)

    r = dev.get_voice_prompts()
    show("Voice Prompts", r["mode"] if r else None, r["raw"] if r else None)

    r = dev.get_le_audio()
    if r:
        st = "on" if r["enabled"] else ("off" if r["enabled"] is False else "raw reply")
        show("LE Audio", st, r["raw"])
    else:
        show("LE Audio", None)

    r = dev.get_max_volume()
    show("Max Volume Limit", ("on" if r["enabled"] else "off") if r else None, r["raw"] if r else None)

    r = dev.get_auto_off()
    if r:
        st = "on" if r["enabled"] else "off"
        show("Auto Power Off", f"{st}, {r['minutes']} min ({r['seconds']}s)", r["raw"])
    else:
        show("Auto Power Off", None)

    r = dev.get_device_color()
    show("Device Color ID", str(r["color_id"]) if r else None, r["raw"] if r else None)

    r = dev.get_serial_number()
    if r:
        ver = f" (hw {r['hw_version']})" if r.get("hw_version") else ""
        show("Serial Number", f"{r['serial']}{ver}", r["raw"])
    else:
        show("Serial Number", None)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Control a JBL Tune 770NC on Linux.")
    p.add_argument("--address", help="Bluetooth MAC address (auto-detected if omitted)")
    p.add_argument("--raw", action="store_true", help="Print every TX/RX RACE frame")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Read all supported headset states")

    s = sub.add_parser("anc", help="Set noise control mode")
    s.add_argument("mode", choices=sorted(ANC_WRITES))

    s = sub.add_parser("ambient-level", help="Set ANC/Ambient level (signed int16)")
    s.add_argument("level", type=int)

    sub.add_parser("eq-dump", help="Read-only dump of active PEQ NVKeys and 10-band curve")

    s = sub.add_parser("eq", help="Apply EQ preset (off, studio, bass, club, extreme_bass, vocal, jazz, or index)")
    s.add_argument("preset", help="Preset name (off, studio, bass, club, extreme_bass, vocal, jazz) or slot index (0, 1, 3)")
    s.add_argument("--no-save", action="store_true", help="Send realtime 0x0E03 update only without NVKey persistence")

    s = sub.add_parser("eq-custom", help="Write custom 10-band EQ curve via 0x0E03 + NVKey slot 3")
    s.add_argument("--gains", required=True, help="10 comma-separated dB gains (-6..+6)")
    s.add_argument("--freqs", default=None, help="Optional 10 comma-separated Hz frequencies")
    s.add_argument("--q", default=None, help="Optional 10 comma-separated Q values (default 1.0)")
    s.add_argument("--no-save", action="store_true", help="Send realtime 0x0E03 update only")

    s = sub.add_parser("voiceaware", help="Set VoiceAware (sidetone) on/off and level")
    s.add_argument("state", choices=["on", "off"])
    s.add_argument("--level", default=None, help="low, mid, high, or integer (1-3)")

    s = sub.add_parser("smart-av", help="Set Smart Audio/Video mode (audio, video, or raw 4 ints)")
    s.add_argument("mode", help="audio, video, or aac integer when passing 4 raw values")
    s.add_argument("extra", nargs="*", type=int, help="Optional: sbc latency latency2")

    s = sub.add_parser("balance", help="Set L/R sound balance")
    s.add_argument("state", choices=["on", "off"])
    s.add_argument("--offset", type=int, default=None, help="-10..+10 (0 = center)")
    s.add_argument("--level", type=int, default=None, help="Raw 90..110 (100 = center)")

    s = sub.add_parser("assistant", help="Set Voice Assistant")
    s.add_argument("mode", choices=sorted(AI_MODES))

    s = sub.add_parser("voice-prompts", help="Set Voice Prompts mode")
    s.add_argument("mode", choices=["off", "tone", "voice"])

    s = sub.add_parser("le-audio", help="Toggle LE Audio (NOTE: headset may reboot/reconnect)")
    s.add_argument("state", choices=["on", "off"])

    s = sub.add_parser("max-volume", help="Toggle Max Volume Limiter (Safe Sound)")
    s.add_argument("state", choices=["on", "off"])

    s = sub.add_parser("auto-off", help="Set Auto Power Off timer")
    s.add_argument("state", choices=["on", "off"])
    s.add_argument("--minutes", type=int, default=30, help="Timeout in minutes (e.g. 30, 60, 120)")

    sub.add_parser("shutdown", help="Power off the connected headset via RACE 0x1101 (0x0018)")

    s = sub.add_parser("find-me", help="Trigger native Airoha RACE FindMe (0x2C01) if supported")
    s.add_argument("state", nargs="?", default="on", choices=["on", "off"])

    s = sub.add_parser("raw-cmd", help="Send a raw RACE opcode + hex payload")
    s.add_argument("opcode", help="Hex opcode, e.g. 0x0901")
    s.add_argument("payload", nargs="?", default="", help="Hex payload bytes, e.g. '05 00'")
    return p


def main() -> None:
    args = build_parser().parse_args()
    address = args.address or find_address()
    with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM) as sock:
        sock.settimeout(10)
        try:
            sock.connect((address, CHANNEL))
            sock.settimeout(0.2)
            dev = JBL770NC(RaceTransport(sock, raw=args.raw))

            if args.cmd == "status":
                cmd_status(dev)
            elif args.cmd == "anc":
                res = dev.set_anc_mode(args.mode)
                print("Command reply:", "none" if res["reply"] is None else res["reply"].hex(" "))
                print("Headset reports:", res["after"]["mode"] if res["after"] else "unconfirmed")
                if not res["ok"]:
                    sys.exit(f"Mode did not change to {args.mode}.")
            elif args.cmd == "ambient-level":
                rep = dev.set_ambient_level(args.level)
                print("Reply:", "none" if rep is None else rep.hex(" "))
            elif args.cmd == "eq-dump":
                d = dev.dump_peq_state()
                print("Active EQ:     ", d["active"])
                print("Audio path:    ", d["audio_path_nvkey"], "->", d["audio_path_raw"])
                print("PEQ subset:    ", d["subset_nvkey"], "->", d["subset_raw"])
                print("UI data NVKey: ", d["ui_nvkey"], "len =", len(bytes.fromhex(d["ui_raw"])) if d["ui_raw"] else 0)
                print("Coef NVKey:    ", d["coef_nvkey"], "len =", d["coef_len"])
                if d["ui_parsed"]:
                    for i, b in enumerate(d["ui_parsed"]["bands"]):
                        print(f"  Band {i:2d}: en={int(b['enable'])} type={b['type']} freq={b['freq']:7.1f}Hz gain={b['gain']:+5.2f}dB bw={b['bw']:7.2f} Q={b['q']:.2f}")
                elif d["ui_raw"]:
                    print("  UI raw:", d["ui_raw"])
            elif args.cmd == "eq":
                key = normalize_eq_preset_name(args.preset)
                if key in OFFICIAL_EQ_PRESETS or key in ("off", "slot1", "0", "1"):
                    res = dev.set_eq_preset_profile(key, save=not args.no_save)
                    print("Applied preset:", res["preset"], f"(slot {res['slot']})")
                else:
                    idx = int(args.preset)
                    rep = dev.set_eq_preset(idx)
                    print("Reply:", "none" if rep is None else rep.hex(" "))
                time.sleep(0.15)
                print("Readback:", dev.get_eq_preset())
            elif args.cmd == "eq-custom":
                gains = [float(x) for x in args.gains.split(",")]
                freqs = [float(x) for x in args.freqs.split(",")] if args.freqs else None
                qs = [float(x) for x in args.q.split(",")] if args.q else None
                bands = normalize_eq_bands(freqs=freqs, gains=gains, qs=qs)
                res = dev.set_eq_custom(bands, preset_name="custom", save=not args.no_save)
                print(f"Applied custom 10-band EQ (slot {res['slot']}, peak {res['peak_db']:+.2f} dB)")
                time.sleep(0.15)
                print("Readback:", dev.get_eq_preset())
            elif args.cmd == "voiceaware":
                lvl = None
                if args.level is not None:
                    lvl = VOICEAWARE_LEVELS[args.level] if args.level in VOICEAWARE_LEVELS else int(args.level)
                res = dev.set_voiceaware(args.state == "on", lvl)
                print("Reply:", {k: (v.hex(" ") if v else None) for k, v in res.items()})
                print("Readback:", dev.get_voiceaware())
            elif args.cmd == "smart-av":
                if args.mode in SMART_AV_PRESETS and not args.extra:
                    rep = dev.set_smart_av_mode(args.mode)
                elif len(args.extra) == 3:
                    rep = dev.set_smart_av(int(args.mode), *args.extra)
                else:
                    sys.exit("Use 'smart-av audio|video' or 'smart-av <aac> <sbc> <lat1> <lat2>'.")
                print("Reply:", "none" if rep is None else rep.hex(" "))
                print("Readback:", dev.get_smart_av())
            elif args.cmd == "balance":
                if args.offset is not None:
                    level = BALANCE_CENTER + args.offset
                elif args.level is not None:
                    level = args.level
                else:
                    level = BALANCE_CENTER
                rep = dev.set_lr_balance(args.state == "on", level)
                print("Reply:", "none" if rep is None else rep.hex(" "))
                print("Readback:", dev.get_lr_balance())
            elif args.cmd == "assistant":
                rep = dev.set_voice_assistant(AI_MODES[args.mode])
                print("Reply:", "none" if rep is None else rep.hex(" "))
                print("Readback:", dev.get_voice_assistant())
            elif args.cmd == "voice-prompts":
                rep = dev.set_voice_prompts(args.mode)
                print("Reply:", "none" if rep is None else rep.hex(" "))
                print("Readback:", dev.get_voice_prompts())
            elif args.cmd == "le-audio":
                rep = dev.set_le_audio(args.state == "on")
                print("Reply:", "none" if rep is None else rep.hex(" "))
                print("Note: toggling LE Audio may cause the headset to reboot/reconnect.")
            elif args.cmd == "max-volume":
                rep = dev.set_max_volume(args.state == "on")
                print("Reply:", "none" if rep is None else rep.hex(" "))
                print("Readback:", dev.get_max_volume())
            elif args.cmd == "auto-off":
                rep = dev.set_auto_off(args.state == "on", args.minutes)
                print("Reply:", "none" if rep is None else rep.hex(" "))
                print("Readback:", dev.get_auto_off())
            elif args.cmd == "shutdown":
                res = dev.shut_down()
                print("Shutdown sent:", "ok" if res["ok"] else "unconfirmed")
            elif args.cmd == "find-me":
                res = dev.find_me(enable=(args.state == "on"))
                print("FindMe RACE:", "supported (ok)" if res["supported"] else f"unsupported/rejected ({res['reply'].hex(' ') if res['reply'] else 'none'})")
            elif args.cmd == "raw-cmd":
                op = int(args.opcode, 16)
                pl = bytes.fromhex(args.payload)
                rep = dev.tx.request(op, pl, want=None)
                print("Reply:", "none" if rep is None else rep.hex(" "))
        except OSError as err:
            sys.exit(
                f"Bluetooth error with {address}: {err}\n"
                "Check that the headphones are powered on and connected to this PC."
            )


if __name__ == "__main__":
    main()