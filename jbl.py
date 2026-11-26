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
import re
import socket
import struct
import subprocess
import sys
import time
from typing import Callable, Optional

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
OP_NVKEY_READ = 0x0A00        # resp 0x5B (nvkey u16 + len u16)
OP_NVKEY_WRITE = 0x0A01       # resp 0x5B (nvkey u16 + data)
OP_GET_SERIAL = 0x0A0C        # resp 0x5B (nvkey 0xF303 + len 0x03E8)
OP_GET_BATTERY = 0x0CD6       # resp 0x5D
OP_SET_ANC = 0x0E06           # resp 0x5B
OP_SMART_SWITCH = 0x1101      # resp 0x5B (0x00A9 get, 0x00A8 set)
OP_GET_FW_VERSION = 0x1C07    # resp 0x5D (payload: 01 ff)
OP_SET_COMMON_CFG = 0x2C82    # resp 0x5B (config_type u16 + value)
OP_GET_COMMON_CFG = 0x2C83    # resp 0x5B (config_type u16)

# 0x0900 / 0x0901 module IDs
MOD_PEQ_GROUP = 0x0000
MOD_VP_ONOFF = 0x0001
MOD_ANC_MODE = 0x0005
MOD_AMBIENT_LEVEL = 0x0007

# 0x2C82 / 0x2C83 common config types
CFG_AUTO_POWER_OFF = 0x0001
CFG_SIDETONE_LEVEL = 0x0006
CFG_SIDETONE_ONOFF = 0x0007
CFG_VP_LANG_INDEX = 0x0009

# NVKeys
NVKEY_VA_INDEX = 0xF2EA       # Voice Assistant index
NVKEY_SERIAL = 0xF303
NVKEY_PEQ_AUDIO_PATH = 0xF233   # maps audio path (0=A2DP) -> PEQ subset NVKey
NVKEY_PEQ_SUBSET_BASE = 0xF234  # lists active PEQ slots & their coef NVKeys
NVKEY_PEQ_UI_BASE = 0xEF00      # + slot index -> 10-band UI curve data

# 1. Noise control mappings (100% hardware-verified on Tune 770NC)
ANC_MODES = {
    0x00: "off",
    0x01: "on (noise cancelling)",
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

# 4. EQ presets (Tune 770NC: idx 3 = Studio verified; remaining indices can be updated after mapping)
EQ_PRESETS = {
    "off": 0,
    "studio": 3,
}
EQ_NAMES = {v: k for k, v in EQ_PRESETS.items()}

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


class RaceTransport:
    """Low-level RFCOMM RACE frame transport."""

    def __init__(self, sock: socket.socket, raw: bool = False):
        self.sock = sock
        self.raw = raw
        self.buf = b""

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
        return found


class JBL770NC:
    """High-level controller for JBL Tune 770NC features."""

    def __init__(self, transport: RaceTransport):
        self.tx = transport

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

    def set_anc_mode(self, mode: str) -> dict:
        reply = self.tx.request(OP_SET_ANC, ANC_WRITES[mode])
        time.sleep(0.4)
        after = self.get_anc_mode()
        expected = ANC_EXPECTED[mode]
        if mode == "talkthru" and (after is None or after["code"] not in expected):
            # Fallback for firmware variants that expose TalkThru on filter 0x09.
            reply = self.tx.request(OP_SET_ANC, bytes.fromhex("00 0a 09"))
            time.sleep(0.4)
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

    # --- 3. Equalizer (Presets) ---
    def get_eq_preset(self) -> Optional[dict]:
        b = self._get_config(MOD_PEQ_GROUP)
        if b is None or len(b) < 4 or b[2] != 0:
            return None
        idx = b[3]
        return {"index": idx, "name": EQ_NAMES.get(idx, f"preset #{idx}"), "raw": b}

    def set_eq_preset(self, index: int) -> Optional[bytes]:
        payload = struct.pack("<HB", MOD_PEQ_GROUP, index & 0xFF)
        return self.tx.request(OP_SET_CONFIG, payload)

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

    def read_nvkey(self, nvkey_id: int, max_len: int = 1000) -> Optional[bytes]:
        """Read a raw NVKey via RACE_NVKEY_READFULLKEY (0x0A00)."""
        b = self.tx.request(OP_NVKEY_READ, struct.pack("<HH", nvkey_id & 0xFFFF, max_len))
        if b is None or len(b) < 2:
            return None
        nv_len = struct.unpack_from("<H", b, 0)[0]
        return b[2 : 2 + nv_len]

    def dump_peq_state(self) -> dict:
        """Read-only dump of active EQ slot, A2DP PEQ subset table, coef NVKey, and UI bands."""
        active = self.get_eq_preset()
        audio_path = self.read_nvkey(NVKEY_PEQ_AUDIO_PATH)
        subset_nvkey = NVKEY_PEQ_SUBSET_BASE
        if audio_path and len(audio_path) >= 6:
            count = struct.unpack_from("<H", audio_path, 0)[0]
            for i in range(count):
                off = 2 + i * 4
                if off + 4 <= len(audio_path):
                    path_id, target_key = struct.unpack_from("<HH", audio_path, off)
                    if path_id == 0:
                        subset_nvkey = target_key
                        break
        subset_raw = self.read_nvkey(subset_nvkey)
        # Parse subset entries (2B count + entries of phase/nvkey info)
        slot_idx = active["index"] if active else 3
        ui_nvkey = NVKEY_PEQ_UI_BASE + slot_idx
        ui_raw = self.read_nvkey(ui_nvkey)
        ui_parsed = parse_peq_ui_data(ui_raw) if ui_raw else None
        return {
            "active": active,
            "audio_path_nvkey": f"0x{NVKEY_PEQ_AUDIO_PATH:04X}",
            "audio_path_raw": audio_path.hex(" ") if audio_path else None,
            "subset_nvkey": f"0x{subset_nvkey:04X}",
            "subset_raw": subset_raw.hex(" ") if subset_raw else None,
            "ui_nvkey": f"0x{ui_nvkey:04X}",
            "ui_raw": ui_raw.hex(" ") if ui_raw else None,
            "ui_parsed": ui_parsed,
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

    s = sub.add_parser("eq", help="Select built-in EQ preset or integer index")
    s.add_argument("preset", help=f"Preset name ({', '.join(EQ_PRESETS)}) or integer index")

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
                if d["ui_parsed"]:
                    for i, b in enumerate(d["ui_parsed"]["bands"]):
                        print(f"  Band {i:2d}: en={int(b['enable'])} type={b['type']} freq={b['freq']:7.1f}Hz gain={b['gain']:+5.2f}dB bw={b['bw']:7.2f} Q={b['q']:.2f}")
                elif d["ui_raw"]:
                    print("  UI raw:", d["ui_raw"])
            elif args.cmd == "eq":
                idx = EQ_PRESETS[args.preset] if args.preset in EQ_PRESETS else int(args.preset)
                rep = dev.set_eq_preset(idx)
                print("Reply:", "none" if rep is None else rep.hex(" "))
                time.sleep(0.2)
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