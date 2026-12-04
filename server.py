#!/usr/bin/env python3
"""Local HTTP bridge connecting the JBL Tune 770NC web UI to jbl.py over RFCOMM.

Zero third-party dependencies (Python 3.10+ standard library only).

Usage:
  python server.py                      # auto-detect Tune 770NC, open browser on :8770
  python server.py --address AA:BB:...  # explicit Bluetooth MAC address
  python server.py --demo               # run offline with simulated headset state
  python server.py --port 8770 --no-open
"""
from __future__ import annotations

import argparse
import array
import errno
import io
import json
import math
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import jbl

ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "jbl-tune-770nc"
CONFIG_PATH = CONFIG_DIR / "config.json"

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
AIROHA_SPP_UUID = "00000000-0000-0000-0099-aabbccddeeff"

DEFAULT_CONFIG: dict[str, Any] = {
    "address": None,
    "auto_poll_seconds": 15,
    "auto_reconnect": True,
    "auto_update": True,
    "bluez_dbus_watchdog": True,
    "low_battery_alert": True,
    "low_battery_threshold": 20,
    "reapply_scene_on_reconnect": False,
    "startup_scene": None,
    "active_scene": None,
    "auto_pause_talkthru": True,
    "keep_awake_connected": True,
    "volume_guard_enabled": True,
    "volume_guard_threshold": 75,
    "volume_guard_minutes": 60,
    "custom_scenes": [],
    "multipoint_devices": [],
}

APP_DEFAULT_REPO = "Wayn-Git/JBL-Phone-App-REA"


def get_app_build_info() -> dict[str, Any]:
    """Read packaged or source app version and commit metadata."""
    candidates = (
        ROOT_DIR.parent / "app" / "build-info.json",
        ROOT_DIR / "electron" / "build-info.json",
    )
    pkg_candidates = (
        ROOT_DIR.parent / "app" / "package.json",
        ROOT_DIR / "electron" / "package.json",
    )
    info: dict[str, Any] = {}
    for p in candidates:
        if p.is_file():
            try:
                info = json.loads(p.read_text(encoding="utf-8"))
                break
            except (OSError, json.JSONDecodeError):
                pass
    pkg: dict[str, Any] = {}
    for p in pkg_candidates:
        if p.is_file():
            try:
                pkg = json.loads(p.read_text(encoding="utf-8"))
                break
            except (OSError, json.JSONDecodeError):
                pass
    return {
        "version": str(info.get("version") or pkg.get("version") or "1.1.2"),
        "commit": str(info.get("commit") or ""),
        "built_at": str(info.get("built_at") or ""),
        "repo": str(info.get("repo") or APP_DEFAULT_REPO),
        "runtime": "appimage" if os.environ.get("APPIMAGE") else "source",
    }


def _parse_semver(raw: str) -> tuple[int, int, int, str] | None:
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?", str(raw or ""))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or "")


def _is_remote_version_newer(remote_ver: str, remote_commit: str, remote_pub: str, local: dict[str, Any]) -> bool:
    rv = _parse_semver(remote_ver)
    lv = _parse_semver(str(local.get("version") or ""))
    if rv and lv:
        if rv[:3] != lv[:3]:
            return rv[:3] > lv[:3]
        if rv[3] != lv[3]:
            if not rv[3]:
                return True
            if not lv[3]:
                return False
            return rv[3] > lv[3]
    elif str(remote_ver) != str(local.get("version") or ""):
        return str(remote_ver) > str(local.get("version") or "")
    local_commit = str(local.get("commit") or "")
    local_built = str(local.get("built_at") or "")
    if remote_commit and local_commit and remote_commit != local_commit and remote_pub and local_built:
        try:
            r_ts = datetime.fromisoformat(remote_pub.replace("Z", "+00:00")).timestamp()
            l_ts = datetime.fromisoformat(local_built.replace("Z", "+00:00")).timestamp()
            return r_ts > l_ts + 60.0
        except ValueError:
            pass
    return False

BUILTIN_SCENES: dict[str, dict[str, Any]] = {
    "commute": {"anc": "on", "vaOn": False, "eq": "studio", "maxVol": True},
    "focus": {"anc": "on", "vaOn": False, "eq": "off", "apoOn": True, "apo": 120},
    "calls": {"anc": "talkthru", "vaOn": True, "va": "mid", "eq": "off", "prompts": "voice"},
    "movie": {"anc": "on", "eq": "bass", "vaOn": False},
}

_LOCATOR_WAV_CACHE: bytes | None = None
_KEEPALIVE_WAV_CACHE: bytes | None = None


def _get_keepalive_wav_bytes() -> bytes:
    """Synthesize a 0.6s stereo 48kHz zero-PCM WAV used to prevent idle A2DP auto power-off."""
    global _KEEPALIVE_WAV_CACHE
    if _KEEPALIVE_WAV_CACHE is not None:
        return _KEEPALIVE_WAV_CACHE
    sr = 48000
    frames = int(sr * 0.6)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00" * (frames * 4))
    _KEEPALIVE_WAV_CACHE = buf.getvalue()
    return _KEEPALIVE_WAV_CACHE


def _get_locator_wav_bytes() -> bytes:
    """Synthesize a crisp 2.6s stereo 48kHz PCM locator chirp loop in pure Python."""
    global _LOCATOR_WAV_CACHE
    if _LOCATOR_WAV_CACHE is not None:
        return _LOCATOR_WAV_CACHE
    sr = 48000
    dur = 2.6
    total = int(sr * dur)
    pcm = array.array("h", [0] * (total * 2))
    pulses = (
        (0.02, 0.24, 1760.0, 2637.0),
        (0.32, 0.54, 2093.0, 3136.0),
        (0.62, 0.90, 2637.0, 3520.0),
        (1.18, 1.46, 2093.0, 3136.0),
    )
    for t0, t1, f0, f1 in pulses:
        i0 = max(0, int(t0 * sr))
        i1 = min(total, int(t1 * sr))
        span = max(1, i1 - i0)
        fade = max(1, int(0.012 * sr))
        for i in range(i0, i1):
            u = (i - i0) / span
            freq = f0 + (f1 - f0) * (u ** 0.7)
            env = 1.0
            if (i - i0) < fade:
                env = (i - i0) / fade
            elif (i1 - i) < fade:
                env = (i1 - i) / fade
            t = i / sr
            val = (
                0.68 * math.sin(2.0 * math.pi * freq * t)
                + 0.24 * math.sin(2.0 * math.pi * (freq * 1.5) * t)
            )
            s16 = max(-32767, min(32767, int(val * env * 28500)))
            pcm[2 * i] = s16
            pcm[2 * i + 1] = s16
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    _LOCATOR_WAV_CACHE = buf.getvalue()
    return _LOCATOR_WAV_CACHE


def _inspect_bt_sink(address: str | None) -> dict[str, Any]:
    """Read live PipeWire/PulseAudio sink state and volume for the Bluetooth headset."""
    pactl = _find_bin("pactl")
    empty = {"sink": None, "state": None, "mute": False, "volume_pct": None}
    if not pactl:
        return empty
    try:
        proc = subprocess.run([pactl, "list", "sinks"], capture_output=True, text=True, timeout=2.0)
        if proc.returncode != 0:
            return empty
    except (OSError, subprocess.TimeoutExpired):
        return empty

    mac_u = (address or "").strip().upper().replace(":", "_")
    candidates: list[dict[str, Any]] = []
    for block in re.split(r"(?m)^Sink #\d+\s*$", proc.stdout):
        name_m = re.search(r"^\s*Name:\s*(\S+)", block, re.M)
        if not name_m:
            continue
        name = name_m.group(1).strip()
        if "bluez_output" not in name and (not mac_u or mac_u not in name):
            continue
        state_m = re.search(r"^\s*State:\s*(\S+)", block, re.M)
        mute_m = re.search(r"^\s*Mute:\s*(yes|no)", block, re.M | re.I)
        vol_m = re.search(r"^\s*Volume:\s*([^\n]+)", block, re.M)
        vol_pct: int | None = None
        if vol_m:
            pcts = [int(x) for x in re.findall(r"/\s*(\d+)%\s*/", vol_m.group(1))]
            if pcts:
                vol_pct = int(round(sum(pcts) / len(pcts)))
        is_target = bool(mac_u and mac_u in name)
        is_a2dp = "a2dp" in name.lower()
        running = bool(state_m and state_m.group(1).upper() == "RUNNING")
        score = (10 if is_target else 0) + (4 if running else 0) + (2 if is_a2dp else 0)
        candidates.append({
            "score": score,
            "sink": name,
            "state": state_m.group(1).upper() if state_m else None,
            "mute": bool(mute_m and mute_m.group(1).lower() == "yes"),
            "volume_pct": vol_pct,
        })
    if not candidates:
        return empty
    best = max(candidates, key=lambda c: c["score"])
    return {k: best[k] for k in ("sink", "state", "mute", "volume_pct")}


def _set_sink_volume(sink: str, volume_pct: int, unmute: bool = True) -> bool:
    pactl = _find_bin("pactl")
    if not pactl or not sink:
        return False
    pct = max(0, min(100, int(volume_pct)))
    ok = False
    try:
        if unmute:
            subprocess.run([pactl, "set-sink-mute", sink, "0"], capture_output=True, text=True, timeout=2.0, check=False)
        proc = subprocess.run([pactl, "set-sink-volume", sink, f"{pct}%"], capture_output=True, text=True, timeout=2.0, check=False)
        ok = proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
    return ok


def _get_default_sink() -> str | None:
    """Return the active PipeWire/PulseAudio default sink name, or None."""
    pactl = _find_bin("pactl")
    if not pactl:
        return None
    try:
        proc = subprocess.run([pactl, "get-default-sink"], capture_output=True, text=True, timeout=2.0, check=False)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
        info = subprocess.run([pactl, "info"], capture_output=True, text=True, timeout=2.0, check=False)
        m = re.search(r"^Default Sink:\s*(\S+)", info.stdout, re.M)
        return m.group(1).strip() if m else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _list_short_sinks() -> list[dict[str, str]]:
    """List PipeWire/PulseAudio sinks via `pactl list short sinks`."""
    pactl = _find_bin("pactl")
    if not pactl:
        return []
    try:
        proc = subprocess.run([pactl, "list", "short", "sinks"], capture_output=True, text=True, timeout=2.0, check=False)
        if proc.returncode != 0:
            return []
        sinks: list[dict[str, str]] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                sinks.append({
                    "index": parts[0].strip(),
                    "name": parts[1].strip(),
                    "driver": parts[2].strip() if len(parts) > 2 else "",
                    "spec": parts[3].strip() if len(parts) > 3 else "",
                    "state": parts[4].strip().upper() if len(parts) > 4 else "",
                })
        return sinks
    except (OSError, subprocess.TimeoutExpired):
        return []


def _find_sink_for_mac(address: str | None) -> str | None:
    """Find the PipeWire/PulseAudio bluez_output sink matching a Bluetooth MAC."""
    mac_u = (address or "").strip().upper().replace(":", "_")
    if not mac_u:
        return None
    prefix = f"bluez_output.{mac_u}"
    matches: list[tuple[int, str]] = []
    for s in _list_short_sinks():
        name = s["name"]
        if name.startswith(prefix) or mac_u in name:
            score = (4 if s.get("state") == "RUNNING" else 0) + (2 if "a2dp" in name.lower() else 0)
            matches.append((score, name))
    if not matches:
        return None
    matches.sort(key=lambda item: item[0], reverse=True)
    return matches[0][1]


def _set_default_sink_and_move(sink: str) -> tuple[bool, int]:
    """Set the default PipeWire/PulseAudio sink and move active sink inputs to it."""
    pactl = _find_bin("pactl")
    if not pactl or not sink:
        return False, 0
    try:
        proc = subprocess.run([pactl, "set-default-sink", sink], capture_output=True, text=True, timeout=2.5, check=False)
        if proc.returncode != 0:
            return False, 0
        moved = 0
        inputs = subprocess.run([pactl, "list", "short", "sink-inputs"], capture_output=True, text=True, timeout=2.0, check=False)
        if inputs.returncode == 0:
            for line in inputs.stdout.splitlines():
                parts = line.split("\t")
                if parts and parts[0].strip().isdigit():
                    mv = subprocess.run(
                        [pactl, "move-sink-input", parts[0].strip(), sink],
                        capture_output=True,
                        text=True,
                        timeout=2.0,
                        check=False,
                    )
                    if mv.returncode == 0:
                        moved += 1
        return True, moved
    except (OSError, subprocess.TimeoutExpired):
        return False, 0


def _get_bt_card_profile(address: str | None) -> str | None:
    """Return the active PipeWire/PulseAudio card profile for a Bluetooth MAC, or None."""
    pactl = _find_bin("pactl")
    mac_u = (address or "").strip().upper().replace(":", "_")
    if not pactl or not mac_u:
        return None
    card_name = f"bluez_card.{mac_u}"
    try:
        proc = subprocess.run([pactl, "list", "cards"], capture_output=True, text=True, timeout=2.0, check=False)
        if proc.returncode != 0:
            return None
    except (OSError, subprocess.TimeoutExpired):
        return None
    for block in re.split(r"(?m)^Card #\d+\s*$", proc.stdout):
        if f"Name: {card_name}" in block:
            m = re.search(r"^\s*Active Profile:\s*(\S+)", block, re.M)
            return m.group(1).strip() if m else None
    return None


def _set_bt_card_profile(address: str | None, profile: str) -> bool:
    """Switch PipeWire/PulseAudio bluez_card profile without dropping Bluetooth ACL/RFCOMM."""
    pactl = _find_bin("pactl")
    mac_u = (address or "").strip().upper().replace(":", "_")
    if not pactl or not mac_u:
        return False
    try:
        proc = subprocess.run(
            [pactl, "set-card-profile", f"bluez_card.{mac_u}", profile],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _find_non_bt_fallback_sink() -> str | None:
    """Pick a non-Bluetooth local audio sink if available."""
    for s in _list_short_sinks():
        name = s.get("name", "")
        if name and "bluez_output" not in name:
            return name
    return None


def _adb_is_attached() -> bool:
    """Return True if an authorized Android device is available via ADB."""
    adb_bin = _find_adb()
    if not adb_bin:
        return False
    try:
        proc = subprocess.run([adb_bin, "get-state"], capture_output=True, text=True, timeout=3.0, check=False)
        return proc.returncode == 0 and proc.stdout.strip() == "device"
    except (OSError, subprocess.TimeoutExpired):
        return False


def _pause_active_players() -> list[str]:
    """Pause currently playing media players via playerctl or native MPRIS D-Bus."""
    paused: list[str] = []
    playerctl = _find_bin("playerctl")
    if playerctl:
        try:
            listed = subprocess.run([playerctl, "--list-all"], capture_output=True, text=True, timeout=2.0, check=False)
            for name in [x.strip() for x in listed.stdout.splitlines() if x.strip()]:
                st = subprocess.run([playerctl, "-p", name, "status"], capture_output=True, text=True, timeout=1.5, check=False)
                if st.stdout.strip().lower() == "playing":
                    subprocess.run([playerctl, "-p", name, "pause"], capture_output=True, text=True, timeout=1.5, check=False)
                    paused.append(f"playerctl:{name}")
            return paused
        except (OSError, subprocess.TimeoutExpired):
            return paused

    gdbus = _find_bin("gdbus")
    if not gdbus:
        return paused
    try:
        names_p = subprocess.run(
            [gdbus, "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        for bus in re.findall(r"org\.mpris\.MediaPlayer2\.[A-Za-z0-9_.-]+", names_p.stdout):
            st_p = subprocess.run(
                [gdbus, "call", "--session", "--dest", bus, "--object-path", "/org/mpris/MediaPlayer2", "--method", "org.freedesktop.DBus.Properties.Get", "org.mpris.MediaPlayer2.Player", "PlaybackStatus"],
                capture_output=True,
                text=True,
                timeout=3.5,
                check=False,
            )
            if "Playing" in st_p.stdout:
                subprocess.run(
                    [gdbus, "call", "--session", "--dest", bus, "--object-path", "/org/mpris/MediaPlayer2", "--method", "org.mpris.MediaPlayer2.Player.Pause"],
                    capture_output=True,
                    text=True,
                    timeout=3.5,
                    check=False,
                )
                paused.append(f"mpris:{bus}")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return paused


def _resume_paused_players(targets: list[str]) -> list[str]:
    """Resume players previously paused by Auto-Pause on TalkThru."""
    resumed: list[str] = []
    if not targets:
        return resumed
    playerctl = _find_bin("playerctl")
    gdbus = _find_bin("gdbus")
    for item in targets:
        try:
            if item.startswith("playerctl:") and playerctl:
                name = item.split(":", 1)[1]
                subprocess.run([playerctl, "-p", name, "play"], capture_output=True, text=True, timeout=3.5, check=False)
                resumed.append(name)
            elif item.startswith("mpris:") and gdbus:
                bus = item.split(":", 1)[1]
                subprocess.run(
                    [gdbus, "call", "--session", "--dest", bus, "--object-path", "/org/mpris/MediaPlayer2", "--method", "org.mpris.MediaPlayer2.Player.Play"],
                    capture_output=True,
                    text=True,
                    timeout=3.5,
                    check=False,
                )
                resumed.append(bus)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return resumed


def _find_bin(name: str, extra_dirs: tuple[str, ...] = ()) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for d in (*extra_dirs, "/usr/bin", "/usr/local/bin", "/bin"):
        cand = Path(d) / name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _find_adb() -> str | None:
    return _find_bin(
        "adb",
        (
            "/opt/android-sdk/platform-tools",
            str(Path.home() / "Android/Sdk/platform-tools"),
            str(Path.home() / ".local/bin"),
        ),
    )

EQ_PRESET_SLOTS = {
    "off": 0,
    "slot1": 1,
    "preset": 1,
    "studio": 3,
    "bass": 3,
    "club": 3,
    "extreme_bass": 3,
    "vocal": 3,
    "jazz": 3,
    "custom": 3,
}
EQ_SLOT_NAMES = {0: "off", 1: "slot1", 3: "custom"}
HARDWARE_DEFAULT_FREQS = list(jbl.PEQ_STANDARD_FREQS)


class BridgeError(RuntimeError):
    """Structured error carrying a machine-readable connection state code."""

    def __init__(self, message: str, error_code: str = "bt_error", meta: dict[str, Any] | None = None):
        super().__init__(message)
        self.error_code = error_code
        self.meta = meta or {}


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.is_file():
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in DEFAULT_CONFIG:
                    if key in raw:
                        cfg[key] = raw[key]
    except (OSError, json.JSONDecodeError):
        pass
    return cfg


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    merged = dict(DEFAULT_CONFIG)
    for key in DEFAULT_CONFIG:
        if key in cfg:
            merged[key] = cfg[key]
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return merged


def _run_btctl(args: list[str], timeout: float = 6.0) -> tuple[int, str]:
    btctl = _find_bin("bluetoothctl")
    if not btctl:
        raise BridgeError("bluetoothctl is not installed on this system.", "bt_missing")
    try:
        proc = subprocess.run(
            [btctl, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired as err:
        raise BridgeError(f"bluetoothctl {' '.join(args)} timed out.", "timeout") from err
    except OSError as err:
        raise BridgeError(f"bluetoothctl failed: {err}", "bt_error") from err


def get_bluetooth_info(address: str) -> dict[str, Any] | None:
    if not MAC_RE.match(address):
        return None
    rc, out = _run_btctl(["info", address], timeout=4.0)
    if rc != 0 and "not available" in out.lower():
        return None
    name_m = re.search(r"^\s*Name:\s*(.+)$", out, re.M)
    alias_m = re.search(r"^\s*Alias:\s*(.+)$", out, re.M)
    paired_m = re.search(r"^\s*Paired:\s*(yes|no)", out, re.M | re.I)
    trusted_m = re.search(r"^\s*Trusted:\s*(yes|no)", out, re.M | re.I)
    conn_m = re.search(r"^\s*Connected:\s*(yes|no)", out, re.M | re.I)
    bredr_m = re.search(r"^\s*BREDR\.Connected:\s*(yes|no)", out, re.M | re.I)
    bat_m = re.search(r"^\s*Battery Percentage:.*\((\d+)\)", out, re.M)
    icon_m = re.search(r"^\s*Icon:\s*(.+)$", out, re.M)
    name = name_m.group(1).strip() if name_m else (alias_m.group(1).strip() if alias_m else address)
    has_airoha = AIROHA_SPP_UUID in out.lower()
    icon = icon_m.group(1).strip() if icon_m else None
    icon_low = (icon or "").lower()
    is_audio = bool(
        (icon and icon_low.startswith("audio-"))
        or "0000110b-" in out.lower()
        or "audio sink" in out.lower()
    )
    is_phone = bool(
        icon_low in ("phone", "tablet", "computer")
        or ("0000110a-" in out.lower() and not is_audio)
        or ("0000111f-" in out.lower() and not is_audio)
        or "handsfree audio gateway" in out.lower()
    )
    host_kind = "tablet" if icon_low == "tablet" else ("laptop" if icon_low == "computer" else "phone")
    is_tune = bool(re.search(r"tune\s*770nc", name, re.I)) or has_airoha
    is_jbl = bool(re.search(r"\bjbl\b|tune\s*770", name, re.I)) or is_tune
    return {
        "address": address.upper(),
        "name": name,
        "paired": bool(paired_m and paired_m.group(1).lower() == "yes"),
        "trusted": bool(trusted_m and trusted_m.group(1).lower() == "yes"),
        "connected": bool(conn_m and conn_m.group(1).lower() == "yes"),
        "bredr_connected": bool(bredr_m and bredr_m.group(1).lower() == "yes") if bredr_m else bool(conn_m and conn_m.group(1).lower() == "yes"),
        "battery_pct": int(bat_m.group(1)) if bat_m else None,
        "icon": icon,
        "host_kind": host_kind,
        "has_airoha_uuid": has_airoha,
        "is_audio": is_audio or is_jbl,
        "is_phone": is_phone and not is_jbl,
        "is_tune_770nc": is_tune,
        "is_jbl": is_jbl,
    }


def _list_paired_phones() -> list[dict[str, Any]]:
    """Detect paired Bluetooth phones/tablets/laptops and ADB-attached Android devices."""
    phones: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    seen_macs: set[str] = set()
    try:
        for list_cmd in (["devices", "Connected"], ["devices", "Paired"]):
            _, out = _run_btctl(list_cmd, timeout=4.0)
            for m in re.finditer(r"^Device\s+([0-9A-Fa-f:]{17})\s+(.+)$", out, re.M):
                mac = m.group(1).upper()
                if mac in seen_macs:
                    continue
                info = get_bluetooth_info(mac)
                if info and info.get("is_phone"):
                    seen_macs.add(mac)
                    seen_names.add(info["name"].lower())
                    phones.append({
                        "id": f"bt:{mac}",
                        "address": mac,
                        "name": info["name"],
                        "kind": info.get("host_kind", "phone"),
                        "connected_to_pc": bool(info.get("connected")),
                        "source": "bluez",
                    })
    except BridgeError:
        pass

    adb_bin = _find_adb()
    if adb_bin:
        try:
            proc = subprocess.run([adb_bin, "devices", "-l"], capture_output=True, text=True, timeout=2.5, check=False)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines()[1:]:
                    if "\t" in line or " device " in line:
                        parts = line.split()
                        if len(parts) >= 2 and parts[1] == "device":
                            model_m = re.search(r"model:(\S+)", line)
                            model = model_m.group(1).replace("_", " ") if model_m else "Android Phone"
                            if model.lower() not in seen_names:
                                phones.append({
                                    "id": f"adb:{parts[0]}",
                                    "address": parts[0],
                                    "name": model,
                                    "kind": "phone",
                                    "connected_to_pc": True,
                                    "source": "adb",
                                })
                                seen_names.add(model.lower())
        except (OSError, subprocess.TimeoutExpired):
            pass
    return phones


def list_bluetooth_devices(scan: bool = False) -> list[dict[str, Any]]:
    if scan:
        try:
            _run_btctl(["--timeout", "5", "scan", "on"], timeout=7.5)
        except BridgeError:
            pass
    _, out = _run_btctl(["devices"], timeout=5.0)
    default_sink = _get_default_sink()
    sinks = _list_short_sinks()
    devices: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in re.finditer(r"^Device\s+([0-9A-Fa-f:]{17})\s+(.+)$", out, re.M):
        mac = m.group(1).upper()
        if mac in seen:
            continue
        seen.add(mac)
        info = get_bluetooth_info(mac)
        if info is None:
            name = m.group(2).strip()
            is_tune = bool(re.search(r"tune\s*770nc", name, re.I))
            is_jbl = bool(re.search(r"\bjbl\b|tune\s*770", name, re.I)) or is_tune
            info = {
                "address": mac,
                "name": name,
                "paired": False,
                "trusted": False,
                "connected": False,
                "bredr_connected": False,
                "battery_pct": None,
                "icon": None,
                "has_airoha_uuid": False,
                "is_audio": is_jbl,
                "is_phone": False,
                "is_tune_770nc": is_tune,
                "is_jbl": is_jbl,
            }
        # Skip unpaired -LE advertising duplicates unless scanning
        if not info.get("paired") and not scan and info.get("name", "").endswith("-LE"):
            continue
        if info.get("is_jbl") or info.get("is_tune_770nc") or info.get("has_airoha_uuid") or (info.get("paired") and info.get("is_audio")):
            mac_u = mac.replace(":", "_")
            dev_sink = None
            for s in sinks:
                if f"bluez_output.{mac_u}" in s["name"] or mac_u in s["name"]:
                    dev_sink = s["name"]
                    if "a2dp" in dev_sink.lower() or s.get("state") == "RUNNING":
                        break
            info["sink"] = dev_sink
            info["is_default_sink"] = bool(dev_sink and default_sink and dev_sink == default_sink)
            devices.append(info)
    devices.sort(key=lambda d: (not d["is_default_sink"], not d["is_tune_770nc"], not d["connected"], not d["paired"], d["name"].lower()))
    return devices


class AudioMonitorHub:
    """Streams real-time PCM waveform and frequency bands from the playing PipeWire/PulseAudio monitor."""

    SAMPLE_RATE = 8000
    CHUNK_SAMPLES = 256
    BAND_FREQS = (75.0, 115.0, 175.0, 260.0, 380.0, 550.0, 800.0, 1150.0, 1650.0, 2300.0, 3000.0, 3650.0)
    WAVE_POINTS = 32

    def __init__(self, get_address: Callable[[], str | None], demo: bool = False):
        self._get_address = get_address
        self._demo = demo
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._stop_evt = threading.Event()
        self._last_source: str | None = None
        self._smooth_bands = [0.0] * len(self.BAND_FREQS)
        self._goertzel_coeffs = [
            2.0 * math.cos(2.0 * math.pi * round(self.CHUNK_SAMPLES * f / self.SAMPLE_RATE) / self.CHUNK_SAMPLES)
            for f in self.BAND_FREQS
        ]

    @staticmethod
    def _empty_frame(available: bool = False, source: str | None = None) -> dict[str, Any]:
        return {
            "ok": True,
            "available": available,
            "active": False,
            "source": source,
            "level": 0.0,
            "db": -96.0,
            "bands": [0] * 12,
            "wave": [0] * 32,
        }

    def _pick_source(self) -> str | None:
        pactl = _find_bin("pactl")
        parec = _find_bin("parec")
        if self._demo or not pactl or not parec:
            return None
        try:
            proc = subprocess.run([pactl, "list", "short", "sources"], capture_output=True, text=True, timeout=2.0)
            if proc.returncode != 0:
                return None
        except (OSError, subprocess.TimeoutExpired):
            return None

        addr = (self._get_address() or "").strip().upper().replace(":", "_")
        monitors: list[tuple[str, bool]] = []
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            name = parts[1]
            running = parts[-1].upper() == "RUNNING"
            if ".monitor" in name:
                monitors.append((name, running))

        if addr:
            for name, running in monitors:
                if addr in name and running:
                    return name
            for name, _ in monitors:
                if addr in name:
                    return name
        for name, running in monitors:
            if running and "bluez_output" in name:
                return name
        for name, running in monitors:
            if running:
                return name
        return monitors[0][0] if monitors else "@DEFAULT_MONITOR@"

    def snapshot(self) -> dict[str, Any]:
        src = self._pick_source()
        return self._empty_frame(available=bool(src), source=src)

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=4)
        with self._lock:
            self._subscribers.add(q)
            if (self._thread is None or not self._thread.is_alive()) and not self._demo:
                self._stop_evt.clear()
                self._thread = threading.Thread(target=self._run_loop, name="audio-monitor", daemon=True)
                self._thread.start()
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)
            empty = len(self._subscribers) == 0
        if empty:
            threading.Timer(1.0, self._stop_if_idle).start()

    def stop(self) -> None:
        self._stop_evt.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(None)  # type: ignore[arg-type]
            except queue.Full:
                pass

    def _stop_if_idle(self) -> None:
        with self._lock:
            if not self._subscribers:
                self.stop()

    def _broadcast(self, frame: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                q.put_nowait(frame)
            except queue.Full:
                pass

    def _analyze_chunk(self, chunk: bytes, source: str) -> dict[str, Any]:
        samples = array.array("h")
        samples.frombytes(chunk)
        n = len(samples)
        if n == 0:
            return self._empty_frame(available=True, source=source)

        sq_sum = 0.0
        for s in samples:
            sq_sum += float(s) * float(s)
        rms = math.sqrt(sq_sum / n) / 32768.0
        db = 20.0 * math.log10(max(rms, 1e-5))
        level = max(0.0, min(1.0, (db + 54.0) / 48.0))
        active = rms > 0.0012

        # Goertzel spectral envelope across 12 logarithmic audio bands
        bands_out: list[int] = []
        norm_scale = 2.0 / n
        for idx, coeff in enumerate(self._goertzel_coeffs):
            s1 = 0.0
            s2 = 0.0
            for x in samples:
                s0 = (x / 32768.0) + coeff * s1 - s2
                s2 = s1
                s1 = s0
            mag = math.sqrt(max(0.0, s1 * s1 + s2 * s2 - coeff * s1 * s2)) * norm_scale
            db_bin = 20.0 * math.log10(max(mag, 1e-5))
            val = max(0.0, min(1.0, (db_bin + 58.0) / 46.0)) if active else 0.0
            prev = self._smooth_bands[idx]
            sm = prev * 0.45 + val * 0.55 if val >= prev else prev * 0.72 + val * 0.28
            self._smooth_bands[idx] = sm
            bands_out.append(int(round(sm * 100)))

        # Downsample PCM waveform with peak-preserving buckets normalized gently by active headroom
        step = max(1, n // self.WAVE_POINTS)
        gain = max(0.08, min(5.5, 0.28 / max(rms, 0.02))) if active else 0.0
        wave_out: list[int] = []
        for i in range(self.WAVE_POINTS):
            seg = samples[i * step : (i + 1) * step]
            if not seg:
                wave_out.append(0)
                continue
            hi = max(seg)
            lo = min(seg)
            pick = hi if abs(hi) >= abs(lo) else lo
            norm = max(-1.0, min(1.0, (pick / 32768.0) * gain))
            wave_out.append(int(round(norm * 100)))

        return {
            "ok": True,
            "available": True,
            "active": active,
            "source": source,
            "level": round(level, 3),
            "db": round(db, 1),
            "bands": bands_out,
            "wave": wave_out,
        }

    def _run_loop(self) -> None:
        chunk_bytes = self.CHUNK_SAMPLES * 2
        while not self._stop_evt.is_set():
            with self._lock:
                if not self._subscribers:
                    break
            source = self._pick_source()
            self._last_source = source
            if not source:
                self._broadcast(self._empty_frame(available=False, source=None))
                if self._stop_evt.wait(1.5):
                    break
                continue
            parec = _find_bin("parec")
            if not parec:
                self._broadcast(self._empty_frame(available=False, source=None))
                if self._stop_evt.wait(1.5):
                    break
                continue
            try:
                proc = subprocess.Popen(
                    [
                        parec,
                        "--format=s16le",
                        "--channels=1",
                        f"--rate={self.SAMPLE_RATE}",
                        "--latency-msec=35",
                        "-d",
                        source,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                self._broadcast(self._empty_frame(available=False, source=None))
                if self._stop_evt.wait(1.5):
                    break
                continue

            self._proc = proc
            last_src_check = time.monotonic()
            try:
                assert proc.stdout is not None
                while not self._stop_evt.is_set():
                    with self._lock:
                        if not self._subscribers:
                            return
                    raw = proc.stdout.read(chunk_bytes)
                    if not raw or len(raw) < chunk_bytes:
                        break
                    self._broadcast(self._analyze_chunk(raw, source))
                    if time.monotonic() - last_src_check > 3.5:
                        last_src_check = time.monotonic()
                        newer = self._pick_source()
                        if newer and newer != source:
                            break
            finally:
                self._proc = None
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        proc.kill()
                    except OSError:
                        pass


def _find_other_bridge_pids() -> list[int]:
    """Return PIDs of other running JBL Tune 770NC server.py processes owned by this user."""
    my_pid = os.getpid()
    my_uid = os.getuid()
    pids: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return pids
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            if entry.stat().st_uid != my_uid:
                continue
            raw_cmd = (entry / "cmdline").read_bytes()
            if not raw_cmd:
                continue
            parts = [p.decode("utf-8", errors="ignore") for p in raw_cmd.split(b"\x00") if p]
            script_arg = next((p for p in parts if os.path.basename(p) == "server.py"), "")
            if not script_arg:
                continue
            script_path = Path(script_arg)
            if not script_path.is_absolute():
                try:
                    cwd_str = os.readlink(entry / "cwd")
                    script_path = Path(cwd_str) / script_path
                except OSError:
                    pass
            if (script_path.parent / "jbl.py").is_file() or "jbl-tune-770nc" in raw_cmd.decode("utf-8", errors="ignore").lower():
                pids.append(pid)
        except OSError:
            continue
    return pids


def _terminate_bridge_pids(pids: list[int], timeout: float = 2.0) -> list[int]:
    """Stop stale local JBL bridge processes so RFCOMM channel 21 is released."""
    signaled: list[int] = []
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            signaled.append(pid)
        except OSError:
            pass
    if not signaled:
        return []
    deadline = time.monotonic() + timeout
    alive = set(signaled)
    while alive and time.monotonic() < deadline:
        for pid in list(alive):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive.discard(pid)
            except OSError:
                alive.discard(pid)
        if alive:
            time.sleep(0.08)
    time.sleep(0.25)
    return signaled


class HeadsetBridge:
    """Thread-safe persistent RFCOMM bridge around jbl.JBL770NC with SSE pushes and sleep timer."""

    def __init__(self, address: str | None = None, demo: bool = False, raw: bool = False, reclaim_bridge: bool = False):
        self.config = load_config()
        self.cli_address = address
        self.address = address or self.config.get("address")
        self.demo = demo
        self.raw = raw
        self.reclaim_bridge = reclaim_bridge
        self._req_lock = threading.RLock()
        self._conn_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._sleep_lock = threading.Lock()
        self._finder_lock = threading.Lock()
        self._vg_lock = threading.Lock()
        self._media_lock = threading.Lock()
        self._last_notified_low_bat = False
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()
        self._vg_wake_evt = threading.Event()
        self._keep_awake_wake_evt = threading.Event()
        self._finder_stop_evt = threading.Event()
        self._keeper_thread: threading.Thread | None = None
        self._dbus_thread: threading.Thread | None = None
        self._dbus_proc: subprocess.Popen[str] | None = None
        self._vg_thread: threading.Thread | None = None
        self._keep_awake_thread: threading.Thread | None = None
        self._keep_awake_proc: subprocess.Popen[str] | None = None
        self._last_keep_awake_at = 0.0
        self._finder_thread: threading.Thread | None = None
        self._finder_proc: subprocess.Popen[str] | None = None
        self._sock: socket.socket | None = None
        self._transport: jbl.RaceTransport | None = None
        self._dev: jbl.JBL770NC | None = None
        self._live_state: dict[str, Any] = {}
        self._eq_writing = False
        self._last_conn_error: dict[str, Any] | None = None
        self._reconnect_cooldown_until = 0.0
        self._scene_applied_for_conn = False
        self._need_connect_sync = True
        self._dbus_watchdog_active = False
        self._event_subs: set[queue.Queue[dict[str, Any] | None]] = set()
        self._sleep_deadline: float | None = None
        self._sleep_total_seconds = 0
        self._sleep_pause_media = True
        self._sleep_gen = 0
        self._sleep_thread: threading.Thread | None = None
        self._last_anc_mode: str | None = None
        self._talkthru_paused_players: list[str] = []
        self._handoff_paused_players: list[str] = []
        self._handoff_muted_inputs: list[str] = []
        self._manual_handoff_phone = False
        self._active_host_id: str = "pc"
        self._active_host_name: str = socket.gethostname() or "This PC"
        self._active_host_kind: str = "pc"
        self._demo_phones: list[dict[str, Any]] = [
            {"id": "bt:8C:DF:2C:EB:ED:A6", "address": "8C:DF:2C:EB:ED:A6", "name": "vivo V27", "kind": "phone", "connected_to_pc": False, "source": "demo"},
            {"id": "demo:pixel8", "address": None, "name": "Pixel 8", "kind": "phone", "connected_to_pc": False, "source": "demo"},
        ]
        self._finder_state: dict[str, Any] = {
            "active": False,
            "elapsed_seconds": 0,
            "total_seconds": 20,
            "volume_pct": 0,
            "target_sink": None,
            "method": "a2dp",
        }
        self._vg_exposure_secs = 0.0
        self._vg_cool_secs = 0.0
        self._vg_alerted = False
        self._vg_playing = False
        self._vg_vol_pct: int | None = None
        self._vg_sink: str | None = None
        self._vg_last_emit = 0.0
        self._demo_vg_vol = 48
        self._build_info = get_app_build_info()
        self._update_lock = threading.Lock()
        self._update_state: dict[str, Any] = {
            "status": "idle",
            "currentVersion": self._build_info["version"],
            "currentCommit": self._build_info["commit"],
            "availableVersion": None,
            "availableTag": None,
            "releaseNotes": "",
            "releaseUrl": f"https://github.com/{self._build_info['repo']}/releases",
            "checkedAt": None,
            "error": None,
            "autoUpdate": bool(self.config.get("auto_update", True)),
            "canSelfUpdate": False,
            "appliedOnDisk": False,
            "runtime": self._build_info["runtime"],
        }
        demo_addr = self.address or "A8:E6:E8:5E:D6:DE"
        demo_sink = f"bluez_output.{demo_addr.replace(':', '_')}.1"
        self._demo_default_sink = demo_sink
        self._demo_devices: list[dict[str, Any]] = [
            {
                "address": demo_addr,
                "name": "JBL Tune 770NC",
                "paired": True,
                "trusted": True,
                "connected": True,
                "bredr_connected": True,
                "battery_pct": 50,
                "icon": "audio-headset",
                "has_airoha_uuid": True,
                "is_audio": True,
                "is_tune_770nc": True,
                "is_jbl": True,
                "sink": demo_sink,
                "is_default_sink": True,
            },
            {
                "address": "DC:2C:26:A1:4B:90",
                "name": "Sony WH-1000XM5",
                "paired": True,
                "trusted": True,
                "connected": False,
                "bredr_connected": False,
                "battery_pct": 85,
                "icon": "audio-headphones",
                "has_airoha_uuid": False,
                "is_audio": True,
                "is_tune_770nc": False,
                "is_jbl": False,
                "sink": None,
                "is_default_sink": False,
            },
        ]
        self.audio = AudioMonitorHub(get_address=lambda: self.address, demo=demo)
        studio_spec = jbl.OFFICIAL_EQ_PRESETS["studio"]
        self._demo_state: dict[str, Any] = {
            "ok": True,
            "connected": True,
            "demo": True,
            "address": self.address or "A8:E6:E8:5E:D6:DE",
            "battery": 50,
            "anc": "on",
            "ambient_level": 0,
            "voiceaware": {"enabled": False, "level": "low"},
            "smart_av": {"mode": "audio", "aac": 256, "sbc": 53, "latency": 150, "latency2": 250},
            "balance": {"enabled": True, "offset": 0, "level": 100},
            "eq": {
                "enabled": True,
                "index": 3,
                "preset": "studio",
                "nvkey": "0xEF00",
                "coef_nvkey": "0xE42C",
                "has_data": True,
                "bands": jbl.normalize_eq_bands(
                    freqs=studio_spec["freqs"],
                    gains=studio_spec["gains"],
                    qs=studio_spec["q"],
                ),
            },
            "assistant": "native",
            "voice_prompts": "voice",
            "le_audio": False,
            "max_volume": True,
            "auto_off": {"enabled": True, "minutes": 30, "seconds": 1800},
            "sleep_timer": {"active": False, "remaining_seconds": 0, "total_seconds": 0, "pause_media": True},
            "color_id": 0,
            "serial": "SIMULATED-770NC",
            "hw_version": "0.1.0",
        }

    def get_app_update_state(self) -> dict[str, Any]:
        with self._update_lock:
            st = dict(self._update_state)
            st["autoUpdate"] = bool(self.config.get("auto_update", True))
            return st

    def check_app_update(self) -> dict[str, Any]:
        info = self._build_info
        repo = info["repo"]
        override_url = os.environ.get("JBL_UPDATE_URL", "").strip()
        manifest_url = override_url or f"https://github.com/{repo}/releases/latest/download/latest.json"
        api_url = f"https://api.github.com/repos/{repo}/releases/latest"
        ua = f"jbl-tune-770nc-bridge/{info['version']}"

        def _fetch_json(target_url: str, accept: str) -> dict[str, Any]:
            req = urllib.request.Request(target_url, headers={"User-Agent": ua, "Accept": accept})
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                return json.loads(resp.read().decode("utf-8"))

        try:
            remote_ver = ""
            remote_tag = ""
            remote_commit = ""
            remote_pub = ""
            notes = ""
            rel_url = f"https://github.com/{repo}/releases"
            try:
                m = _fetch_json(manifest_url, "application/json")
                remote_ver = str(m.get("version") or "").lstrip("v")
                remote_tag = str(m.get("tag") or f"v{remote_ver}")
                remote_commit = str(m.get("commit") or "")
                remote_pub = str(m.get("published_at") or "")
                notes = str(m.get("notes") or "")
                rel_url = str(m.get("release_url") or f"https://github.com/{repo}/releases/tag/{remote_tag}")
            except Exception:
                if override_url:
                    raise
                rel = _fetch_json(api_url, "application/vnd.github+json")
                remote_tag = str(rel.get("tag_name") or "")
                remote_ver = remote_tag.lstrip("v")
                remote_pub = str(rel.get("published_at") or "")
                notes = str(rel.get("body") or "")
                rel_url = str(rel.get("html_url") or rel_url)

            newer = bool(remote_ver) and _is_remote_version_newer(remote_ver, remote_commit, remote_pub, info)
            with self._update_lock:
                self._update_state.update({
                    "status": "available" if newer else "up-to-date",
                    "availableVersion": remote_ver or None,
                    "availableTag": remote_tag or None,
                    "releaseNotes": notes,
                    "releaseUrl": rel_url,
                    "checkedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "error": None,
                    "autoUpdate": bool(self.config.get("auto_update", True)),
                })
                return {"ok": True, **dict(self._update_state)}
        except Exception as err:
            with self._update_lock:
                self._update_state.update({
                    "status": "error",
                    "checkedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "error": str(err),
                    "autoUpdate": bool(self.config.get("auto_update", True)),
                })
                return {"ok": False, **dict(self._update_state)}

    def get_config(self) -> dict[str, Any]:
        return {
            "ok": True,
            "config": dict(self.config),
            "effective_address": self.address,
            "cli_address_override": bool(self.cli_address),
            "config_path": str(CONFIG_PATH),
            "capabilities": {
                "bluetoothctl": bool(_find_bin("bluetoothctl")),
                "notify_send": bool(_find_bin("notify-send")),
                "adb": bool(_find_adb()),
                "gdbus": bool(_find_bin("gdbus")),
                "pactl": bool(_find_bin("pactl")),
                "pw_play": bool(_find_bin("pw-play") or _find_bin("paplay")),
                "playerctl": bool(_find_bin("playerctl")),
                "bluez_watchdog_active": bool(self._dbus_watchdog_active),
            },
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = dict(self.config)
        if "address" in patch:
            addr = patch["address"]
            if addr is None or addr == "":
                cfg["address"] = None
            else:
                addr_s = str(addr).strip().upper()
                if not MAC_RE.match(addr_s):
                    raise ValueError(f"Invalid Bluetooth MAC address: {addr}")
                cfg["address"] = addr_s
            if not self.cli_address:
                self.address = cfg["address"]
        if "auto_poll_seconds" in patch:
            secs = max(0, min(300, int(patch["auto_poll_seconds"])))
            cfg["auto_poll_seconds"] = secs
        if "auto_reconnect" in patch:
            cfg["auto_reconnect"] = bool(patch["auto_reconnect"])
        if "auto_update" in patch:
            cfg["auto_update"] = bool(patch["auto_update"])
            with self._update_lock:
                self._update_state["autoUpdate"] = cfg["auto_update"]
        if "bluez_dbus_watchdog" in patch:
            cfg["bluez_dbus_watchdog"] = bool(patch["bluez_dbus_watchdog"])
        if "low_battery_alert" in patch:
            cfg["low_battery_alert"] = bool(patch["low_battery_alert"])
        if "low_battery_threshold" in patch:
            cfg["low_battery_threshold"] = max(5, min(50, int(patch["low_battery_threshold"])))
        if "reapply_scene_on_reconnect" in patch:
            cfg["reapply_scene_on_reconnect"] = bool(patch["reapply_scene_on_reconnect"])
        if "startup_scene" in patch:
            val = patch["startup_scene"]
            cfg["startup_scene"] = str(val).strip() if val else None
        if "active_scene" in patch:
            cfg["active_scene"] = patch["active_scene"]
        if "auto_pause_talkthru" in patch:
            cfg["auto_pause_talkthru"] = bool(patch["auto_pause_talkthru"])
        if "keep_awake_connected" in patch:
            cfg["keep_awake_connected"] = bool(patch["keep_awake_connected"])
        if "volume_guard_enabled" in patch:
            cfg["volume_guard_enabled"] = bool(patch["volume_guard_enabled"])
        if "volume_guard_threshold" in patch:
            cfg["volume_guard_threshold"] = max(40, min(100, int(patch["volume_guard_threshold"])))
        if "volume_guard_minutes" in patch:
            cfg["volume_guard_minutes"] = max(1, min(240, int(patch["volume_guard_minutes"])))
        if "custom_scenes" in patch and isinstance(patch["custom_scenes"], list):
            cfg["custom_scenes"] = [s for s in patch["custom_scenes"] if isinstance(s, dict) and s.get("id") and s.get("name")]
        if "multipoint_devices" in patch and isinstance(patch["multipoint_devices"], list):
            cleaned_devs: list[dict[str, str]] = []
            for d in patch["multipoint_devices"][:12]:
                if not isinstance(d, dict):
                    continue
                name = str(d.get("name") or "").strip()[:48]
                if not name:
                    continue
                kind = str(d.get("kind") or "phone").strip().lower()
                if kind not in ("phone", "tablet", "laptop"):
                    kind = "phone"
                dev_id = str(d.get("id") or f"custom:{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'device'}")
                cleaned_devs.append({"id": dev_id, "name": name, "kind": kind})
            cfg["multipoint_devices"] = cleaned_devs
        self.config = save_config(cfg)
        self._vg_wake_evt.set()
        self._keep_awake_wake_evt.set()
        self._emit_event("volume_guard", {"volume_guard": self.get_volume_guard_state()})
        return self.get_config()

    def _resolve_address(self) -> str:
        if self.address and MAC_RE.match(self.address):
            return self.address
        try:
            detected = jbl.find_address()
            self.address = detected.upper()
            return self.address
        except SystemExit as err:
            raise BridgeError(
                str(err) or "No paired Tune 770NC found via bluetoothctl.",
                "not_found",
                {"devices_hint": True},
            ) from err

    def _maybe_notify_low_battery(self, pct: int | None) -> None:
        if pct is None or not self.config.get("low_battery_alert", True):
            return
        thresh = int(self.config.get("low_battery_threshold", 20))
        if pct <= thresh and not self._last_notified_low_bat:
            self._last_notified_low_bat = True
            notify_bin = _find_bin("notify-send")
            if notify_bin:
                try:
                    subprocess.Popen(
                        [
                            notify_bin,
                            "-a",
                            "Tune 770NC Control Center",
                            f"Headset battery low ({pct}%)",
                            f"JBL Tune 770NC battery is at {pct}%.",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except OSError:
                    pass
        elif pct > thresh:
            self._last_notified_low_bat = False

    def subscribe_events(self) -> queue.Queue[dict[str, Any] | None]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=64)
        with self._event_lock:
            self._event_subs.add(q)
        return q

    def unsubscribe_events(self, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._event_lock:
            self._event_subs.discard(q)

    def _emit_event(self, event_type: str, payload: dict[str, Any]) -> None:
        msg = {"event": event_type, "ts": time.time(), **payload}
        with self._event_lock:
            subs = list(self._event_subs)
        for q in subs:
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                q.put_nowait(msg)
            except queue.Full:
                pass

    def get_sleep_timer_state(self) -> dict[str, Any]:
        with self._sleep_lock:
            if self._sleep_deadline is None:
                return {
                    "active": False,
                    "remaining_seconds": 0,
                    "total_seconds": 0,
                    "pause_media": self._sleep_pause_media,
                }
            rem = max(0, int(math.ceil(self._sleep_deadline - time.monotonic())))
            return {
                "active": True,
                "remaining_seconds": rem,
                "total_seconds": self._sleep_total_seconds,
                "pause_media": self._sleep_pause_media,
            }

    def get_find_ping_state(self) -> dict[str, Any]:
        with self._finder_lock:
            return dict(self._finder_state)

    def start_find_ping(self, duration_seconds: float = 20.0, ramp: bool = True) -> dict[str, Any]:
        dur = max(4.0, min(60.0, float(duration_seconds)))
        self.stop_find_ping()
        with self._finder_lock:
            self._finder_stop_evt.clear()
            sink_info = _inspect_bt_sink(self.address) if not self.demo else {"sink": "demo.tune770nc", "volume_pct": 50}
            sink = sink_info.get("sink")
            start_vol = sink_info.get("volume_pct") if sink_info.get("volume_pct") is not None else 45
            self._finder_state = {
                "active": True,
                "elapsed_seconds": 0,
                "total_seconds": int(round(dur)),
                "volume_pct": max(35, min(100, start_vol)),
                "target_sink": sink,
                "method": "demo" if self.demo else "a2dp",
            }
            t = threading.Thread(
                target=self._run_find_ping,
                args=(dur, bool(ramp)),
                name="find-my-ping",
                daemon=True,
            )
            self._finder_thread = t
            t.start()
        st = self.get_find_ping_state()
        self._emit_event("find_ping", {"find_ping": st})
        return {"ok": True, "find_ping": st}

    def stop_find_ping(self) -> dict[str, Any]:
        self._finder_stop_evt.set()
        proc = self._finder_proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        t = self._finder_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        with self._finder_lock:
            self._finder_state["active"] = False
            self._finder_state["elapsed_seconds"] = 0
            st = dict(self._finder_state)
        self._emit_event("find_ping", {"find_ping": st})
        return {"ok": True, "find_ping": st}

    def _run_find_ping(self, duration: float, ramp: bool) -> None:
        race_used = False
        if not self.demo:
            try:
                with self._conn_lock:
                    dev = self._dev
                if dev is not None:
                    res = self._with_headset(lambda d: d.find_me(True, True, True))
                    race_used = bool(res.get("supported"))
            except Exception:
                race_used = False

        wav_path: str | None = None
        orig_sink: str | None = None
        orig_vol: int | None = None
        orig_mute = False
        sink_info = _inspect_bt_sink(self.address) if not self.demo else {"sink": "demo.tune770nc", "volume_pct": 50, "mute": False}
        orig_sink = sink_info.get("sink")
        orig_vol = sink_info.get("volume_pct")
        orig_mute = bool(sink_info.get("mute"))
        method = ("demo" if self.demo else ("race+a2dp" if race_used else "a2dp"))

        player = _find_bin("pw-play") or _find_bin("paplay")
        if not self.demo and player:
            with tempfile.NamedTemporaryFile("wb", suffix=".wav", delete=False) as tf:
                tf.write(_get_locator_wav_bytes())
                wav_path = tf.name

        t0 = time.monotonic()
        ramp_steps = (40, 58, 76, 92) if ramp else (75, 75, 75, 75)
        last_step = -1
        try:
            while not self._finder_stop_evt.is_set() and not self._stop_evt.is_set():
                elapsed = time.monotonic() - t0
                if elapsed >= duration:
                    break
                step_idx = min(len(ramp_steps) - 1, int(elapsed // max(2.0, duration / len(ramp_steps))))
                target_vol = max(orig_vol or 0, ramp_steps[step_idx]) if ramp else ramp_steps[0]
                target_vol = max(25, min(100, target_vol))
                if step_idx != last_step:
                    last_step = step_idx
                    if not self.demo and orig_sink:
                        _set_sink_volume(orig_sink, target_vol, unmute=True)
                with self._finder_lock:
                    self._finder_state = {
                        "active": True,
                        "elapsed_seconds": int(elapsed),
                        "total_seconds": int(round(duration)),
                        "volume_pct": target_vol,
                        "target_sink": orig_sink,
                        "method": method,
                    }
                    cur_st = dict(self._finder_state)
                self._emit_event("find_ping", {"find_ping": cur_st})

                if not self.demo and player and wav_path:
                    cmd = [player]
                    if orig_sink:
                        if os.path.basename(player) == "pw-play":
                            cmd += ["--target", orig_sink]
                        else:
                            cmd += [f"--device={orig_sink}"]
                    cmd.append(wav_path)
                    try:
                        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
                        self._finder_proc = proc
                        while proc.poll() is None:
                            if self._finder_stop_evt.is_set() or self._stop_evt.is_set() or (time.monotonic() - t0) >= duration:
                                proc.terminate()
                                break
                            time.sleep(0.15)
                        proc.wait(timeout=1.0)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                    finally:
                        self._finder_proc = None
                else:
                    if self._finder_stop_evt.wait(0.8) or self._stop_evt.is_set():
                        break
        finally:
            if not self.demo and orig_sink and orig_vol is not None:
                _set_sink_volume(orig_sink, orig_vol, unmute=False)
                if orig_mute:
                    pactl = _find_bin("pactl")
                    if pactl:
                        try:
                            subprocess.run([pactl, "set-sink-mute", orig_sink, "1"], capture_output=True, timeout=1.5, check=False)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
            if race_used and not self.demo:
                try:
                    self._with_headset(lambda d: d.find_me(False, False, False))
                except Exception:
                    pass
            if wav_path:
                try:
                    os.unlink(wav_path)
                except OSError:
                    pass
            with self._finder_lock:
                self._finder_state["active"] = False
                self._finder_state["elapsed_seconds"] = 0
                cur_st = dict(self._finder_state)
            self._emit_event("find_ping", {"find_ping": cur_st})

    def get_volume_guard_state(self) -> dict[str, Any]:
        with self._vg_lock:
            enabled = bool(self.config.get("volume_guard_enabled", True))
            thresh = int(self.config.get("volume_guard_threshold", 75))
            limit_min = int(self.config.get("volume_guard_minutes", 60))
            vol = self._demo_vg_vol if self.demo else self._vg_vol_pct
            playing = True if self.demo else self._vg_playing
            over = bool(enabled and playing and vol is not None and vol > thresh)
            return {
                "enabled": enabled,
                "threshold_pct": thresh,
                "limit_minutes": limit_min,
                "limit_seconds": limit_min * 60,
                "exposure_seconds": int(round(self._vg_exposure_secs)),
                "current_volume_pct": vol,
                "playing": playing,
                "over_threshold": over,
                "alerted": self._vg_alerted,
                "sink": "demo.tune770nc" if self.demo else self._vg_sink,
            }

    def reset_volume_guard(self, simulate_volume_pct: int | None = None) -> dict[str, Any]:
        with self._vg_lock:
            self._vg_exposure_secs = 0.0
            self._vg_cool_secs = 0.0
            self._vg_alerted = False
            if self.demo and simulate_volume_pct is not None:
                self._demo_vg_vol = max(0, min(100, int(simulate_volume_pct)))
        st = self.get_volume_guard_state()
        self._emit_event("volume_guard", {"volume_guard": st})
        return {"ok": True, "volume_guard": st}

    def trigger_volume_guard_test(self, volume_pct: int | None = None) -> dict[str, Any]:
        """Demo/diagnostic helper that simulates hitting the continuous high-volume threshold."""
        with self._vg_lock:
            thresh = int(self.config.get("volume_guard_threshold", 75))
            limit_min = int(self.config.get("volume_guard_minutes", 60))
            if self.demo and volume_pct is not None:
                self._demo_vg_vol = max(0, min(100, int(volume_pct)))
            self._vg_exposure_secs = float(limit_min * 60)
            self._vg_alerted = True
        notify_bin = _find_bin("notify-send")
        if notify_bin:
            try:
                subprocess.Popen(
                    [
                        notify_bin,
                        "-a",
                        "Tune 770NC Control Center",
                        f"High listening volume ({thresh}%+)",
                        f"Audio has played above {thresh}% for {limit_min} min. Consider lowering volume.",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                pass
        st = self.get_volume_guard_state()
        self._emit_event("volume_guard", {"volume_guard": st})
        self._emit_event("volume_guard_alert", {"volume_guard": st})
        return {"ok": True, "volume_guard": st}

    def _volume_guard_loop(self) -> None:
        last_t = time.monotonic()
        while not self._stop_evt.is_set():
            self._vg_wake_evt.wait(5.0)
            self._vg_wake_evt.clear()
            if self._stop_evt.is_set():
                return
            now = time.monotonic()
            dt = max(0.0, min(15.0, now - last_t))
            last_t = now

            if self.demo:
                with self._vg_lock:
                    enabled = bool(self.config.get("volume_guard_enabled", True))
                    thresh = int(self.config.get("volume_guard_threshold", 75))
                    limit_secs = int(self.config.get("volume_guard_minutes", 60)) * 60
                    over = enabled and self._demo_vg_vol > thresh
                    if over:
                        self._vg_cool_secs = 0.0
                        self._vg_exposure_secs += dt
                    elif self._vg_exposure_secs > 0:
                        self._vg_cool_secs += dt
                        if self._vg_cool_secs >= 120.0:
                            self._vg_exposure_secs = 0.0
                            self._vg_alerted = False
                    should_nudge = over and self._vg_exposure_secs >= limit_secs and not self._vg_alerted
                    if should_nudge:
                        self._vg_alerted = True
                if should_nudge:
                    st = self.get_volume_guard_state()
                    self._emit_event("volume_guard", {"volume_guard": st})
                    self._emit_event("volume_guard_alert", {"volume_guard": st})
                continue

            info = _inspect_bt_sink(self.address)
            playing = info["state"] == "RUNNING" and not info["mute"]
            vol = info["volume_pct"]
            with self._finder_lock:
                pinging = bool(self._finder_state.get("active"))

            changed = False
            should_nudge = False
            with self._vg_lock:
                if self._vg_vol_pct != vol or self._vg_playing != playing or self._vg_sink != info["sink"]:
                    changed = True
                self._vg_vol_pct = vol
                self._vg_playing = playing
                self._vg_sink = info["sink"]
                enabled = bool(self.config.get("volume_guard_enabled", True))
                thresh = int(self.config.get("volume_guard_threshold", 75))
                limit_min = int(self.config.get("volume_guard_minutes", 60))
                limit_secs = limit_min * 60
                if enabled and not pinging and playing and vol is not None and vol > thresh:
                    self._vg_cool_secs = 0.0
                    self._vg_exposure_secs += dt
                    if (now - self._vg_last_emit) >= 15.0:
                        changed = True
                    if self._vg_exposure_secs >= limit_secs and not self._vg_alerted:
                        self._vg_alerted = True
                        should_nudge = True
                elif self._vg_exposure_secs > 0:
                    self._vg_cool_secs += dt
                    if self._vg_cool_secs >= 120.0:
                        self._vg_exposure_secs = 0.0
                        self._vg_alerted = False
                        changed = True
            if should_nudge:
                self._vg_last_emit = now
                notify_bin = _find_bin("notify-send")
                if notify_bin:
                    try:
                        subprocess.Popen(
                            [
                                notify_bin,
                                "-a",
                                "Tune 770NC Control Center",
                                f"High listening volume ({thresh}%+)",
                                f"Continuous high-volume audio for {limit_min} min. Consider lowering volume.",
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    except OSError:
                        pass
                st = self.get_volume_guard_state()
                self._emit_event("volume_guard", {"volume_guard": st})
                self._emit_event("volume_guard_alert", {"volume_guard": st})
            elif changed:
                self._vg_last_emit = now
                self._emit_event("volume_guard", {"volume_guard": self.get_volume_guard_state()})

    def _handle_anc_transition(self, next_mode: str | None, source: str = "ui", initialize_only: bool = False) -> None:
        if next_mode not in ("on", "off", "ambient", "talkthru"):
            return
        action: str | None = None
        players: list[str] = []
        with self._media_lock:
            prev = self._last_anc_mode
            self._last_anc_mode = next_mode
            if initialize_only or prev == next_mode:
                return
            if not self.config.get("auto_pause_talkthru", True):
                return
            if next_mode == "talkthru" and prev != "talkthru":
                action = "pause"
            elif prev == "talkthru" and next_mode != "talkthru" and self._talkthru_paused_players:
                action = "resume"
                players = list(self._talkthru_paused_players)
                self._talkthru_paused_players = []
        if action is None:
            return

        def _worker() -> None:
            if action == "pause":
                if self.demo:
                    with self._media_lock:
                        self._talkthru_paused_players = ["demo:media"]
                    self._emit_event("talkthru_media", {"action": "paused", "players": ["Demo Player"], "source": source})
                    return
                paused = _pause_active_players()
                if paused:
                    with self._media_lock:
                        self._talkthru_paused_players = paused
                    names = [p.split(":", 1)[-1].replace("org.mpris.MediaPlayer2.", "") for p in paused]
                    self._emit_event("talkthru_media", {"action": "paused", "players": names, "source": source})
            elif action == "resume":
                if self.demo:
                    self._emit_event("talkthru_media", {"action": "resumed", "players": ["Demo Player"], "source": source})
                    return
                resumed = _resume_paused_players(players)
                if resumed:
                    names = [p.replace("org.mpris.MediaPlayer2.", "") for p in resumed]
                    self._emit_event("talkthru_media", {"action": "resumed", "players": names, "source": source})

        threading.Thread(target=_worker, name="talkthru-media", daemon=True).start()

    def _resolve_startup_scene_patch(self) -> tuple[str, dict[str, Any]] | None:
        scene_id = self.config.get("startup_scene") or (
            self.config.get("active_scene") if self.config.get("reapply_scene_on_reconnect") else None
        )
        if not scene_id:
            return None
        sid = str(scene_id)
        if sid in BUILTIN_SCENES:
            return sid, dict(BUILTIN_SCENES[sid])
        for sc in self.config.get("custom_scenes", []):
            if isinstance(sc, dict) and sc.get("id") == sid and isinstance(sc.get("p"), dict):
                return sid, dict(sc["p"])
        return None

    def _apply_startup_scene_if_needed(self) -> None:
        if self._scene_applied_for_conn:
            return
        resolved = self._resolve_startup_scene_patch()
        self._scene_applied_for_conn = True
        if not resolved:
            return
        sid, patch = resolved
        try:
            self.apply_scene(patch)
            self.get_status()
            self._emit_event("scene_applied", {"scene": sid, "reason": "autoconnect"})
        except Exception:
            pass

    def _dbus_watchdog_loop(self) -> None:
        gdbus = _find_bin("gdbus")
        if not gdbus:
            self._dbus_watchdog_active = False
            return
        mac_re = re.compile(r"/dev_([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})\b")
        while not self._stop_evt.is_set():
            try:
                proc = subprocess.Popen(
                    [gdbus, "monitor", "--system", "--dest", "org.bluez"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
                self._dbus_proc = proc
                self._dbus_watchdog_active = True
                cur_mac: str | None = None
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if self._stop_evt.is_set():
                        break
                    line = raw_line.strip()
                    if not line:
                        continue
                    mm = mac_re.search(line)
                    if mm:
                        cur_mac = mm.group(1).replace("_", ":").upper()
                    if not cur_mac:
                        continue
                    if self.address and cur_mac != self.address.upper():
                        continue
                    if not self.address:
                        info = get_bluetooth_info(cur_mac)
                        if not info or not info.get("is_tune_770nc"):
                            continue
                        self.address = cur_mac
                    if not self.config.get("bluez_dbus_watchdog", True):
                        continue
                    if "'Connected': <true>" in line or "'ServicesResolved': <true>" in line:
                        if time.monotonic() >= self._reconnect_cooldown_until:
                            self._need_connect_sync = True
                            self._emit_event("bluez_connected", {"address": cur_mac})
                            # Brief pause lets Airoha SPP channel 21 initialize right after ACL link-up
                            time.sleep(0.45)
                            self._wake_evt.set()
                    elif "'Connected': <false>" in line:
                        self._scene_applied_for_conn = False
                        self._drop_connection()
                        with self._state_lock:
                            if self._live_state:
                                self._live_state["connected"] = False
                        with self._media_lock:
                            self._last_anc_mode = None
                        self._emit_event("connection", {"connected": False, "address": cur_mac, "reason": "bluez_disconnected"})
            except OSError:
                pass
            finally:
                self._dbus_watchdog_active = False
                proc = self._dbus_proc
                self._dbus_proc = None
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.0)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            if self._stop_evt.wait(2.0):
                break

    def _current_host_summary(self) -> dict[str, str]:
        return {
            "id": self._active_host_id,
            "name": self._active_host_name,
            "kind": self._active_host_kind,
        }

    def event_snapshot(self) -> dict[str, Any]:
        sleep = self.get_sleep_timer_state()
        ping = self.get_find_ping_state()
        vg = self.get_volume_guard_state()
        host_info = self._current_host_summary()
        if self.demo:
            with self._state_lock:
                snap = dict(self._demo_state)
            snap["sleep_timer"] = sleep
            snap["find_ping"] = ping
            snap["volume_guard"] = vg
            snap["bluez_watchdog"] = False
            snap["keep_awake_connected"] = bool(self.config.get("keep_awake_connected", True))
            snap["active_audio_host"] = host_info
            return {"event": "snapshot", **snap}
        with self._state_lock:
            snap = dict(self._live_state)
        snap["sleep_timer"] = sleep
        snap["find_ping"] = ping
        snap["volume_guard"] = vg
        snap["bluez_watchdog"] = self._dbus_watchdog_active
        snap["keep_awake_connected"] = bool(self.config.get("keep_awake_connected", True))
        snap["active_audio_host"] = host_info
        snap.setdefault("demo", False)
        snap.setdefault("connected", self._dev is not None)
        snap.setdefault("address", self.address)
        return {"event": "snapshot", **snap}

    def start(self) -> None:
        """Start background keeper, BlueZ D-Bus watchdog, and listening volume guard."""
        self._stop_evt.clear()
        if self._vg_thread is None or not self._vg_thread.is_alive():
            self._vg_thread = threading.Thread(target=self._volume_guard_loop, name="volume-guard", daemon=True)
            self._vg_thread.start()
        if self.demo:
            return
        if self.reclaim_bridge:
            other_pids = _find_other_bridge_pids()
            if other_pids:
                _terminate_bridge_pids(other_pids)
        if self._keeper_thread is None or not self._keeper_thread.is_alive():
            self._keeper_thread = threading.Thread(target=self._keeper_loop, name="rfcomm-keeper", daemon=True)
            self._keeper_thread.start()
        if self._dbus_thread is None or not self._dbus_thread.is_alive():
            self._dbus_thread = threading.Thread(target=self._dbus_watchdog_loop, name="bluez-dbus-watch", daemon=True)
            self._dbus_thread.start()
        if self._keep_awake_thread is None or not self._keep_awake_thread.is_alive():
            self._keep_awake_thread = threading.Thread(target=self._keep_awake_loop, name="a2dp-keep-awake", daemon=True)
            self._keep_awake_thread.start()

    def stop(self) -> None:
        """Cleanly stop RFCOMM, BlueZ D-Bus monitor, find ping, volume guard, keep-awake, and SSE clients."""
        self._stop_evt.set()
        self._wake_evt.set()
        self._vg_wake_evt.set()
        self._keep_awake_wake_evt.set()
        with self._sleep_lock:
            self._sleep_deadline = None
            self._sleep_gen += 1
        for proc in (self._dbus_proc, self._keep_awake_proc):
            if proc is not None:
                try:
                    proc.terminate()
                except OSError:
                    pass
        self.stop_find_ping()
        self._drop_connection()
        self.audio.stop()
        with self._event_lock:
            subs = list(self._event_subs)
        for q in subs:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass
        for th in (self._keeper_thread, self._dbus_thread, self._vg_thread, self._keep_awake_thread):
            if th is not None and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=1.5)

    def _drop_connection(self) -> None:
        with self._conn_lock:
            tx = self._transport
            sock = self._sock
            self._transport = None
            self._sock = None
            self._dev = None
        if tx is not None:
            tx.close()
        elif sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _on_transport_disconnect(self, err: Optional[Exception]) -> None:
        with self._conn_lock:
            self._transport = None
            self._sock = None
            self._dev = None
        with self._state_lock:
            if self._live_state:
                self._live_state["connected"] = False
        if not self._stop_evt.is_set():
            self._emit_event("connection", {"connected": False, "error": str(err) if err else "disconnected"})
            self._wake_evt.set()

    def _on_race_notify(self, kind: int, opcode: int, payload: bytes) -> None:
        ev = jbl.parse_race_notification(kind, opcode, payload)
        if not ev:
            return
        etype = ev.get("type")
        if etype == "anc" and ev.get("anc"):
            with self._state_lock:
                self._live_state["anc"] = ev["anc"]
            self._emit_event("anc", {"anc": ev["anc"], "mode": ev["mode"], "code": ev["code"]})
            self._handle_anc_transition(ev["anc"], source="earcup")
        elif etype == "battery":
            pct = int(ev["battery"])
            with self._state_lock:
                self._live_state["battery"] = pct
            self._maybe_notify_low_battery(pct)
            self._emit_event("battery", {"battery": pct})
        elif etype == "eq":
            if self._eq_writing:
                return
            with self._state_lock:
                eq_cur = dict(self._live_state.get("eq") or {})
                eq_cur["enabled"] = ev["index"] != 0
                eq_cur["index"] = ev["index"]
                if "preset" in ev:
                    eq_cur["preset"] = ev["preset"]
                if "bands" in ev:
                    eq_cur["bands"] = ev["bands"]
                    eq_cur["has_data"] = bool(ev["bands"])
                self._live_state["eq"] = eq_cur
            self._emit_event("eq", {"eq": eq_cur})
        elif etype == "voiceaware":
            with self._state_lock:
                va = dict(self._live_state.get("voiceaware") or {"enabled": False, "level": "low"})
                if "enabled" in ev:
                    va["enabled"] = bool(ev["enabled"])
                if ev.get("level"):
                    va["level"] = ev["level"]
                self._live_state["voiceaware"] = va
            self._emit_event("voiceaware", {"voiceaware": va})

    def _keep_awake_interval_seconds(self) -> float:
        with self._state_lock:
            ao = dict(self._live_state.get("auto_off") or {})
        if ao.get("enabled") and int(ao.get("seconds") or 0) > 0:
            return max(18.0, min(45.0, float(ao["seconds"]) * 0.45))
        return 45.0

    def _keep_awake_loop(self) -> None:
        """Send brief silent A2DP pulses when connected and idle so Auto Power Off does not fire."""
        wav_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile("wb", suffix=".wav", delete=False) as tf:
                tf.write(_get_keepalive_wav_bytes())
                wav_path = tf.name
        except OSError:
            wav_path = None

        try:
            while not self._stop_evt.is_set():
                if not self.config.get("keep_awake_connected", True) or self._manual_handoff_phone:
                    self._keep_awake_wake_evt.wait(5.0)
                    self._keep_awake_wake_evt.clear()
                    continue
                with self._conn_lock:
                    connected = self._dev is not None and self._transport is not None and not self._transport._closed
                with self._finder_lock:
                    pinging = bool(self._finder_state.get("active"))
                if not connected or pinging:
                    self._keep_awake_wake_evt.wait(5.0)
                    self._keep_awake_wake_evt.clear()
                    continue

                interval = self._keep_awake_interval_seconds()
                elapsed = time.monotonic() - self._last_keep_awake_at
                if elapsed < interval:
                    self._keep_awake_wake_evt.wait(min(5.0, interval - elapsed))
                    self._keep_awake_wake_evt.clear()
                    continue

                player = _find_bin("pw-play") or _find_bin("paplay")
                sink_info = _inspect_bt_sink(self.address)
                sink = sink_info.get("sink")
                if sink_info.get("state") == "RUNNING":
                    self._last_keep_awake_at = time.monotonic()
                    continue
                if player and wav_path and sink and not any(tok in sink.lower() for tok in ("headset", "hfp", "hsp")):
                    cmd = [player, "--target" if os.path.basename(player) == "pw-play" else f"--device={sink}"]
                    if os.path.basename(player) == "pw-play":
                        cmd.append(sink)
                    cmd.append(wav_path)
                    try:
                        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
                        self._keep_awake_proc = proc
                        proc.wait(timeout=3.0)
                    except (OSError, subprocess.TimeoutExpired):
                        if self._keep_awake_proc is not None:
                            try:
                                self._keep_awake_proc.kill()
                            except OSError:
                                pass
                    finally:
                        self._keep_awake_proc = None
                self._last_keep_awake_at = time.monotonic()
        finally:
            if wav_path:
                try:
                    os.unlink(wav_path)
                except OSError:
                    pass

    def _keeper_loop(self) -> None:
        backoff = 2.0
        while not self._stop_evt.is_set():
            if self._manual_handoff_phone:
                self._wake_evt.wait(2.0)
                self._wake_evt.clear()
                continue
            now = time.monotonic()
            if now < self._reconnect_cooldown_until:
                wait_s = min(1.0, self._reconnect_cooldown_until - now)
                self._wake_evt.wait(wait_s)
                self._wake_evt.clear()
                continue
            with self._conn_lock:
                has_dev = self._dev is not None and self._transport is not None and not self._transport._closed
            if has_dev:
                self._wake_evt.wait(3.0)
                self._wake_evt.clear()
                backoff = 2.0
                continue
            try:
                self._ensure_connected()
                backoff = 2.0
                self._last_conn_error = None
                self._emit_event("connection", {"connected": True, "address": self.address})
                if self._need_connect_sync:
                    self._need_connect_sync = False
                    try:
                        self.get_status()
                    except Exception:
                        pass
                    self._apply_startup_scene_if_needed()
                    self._emit_event("snapshot", self.event_snapshot())
            except BridgeError as err:
                err_info = {"error_code": err.error_code, "error": str(err)}
                if err_info != self._last_conn_error:
                    self._last_conn_error = err_info
                    self._emit_event("connection", {"connected": False, **err_info})
                self._wake_evt.wait(backoff)
                self._wake_evt.clear()
                backoff = min(12.0, backoff * 1.5)
            except Exception:
                self._wake_evt.wait(backoff)
                self._wake_evt.clear()
                backoff = min(12.0, backoff * 1.5)

    def _ensure_connected(self) -> jbl.JBL770NC:
        with self._conn_lock:
            if self._dev is not None and self._transport is not None and not self._transport._closed:
                return self._dev
            addr = self._resolve_address()
            last_err: OSError | None = None
            reclaimed_once = False
            for attempt in range(3):
                sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
                sock.settimeout(8)
                try:
                    sock.connect((addr, jbl.CHANNEL))
                except OSError as err:
                    sock.close()
                    last_err = err
                    if err.errno in (errno.EAGAIN, errno.EBUSY):
                        if err.errno == errno.EBUSY and self.reclaim_bridge and not reclaimed_once:
                            reclaimed_once = True
                            other_pids = _find_other_bridge_pids()
                            if other_pids:
                                _terminate_bridge_pids(other_pids)
                                continue
                        if attempt < 2:
                            time.sleep(0.35 * (attempt + 1))
                            continue
                    info = get_bluetooth_info(addr)
                    if info and info["paired"] and not info["connected"]:
                        raise BridgeError(
                            f"{info['name']} ({addr}) is paired but Bluetooth is disconnected.",
                            "not_connected",
                            {"device": info},
                        ) from err
                    if err.errno == errno.ECONNREFUSED:
                        raise BridgeError(
                            f"RFCOMM channel {jbl.CHANNEL} refused by {addr}. "
                            "Force-stop the JBL app on your phone (adb shell am force-stop jbl.stc.com) and retry.",
                            "busy",
                            {"address": addr, "device": info, "errno": errno.ECONNREFUSED},
                        ) from err
                    if err.errno == errno.EBUSY:
                        other_pids = _find_other_bridge_pids()
                        if other_pids:
                            msg = f"Another local JBL bridge (PID {', '.join(map(str, other_pids))}) is holding RFCOMM channel {jbl.CHANNEL}."
                        else:
                            msg = f"RFCOMM channel {jbl.CHANNEL} on {addr} is busy ([Errno 16] Device or resource busy). Another app or Bluetooth link holds the socket."
                        raise BridgeError(
                            msg,
                            "busy",
                            {
                                "address": addr,
                                "device": info,
                                "errno": errno.EBUSY,
                                "local_busy": bool(other_pids),
                                "other_pids": other_pids,
                            },
                        ) from err
                    if err.errno in (errno.ENOTCONN, errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT):
                        raise BridgeError(
                            f"Headset {addr} unreachable ({err.strerror or err}).",
                            "not_connected" if (info and info["paired"]) else "not_found",
                            {"address": addr, "device": info},
                        ) from err
                    raise BridgeError(f"Bluetooth error with {addr}: {err}", "bt_error", {"address": addr}) from err
                sock.settimeout(0.5)
                tx = jbl.RaceTransport(
                    sock,
                    raw=self.raw,
                    on_notify=self._on_race_notify,
                    on_disconnect=self._on_transport_disconnect,
                )
                tx.start_reader()
                dev = jbl.JBL770NC(tx)
                self._sock = sock
                self._transport = tx
                self._dev = dev
                self._reconnect_cooldown_until = 0.0
                return dev
            raise BridgeError(f"Bluetooth error with {addr}: {last_err}", "bt_error", {"address": addr})

    def _with_headset(self, fn: Callable[[jbl.JBL770NC], Any]) -> Any:
        with self._req_lock:
            last_err: Exception | None = None
            for attempt in range(2):
                dev = self._ensure_connected()
                try:
                    return fn(dev)
                except (ConnectionError, OSError) as err:
                    last_err = err
                    self._drop_connection()
                    if attempt == 0:
                        continue
            addr = self.address or "?"
            raise BridgeError(f"Bluetooth connection lost with {addr}: {last_err}", "not_connected", {"address": addr})

    def _read_eq_curve_from_dev(self, dev: jbl.JBL770NC, slot: int | None = None) -> dict[str, Any]:
        return dev.get_eq_curve(slot)

    def get_status(self) -> dict[str, Any]:
        if self.demo:
            with self._state_lock:
                st = dict(self._demo_state)
            self._handle_anc_transition(st.get("anc"), source="sync", initialize_only=True)
            st["sleep_timer"] = self.get_sleep_timer_state()
            st["find_ping"] = self.get_find_ping_state()
            st["volume_guard"] = self.get_volume_guard_state()
            st["bluez_watchdog"] = False
            st["keep_awake_connected"] = bool(self.config.get("keep_awake_connected", True))
            st["active_audio_host"] = self._current_host_summary()
            return st

        def _read(dev: jbl.JBL770NC) -> dict[str, Any]:
            anc = dev.get_anc_mode()
            anc_code_to_key = jbl.ANC_CODE_TO_KEY
            amb = dev.get_ambient_level()
            bat = dev.get_battery()
            eq = dev.get_eq_preset()
            eq_curve = self._read_eq_curve_from_dev(dev, eq["index"] if eq else 0)
            va = dev.get_voiceaware()
            sav = dev.get_smart_av()
            bal = dev.get_lr_balance()
            ai = dev.get_voice_assistant()
            vp = dev.get_voice_prompts()
            le = dev.get_le_audio()
            mv = dev.get_max_volume()
            ao = dev.get_auto_off()
            col = dev.get_device_color()
            sn = dev.get_serial_number()

            bat_pct = bat["percent"] if bat else None
            self._maybe_notify_low_battery(bat_pct)

            vp_key = "voice"
            if vp:
                if vp["lang_index"] == 0xFF:
                    vp_key = "tone"
                elif vp["lang_index"] is None:
                    vp_key = "off"

            status = {
                "ok": True,
                "connected": True,
                "demo": False,
                "address": self.address,
                "battery": bat_pct,
                "anc": anc_code_to_key.get(anc["code"], "on") if anc else None,
                "ambient_level": amb["level"] if amb else 0,
                "voiceaware": {
                    "enabled": bool(va["enabled"]) if va and va["enabled"] is not None else False,
                    "level": va["level_name"] if va and va["level_name"] in ("low", "mid", "high") else "low",
                },
                "smart_av": {
                    "mode": sav["mode"] if sav and sav.get("mode") in ("audio", "video") else "audio",
                    "aac": sav.get("aac") if sav else None,
                    "sbc": sav.get("sbc") if sav else None,
                    "latency": sav.get("latency") if sav else None,
                    "latency2": sav.get("latency2") if sav else None,
                },
                "balance": {
                    "enabled": bool(bal["enabled"]) if bal else False,
                    "offset": bal["offset"] if bal else 0,
                    "level": bal["level"] if bal else 100,
                },
                "eq": {
                    "enabled": bool(eq and eq["index"] != 0),
                    "index": eq["index"] if eq else 0,
                    "preset": eq_curve["preset"] if eq and eq["index"] != 0 else "off",
                    "nvkey": eq_curve["nvkey"],
                    "coef_nvkey": eq_curve["coef_nvkey"],
                    "has_data": eq_curve["has_data"],
                    "bands": eq_curve["bands"],
                },
                "assistant": ai["name"] if ai and ai["name"] in jbl.AI_MODES else "native",
                "voice_prompts": vp_key,
                "le_audio": bool(le["enabled"]) if le and le["enabled"] is not None else False,
                "max_volume": bool(mv["enabled"]) if mv else False,
                "auto_off": {
                    "enabled": bool(ao["enabled"]) if ao else False,
                    "minutes": ao["minutes"] if ao else 30,
                    "seconds": ao["seconds"] if ao else 1800,
                },
                "sleep_timer": self.get_sleep_timer_state(),
                "find_ping": self.get_find_ping_state(),
                "volume_guard": self.get_volume_guard_state(),
                "bluez_watchdog": self._dbus_watchdog_active,
                "keep_awake_connected": bool(self.config.get("keep_awake_connected", True)),
                "color_id": col["color_id"] if col else None,
                "serial": sn["serial"] if sn else None,
                "hw_version": sn.get("hw_version") if sn else None,
                "active_audio_host": self._current_host_summary(),
            }
            self._handle_anc_transition(status["anc"], source="sync", initialize_only=True)
            with self._state_lock:
                self._live_state = dict(status)
            return status

        return self._with_headset(_read)

    def connect_bluetooth(self, address: str | None = None, persist: bool = True) -> dict[str, Any]:
        self._manual_handoff_phone = False
        self._active_host_id = "pc"
        self._active_host_name = socket.gethostname() or "This PC"
        self._active_host_kind = "pc"
        self._reconnect_cooldown_until = 0.0
        if self.demo:
            if address:
                self._demo_state["address"] = address
            return self.get_status()
        target = (address or self.address or "").strip().upper()
        if target:
            if not MAC_RE.match(target):
                raise ValueError(f"Invalid Bluetooth MAC address: {target}")
            self.address = target
            if persist and not self.cli_address:
                self.config = save_config({**self.config, "address": target})
        else:
            target = self._resolve_address()
        info = get_bluetooth_info(target)
        if info and not info["connected"]:
            rc, out = _run_btctl(["connect", target], timeout=12.0)
            if rc != 0 and "Connection successful" not in out:
                raise BridgeError(
                    f"Could not connect to {info['name']} ({target}). Make sure the headset is powered on.",
                    "not_connected",
                    {"device": info, "bt_output": out.strip()},
                )
            time.sleep(0.8)
        return self.get_status()

    def disconnect_bluetooth(self, address: str | None = None) -> dict[str, Any]:
        self._reconnect_cooldown_until = time.monotonic() + 6.0
        self._drop_connection()
        if self.demo:
            return {"ok": True}
        target = (address or self.address or "").strip().upper()
        if not target:
            return {"ok": True}
        _run_btctl(["disconnect", target], timeout=8.0)
        return {"ok": True, "address": target}

    def reclaim_local_bridge(self) -> dict[str, Any]:
        """Terminate stale local JBL bridge processes holding RFCOMM and retry."""
        if self.demo:
            return {"ok": True, "reclaimed_pids": []}
        other_pids = _find_other_bridge_pids()
        reclaimed = _terminate_bridge_pids(other_pids) if other_pids else []
        self._reconnect_cooldown_until = 0.0
        self._wake_evt.set()
        return {"ok": True, "reclaimed_pids": reclaimed}

    def adb_force_stop(self) -> dict[str, Any]:
        adb_bin = _find_adb()
        if not adb_bin:
            raise BridgeError("adb is not installed on this machine.", "adb_missing")
        try:
            proc = subprocess.run(
                [adb_bin, "shell", "am", "force-stop", "jbl.stc.com"],
                capture_output=True,
                text=True,
                timeout=6,
            )
            if proc.returncode != 0:
                msg = (proc.stderr or proc.stdout or "No Android device authorized over ADB.").strip()
                return {"ok": False, "error": msg}
            time.sleep(1.5)
            self._wake_evt.set()
            return {"ok": True, "message": "Stopped JBL Headphones app on Android phone."}
        except (OSError, subprocess.TimeoutExpired) as err:
            return {"ok": False, "error": str(err)}

    def _build_hosts_list(
        self,
        phones: list[dict[str, Any]],
        pc_name: str,
        headset_conn: bool,
        a2dp_active: bool,
    ) -> list[dict[str, Any]]:
        """Assemble unified list of audio host devices for multipoint switching."""
        saved_custom = self.config.get("multipoint_devices") or []
        candidates: list[dict[str, Any]] = []
        seen_names: set[str] = set()

        pc_active = (not self._manual_handoff_phone) and headset_conn and a2dp_active
        pc_item = {
            "id": "pc",
            "name": pc_name,
            "kind": "pc",
            "is_pc": True,
            "active": False,
            "connected": headset_conn,
            "removable": False,
            "subtitle": "Audio & controls active" if pc_active else ("Controls connected · Idle" if headset_conn else "Disconnected"),
            "source": "pc",
        }
        candidates.append(pc_item)
        seen_names.add(pc_name.lower())

        for idx, ph in enumerate(phones):
            pname = str(ph.get("name") or f"Phone {idx + 1}").strip()
            pid = str(ph.get("id") or f"phone:{ph.get('address') or idx}")
            pkind = str(ph.get("kind") or "phone")
            if pname.lower() in seen_names:
                continue
            seen_names.add(pname.lower())
            kind_lbl = "Tablet" if pkind == "tablet" else ("Laptop" if pkind == "laptop" else "Phone")
            candidates.append({
                "id": pid,
                "name": pname,
                "kind": pkind,
                "is_pc": False,
                "active": False,
                "connected": True,
                "removable": False,
                "address": ph.get("address"),
                "subtitle": f"{kind_lbl} · Multipoint ready",
                "source": ph.get("source", "bluez"),
            })

        for idx, item in enumerate(saved_custom):
            if not isinstance(item, dict):
                continue
            cname = str(item.get("name") or "").strip()
            if not cname or cname.lower() in seen_names:
                continue
            seen_names.add(cname.lower())
            ckind = str(item.get("kind") or "phone")
            cid = str(item.get("id") or f"custom:{idx}")
            kind_lbl = "Tablet" if ckind == "tablet" else ("Laptop" if ckind == "laptop" else "Phone")
            candidates.append({
                "id": cid,
                "name": cname,
                "kind": ckind,
                "is_pc": False,
                "active": False,
                "connected": True,
                "removable": True,
                "subtitle": f"{kind_lbl} · Saved device",
                "source": "saved",
            })

        active_id: str | None = self._active_host_id
        if self._manual_handoff_phone:
            if not any(c["id"] == active_id and not c["is_pc"] for c in candidates):
                first_other = next((c for c in candidates if not c["is_pc"]), None)
                active_id = first_other["id"] if first_other else "pc"
        elif headset_conn:
            active_id = "pc"
        else:
            active_id = None

        for c in candidates:
            is_act = c["id"] == active_id
            c["active"] = is_act
            if is_act:
                self._active_host_id = c["id"]
                self._active_host_name = c["name"]
                self._active_host_kind = c["kind"]
                if c["is_pc"]:
                    c["subtitle"] = "Audio & controls active" if a2dp_active else "Controls connected · Idle"
                else:
                    c["subtitle"] = "Active audio · Controls stay on PC"

        return candidates

    def get_bluetooth_devices(self, scan: bool = False) -> dict[str, Any]:
        pc_name = socket.gethostname() or "This PC"
        if self.demo:
            with self._state_lock:
                devs = []
                for d in self._demo_devices:
                    item = dict(d)
                    item["is_default_sink"] = bool(item.get("sink") and item["sink"] == self._demo_default_sink)
                    devs.append(item)
                headset_conn = bool(self._demo_state.get("connected", True))
                phones = [dict(p) for p in self._demo_phones]
                a2dp_active = headset_conn and not self._manual_handoff_phone
                hosts = self._build_hosts_list(phones, pc_name, headset_conn, a2dp_active)
                active_host = "phone" if self._manual_handoff_phone else ("pc" if headset_conn else "none")
                return {
                    "ok": True,
                    "devices": devs,
                    "connected_count": sum(1 for d in devs if d.get("connected")),
                    "selected": self.address or self._demo_state.get("address"),
                    "default_sink": self._demo_default_sink,
                    "adb_attached": False,
                    "active_host": active_host,
                    "manual_handoff": bool(self._manual_handoff_phone),
                    "active_host_id": self._active_host_id,
                    "active_host_name": self._active_host_name,
                    "active_host_kind": self._active_host_kind,
                    "hosts": hosts,
                    "pc_host": {"name": pc_name, "connected": headset_conn, "is_active": active_host == "pc"},
                    "phones": phones,
                }
        devs = list_bluetooth_devices(scan=scan)
        phones = _list_paired_phones()
        default_sink = _get_default_sink()
        target = (self.address or "").upper()
        headset = next((d for d in devs if d["address"] == target), None) or next((d for d in devs if d.get("is_tune_770nc") or d.get("is_jbl")), None)
        headset_conn = bool(headset and headset.get("connected"))
        card_profile = _get_bt_card_profile(headset["address"] if headset else target) if headset_conn else None
        a2dp_active = headset_conn and (card_profile != "off")
        hosts = self._build_hosts_list(phones, pc_name, headset_conn, a2dp_active)
        active_host = "phone" if self._manual_handoff_phone else ("pc" if headset_conn else "none")
        return {
            "ok": True,
            "devices": devs,
            "connected_count": sum(1 for d in devs if d.get("connected")),
            "selected": self.address,
            "default_sink": default_sink,
            "adb_attached": _adb_is_attached(),
            "active_host": active_host,
            "manual_handoff": bool(self._manual_handoff_phone),
            "active_host_id": self._active_host_id,
            "active_host_name": self._active_host_name,
            "active_host_kind": self._active_host_kind,
            "hosts": hosts,
            "pc_host": {
                "name": pc_name,
                "connected": headset_conn,
                "is_active": active_host == "pc" and bool(headset and headset.get("is_default_sink")),
            },
            "phones": phones,
        }

    def add_multipoint_device(self, name: str, kind: str = "phone") -> dict[str, Any]:
        clean_name = str(name or "").strip()[:48]
        if not clean_name:
            raise ValueError("Device name cannot be empty.")
        clean_kind = str(kind or "phone").strip().lower()
        if clean_kind not in ("phone", "tablet", "laptop"):
            clean_kind = "phone"
        existing = list(self.config.get("multipoint_devices") or [])
        if any(str(d.get("name") or "").strip().lower() == clean_name.lower() for d in existing if isinstance(d, dict)):
            raise ValueError(f"{clean_name} is already in your device list.")
        slug = re.sub(r"[^a-z0-9]+", "-", clean_name.lower()).strip("-") or "device"
        new_id = f"custom:{slug}-{int(time.time() * 1000) % 100000}"
        existing.append({"id": new_id, "name": clean_name, "kind": clean_kind})
        self.update_config({"multipoint_devices": existing})
        payload = self.get_bluetooth_devices(scan=False)
        self._emit_event("audio_host", {
            "active_host_id": payload.get("active_host_id"),
            "active_host_name": payload.get("active_host_name"),
            "active_host_kind": payload.get("active_host_kind"),
            "hosts": payload.get("hosts"),
        })
        return payload

    def remove_multipoint_device(self, host_id: str) -> dict[str, Any]:
        target_id = str(host_id or "").strip()
        existing = [
            d for d in (self.config.get("multipoint_devices") or [])
            if isinstance(d, dict) and str(d.get("id") or "") != target_id
        ]
        if self._active_host_id == target_id:
            self._manual_handoff_phone = False
            self._active_host_id = "pc"
            self._active_host_name = socket.gethostname() or "This PC"
            self._active_host_kind = "pc"
        self.update_config({"multipoint_devices": existing})
        payload = self.get_bluetooth_devices(scan=False)
        self._emit_event("audio_host", {
            "active_host_id": payload.get("active_host_id"),
            "active_host_name": payload.get("active_host_name"),
            "active_host_kind": payload.get("active_host_kind"),
            "hosts": payload.get("hosts"),
        })
        return payload

    def _resume_handoff_players(self) -> list[str]:
        with self._media_lock:
            players = list(self._handoff_paused_players)
            self._handoff_paused_players = []
        if not players:
            return []
        if self.demo:
            return ["Demo Player"]
        return _resume_paused_players(players)

    def handoff_to_phone(
        self,
        address: str | None = None,
        host_id: str | None = None,
        host_name: str | None = None,
        host_kind: str | None = None,
        disconnect: bool = False,
    ) -> dict[str, Any]:
        """Release PC audio focus to another connected multipoint device without disconnecting Bluetooth."""
        paused = _pause_active_players() if not self.demo else ["demo:player"]
        muted_inputs: list[str] = []
        target = (address or self.address or "").strip().upper()
        released_profile = False

        if not self.demo:
            if target:
                released_profile = _set_bt_card_profile(target, "off")
            if not released_profile:
                fallback = _find_non_bt_fallback_sink()
                if fallback:
                    _set_default_sink_and_move(fallback)
                pactl = _find_bin("pactl")
                if pactl:
                    try:
                        inputs = subprocess.run([pactl, "list", "short", "sink-inputs"], capture_output=True, text=True, timeout=2.0, check=False)
                        if inputs.returncode == 0:
                            for line in inputs.stdout.splitlines():
                                parts = line.split("\t")
                                if parts and parts[0].strip().isdigit():
                                    idx = parts[0].strip()
                                    subprocess.run([pactl, "set-sink-input-mute", idx, "1"], capture_output=True, timeout=1.5, check=False)
                                    muted_inputs.append(idx)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            if paused or muted_inputs:
                time.sleep(0.15)

        with self._media_lock:
            if paused:
                self._handoff_paused_players = list(paused)
            if muted_inputs:
                self._handoff_muted_inputs = list(muted_inputs)

        self._manual_handoff_phone = True
        self._active_host_id = str(host_id or "phone")
        self._active_host_name = str(host_name or "Phone")
        self._active_host_kind = str(host_kind or "phone")

        if disconnect:
            self._reconnect_cooldown_until = time.monotonic() + 86400.0
            self._drop_connection()
            if self.demo:
                with self._state_lock:
                    self._demo_state["connected"] = False
                    for d in self._demo_devices:
                        if d["address"] == (address or self._demo_state.get("address")):
                            d["connected"] = False
                            d["bredr_connected"] = False
                            d["sink"] = None
                            d["is_default_sink"] = False
                return {"ok": True, "target": "phone", "disconnected": True, "paused_players": paused}
            if target:
                _run_btctl(["disconnect", target], timeout=8.0)

        payload = self.get_bluetooth_devices(scan=False)
        self._emit_event("audio_host", {
            "active_host_id": payload.get("active_host_id"),
            "active_host_name": payload.get("active_host_name"),
            "active_host_kind": payload.get("active_host_kind"),
            "hosts": payload.get("hosts"),
        })
        return {
            **payload,
            "target": "phone",
            "disconnected": bool(disconnect),
            "released_profile": released_profile,
            "paused_players": paused,
        }

    def handoff_to_pc(
        self,
        address: str | None = None,
        pause_phone: bool = False,
        claim_spp: bool = False,
    ) -> dict[str, Any]:
        pc_name = socket.gethostname() or "This PC"
        self._manual_handoff_phone = False
        self._active_host_id = "pc"
        self._active_host_name = pc_name
        self._active_host_kind = "pc"
        if self.demo:
            with self._state_lock:
                target = (address or self._demo_state.get("address") or "A8:E6:E8:5E:D6:DE").upper()
                sink = f"bluez_output.{target.replace(':', '_')}.1"
                self._demo_state["connected"] = True
                self._demo_state["address"] = target
                self._demo_default_sink = sink
                for d in self._demo_devices:
                    is_t = d["address"] == target
                    d["connected"] = is_t or d["connected"]
                    d["bredr_connected"] = d["connected"]
                    if is_t:
                        d["sink"] = sink
                    d["is_default_sink"] = is_t
            resumed = self._resume_handoff_players()
            payload = self.get_bluetooth_devices(scan=False)
            self._emit_event("audio_host", {
                "active_host_id": payload.get("active_host_id"),
                "active_host_name": payload.get("active_host_name"),
                "active_host_kind": payload.get("active_host_kind"),
                "hosts": payload.get("hosts"),
            })
            return {**payload, "target": "pc", "address": target, "sink": sink, "adb_used": False, "moved_inputs": 0, "resumed_players": resumed}

        adb_used = False
        if (pause_phone or claim_spp) and _adb_is_attached():
            adb_bin = _find_adb()
            if adb_bin:
                adb_used = True
                if pause_phone:
                    subprocess.run([adb_bin, "shell", "input", "keyevent", "127"], capture_output=True, timeout=4.0, check=False)
                if claim_spp:
                    subprocess.run([adb_bin, "shell", "am", "force-stop", "jbl.stc.com"], capture_output=True, timeout=5.0, check=False)
                    time.sleep(0.5)

        target = (address or self.address or "").strip().upper()
        if target:
            if not MAC_RE.match(target):
                raise ValueError(f"Invalid Bluetooth MAC address: {target}")
            self.address = target
        else:
            target = self._resolve_address()

        self._reconnect_cooldown_until = 0.0
        info = get_bluetooth_info(target)
        if not info or not info["connected"]:
            last_out = ""
            connected_ok = False
            for _ in range(3):
                rc, out = _run_btctl(["connect", target], timeout=12.0)
                last_out = out.strip()
                info_chk = get_bluetooth_info(target)
                if (info_chk and info_chk["connected"]) or rc == 0 or "Connection successful" in out:
                    connected_ok = True
                    break
                time.sleep(0.8)
            if not connected_ok:
                raise BridgeError(
                    f"Could not connect to {info['name'] if info else target}. Make sure the headset is powered on.",
                    "not_connected",
                    {"device": info, "bt_output": last_out},
                )

        pactl = _find_bin("pactl")
        if pactl:
            _set_bt_card_profile(target, "a2dp-sink")

        sink = None
        for _ in range(12):
            sink = _find_sink_for_mac(target)
            if sink:
                break
            time.sleep(0.25)
        moved = 0
        if sink:
            _, moved = _set_default_sink_and_move(sink)
            time.sleep(0.15)

        with self._media_lock:
            muted = list(self._handoff_muted_inputs)
            self._handoff_muted_inputs = []
        if muted and pactl:
            for idx in muted:
                subprocess.run([pactl, "set-sink-input-mute", idx, "0"], capture_output=True, timeout=1.5, check=False)

        resumed = self._resume_handoff_players()
        self._wake_evt.set()
        payload = self.get_bluetooth_devices(scan=False)
        self._emit_event("audio_host", {
            "active_host_id": payload.get("active_host_id"),
            "active_host_name": payload.get("active_host_name"),
            "active_host_kind": payload.get("active_host_kind"),
            "hosts": payload.get("hosts"),
        })
        return {
            **payload,
            "target": "pc",
            "address": target,
            "sink": sink,
            "adb_used": adb_used,
            "moved_inputs": moved,
            "resumed_players": resumed,
        }

    def switch_audio_sink(
        self,
        address: str | None = None,
        sink: str | None = None,
        connect: bool = False,
    ) -> dict[str, Any]:
        if not address and not sink:
            raise ValueError("Provide either 'address' or 'sink'.")
        if self.demo:
            with self._state_lock:
                chosen_sink = sink
                if address:
                    mac = address.strip().upper()
                    for d in self._demo_devices:
                        if d["address"] == mac:
                            if not d.get("connected") and not connect:
                                raise BridgeError(f"{d['name']} is not connected.", "not_connected")
                            d["connected"] = True
                            d["bredr_connected"] = True
                            d["sink"] = d.get("sink") or f"bluez_output.{mac.replace(':', '_')}.1"
                            chosen_sink = d["sink"]
                            if d.get("is_jbl"):
                                self.address = mac
                                self._demo_state["address"] = mac
                if chosen_sink:
                    self._demo_default_sink = chosen_sink
            resumed = self._resume_handoff_players()
            payload = self.get_bluetooth_devices(scan=False)
            return {**payload, "sink": chosen_sink, "moved_inputs": 1, "resumed_players": resumed}

        chosen_sink = (sink or "").strip() or None
        target_mac = (address or "").strip().upper() or None
        if target_mac:
            if not MAC_RE.match(target_mac):
                raise ValueError(f"Invalid Bluetooth MAC address: {target_mac}")
            info = get_bluetooth_info(target_mac)
            if info and not info["connected"]:
                if not connect:
                    raise BridgeError(
                        f"{info['name']} ({target_mac}) is not connected.",
                        "not_connected",
                        {"device": info},
                    )
                rc, out = _run_btctl(["connect", target_mac], timeout=12.0)
                if rc != 0 and "Connection successful" not in out:
                    raise BridgeError(
                        f"Could not connect to {info['name']} ({target_mac}).",
                        "not_connected",
                        {"device": info, "bt_output": out.strip()},
                    )
            for _ in range(10):
                found = _find_sink_for_mac(target_mac)
                if found:
                    chosen_sink = found
                    break
                time.sleep(0.35)
            if info and (info.get("is_jbl") or info.get("is_tune_770nc") or info.get("has_airoha_uuid")):
                self.address = target_mac
                if not self.cli_address:
                    self.config = save_config({**self.config, "address": target_mac})
                self._wake_evt.set()

        moved = 0
        if chosen_sink:
            ok_sink, moved = _set_default_sink_and_move(chosen_sink)
            if not ok_sink:
                raise BridgeError(f"Could not switch PipeWire default sink to {chosen_sink}.", "sink_error")

        resumed = self._resume_handoff_players()
        payload = self.get_bluetooth_devices(scan=False)
        return {**payload, "sink": chosen_sink, "moved_inputs": moved, "resumed_players": resumed}

    def set_anc(self, mode: str) -> dict[str, Any]:
        if mode not in jbl.ANC_WRITES:
            raise ValueError(f"Invalid ANC mode: {mode}")
        if self.demo:
            with self._state_lock:
                self._demo_state["anc"] = mode
            self._handle_anc_transition(mode, source="ui")
            return {"ok": True, "mode": mode, "actual_mode": mode}
        res = self._with_headset(lambda d: d.set_anc_mode(mode))
        after = res.get("after")
        actual_mode = jbl.ANC_CODE_TO_KEY.get(after["code"]) if after else None
        eff_mode = actual_mode or mode
        with self._state_lock:
            if self._live_state:
                self._live_state["anc"] = eff_mode
        self._handle_anc_transition(eff_mode, source="ui")
        return {
            "ok": bool(res["ok"]),
            "mode": eff_mode,
            "requested": mode,
            "actual_mode": actual_mode,
        }

    def set_ambient_level(self, level: int) -> dict[str, Any]:
        lvl = max(-10, min(10, int(level)))
        if self.demo:
            self._demo_state["ambient_level"] = lvl
            return {"ok": True, "ambient_level": lvl}
        self._with_headset(lambda d: d.set_ambient_level(lvl))
        return {"ok": True, "ambient_level": lvl}

    def set_voiceaware(self, enabled: bool, level: str | None = None) -> dict[str, Any]:
        lvl_num = jbl.VOICEAWARE_LEVELS.get(level) if level in jbl.VOICEAWARE_LEVELS else None
        if self.demo:
            self._demo_state["voiceaware"] = {
                "enabled": bool(enabled),
                "level": level or self._demo_state["voiceaware"]["level"],
            }
            return {"ok": True, "voiceaware": self._demo_state["voiceaware"]}
        self._with_headset(lambda d: d.set_voiceaware(bool(enabled), lvl_num))
        with self._state_lock:
            cur = dict(self._live_state.get("voiceaware") or {"level": "low"})
            va_obj = {"enabled": bool(enabled), "level": level or cur.get("level") or "low"}
            if self._live_state:
                self._live_state["voiceaware"] = va_obj
        return {"ok": True, "voiceaware": va_obj}

    def set_smart_av(self, mode: str) -> dict[str, Any]:
        if mode not in jbl.SMART_AV_PRESETS:
            raise ValueError(f"Invalid Smart Audio/Video mode: {mode}")
        aac, sbc, lat1, lat2 = jbl.SMART_AV_PRESETS[mode]
        av_obj = {"mode": mode, "aac": aac, "sbc": sbc, "latency": lat1, "latency2": lat2}
        if self.demo:
            self._demo_state["smart_av"] = av_obj
            return {"ok": True, "smart_av": dict(av_obj)}
        self._with_headset(lambda d: d.set_smart_av_mode(mode))
        with self._state_lock:
            if self._live_state:
                self._live_state["smart_av"] = dict(av_obj)
        return {"ok": True, "smart_av": av_obj}

    def set_balance(self, enabled: bool, offset: int = 0) -> dict[str, Any]:
        level = max(jbl.BALANCE_MIN, min(jbl.BALANCE_MAX, jbl.BALANCE_CENTER + int(offset)))
        real_offset = level - jbl.BALANCE_CENTER
        bal_obj = {"enabled": bool(enabled), "offset": real_offset, "level": level}
        if self.demo:
            self._demo_state["balance"] = bal_obj
            return {"ok": True, "balance": dict(bal_obj)}
        self._with_headset(lambda d: d.set_lr_balance(bool(enabled), level))
        with self._state_lock:
            if self._live_state:
                self._live_state["balance"] = dict(bal_obj)
        return {"ok": True, "balance": bal_obj}

    def set_eq(
        self,
        enabled: bool,
        preset: str = "studio",
        index: int | None = None,
        bands: list[dict[str, Any]] | None = None,
        gains: list[float] | None = None,
        freqs: list[float] | None = None,
        qs: list[float] | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        key = jbl.normalize_eq_preset_name(preset or "studio")
        if index is not None and bands is None and gains is None and key not in jbl.OFFICIAL_EQ_PRESETS:
            slot = int(index)
        elif not enabled or key == "off":
            slot = 0
            key = "off"
        elif key == "slot1" or key == "1":
            slot = 1
            key = "slot1"
        else:
            slot = jbl.PEQ_APP_SLOT

        has_custom_curve = bands is not None or gains is not None
        if slot == jbl.PEQ_APP_SLOT:
            if has_custom_curve:
                norm_bands = jbl.normalize_eq_bands(bands=bands, freqs=freqs, gains=gains, qs=qs)
                identified = jbl.identify_eq_preset(norm_bands, slot)
                preset_name = identified
                cat_id = int(jbl.OFFICIAL_EQ_PRESETS[identified]["category"]) if identified in jbl.OFFICIAL_EQ_PRESETS else 104
                pl_id = int(jbl.OFFICIAL_EQ_PRESETS[identified]["payload_id"]) if identified in jbl.OFFICIAL_EQ_PRESETS else 104
            elif key in jbl.OFFICIAL_EQ_PRESETS:
                spec = jbl.OFFICIAL_EQ_PRESETS[key]
                norm_bands = jbl.normalize_eq_bands(freqs=spec["freqs"], gains=spec["gains"], qs=spec["q"])
                preset_name = key
                cat_id = int(spec["category"])
                pl_id = int(spec["payload_id"])
            else:
                norm_bands = None
                preset_name = key
                cat_id = 104
                pl_id = 104
        elif slot == 0:
            norm_bands = jbl.normalize_eq_bands(gains=[0.0] * 10)
            preset_name = "off"
            cat_id = 0
            pl_id = 0
        else:
            norm_bands = None
            preset_name = "slot1"
            cat_id = 1
            pl_id = 1

        if self.demo:
            saved_bands = self._demo_state["eq"]["bands"]
            eq_bands = norm_bands if (norm_bands is not None and slot != 0) else saved_bands
            if slot == 0:
                self._demo_state["eq"]["enabled"] = False
                self._demo_state["eq"]["index"] = 0
                self._demo_state["eq"]["preset"] = "off"
            else:
                self._demo_state["eq"] = {
                    "enabled": True,
                    "index": slot,
                    "preset": preset_name,
                    "nvkey": "0xEF00",
                    "coef_nvkey": "0xE42C",
                    "has_data": True,
                    "saved": bool(save),
                    "bands": eq_bands,
                }
            eq_obj = {
                "enabled": slot != 0,
                "index": slot,
                "preset": preset_name,
                "nvkey": "0xEF00",
                "coef_nvkey": "0xE42C",
                "has_data": True,
                "saved": bool(save),
                "bands": norm_bands if slot == 0 else eq_bands,
            }
            if save:
                self._emit_event("eq", {"eq": eq_obj})
            return {"ok": True, "eq": eq_obj}

        def _set_and_read(dev: jbl.JBL770NC) -> dict[str, Any]:
            if slot == jbl.PEQ_APP_SLOT and norm_bands is not None:
                res = dev.set_eq_custom(
                    norm_bands,
                    preset_name=preset_name,
                    category_id=cat_id,
                    payload_id=pl_id,
                    slot=slot,
                    save=bool(save),
                    activate=True,
                )
                eq_bands = res["bands"]
                has_data = bool(eq_bands)
                eq_obj = {
                    "enabled": True,
                    "index": slot,
                    "preset": preset_name,
                    "nvkey": res["ui_nvkey"],
                    "coef_nvkey": res["coef_nvkey"],
                    "peak_db": res["peak_db"],
                    "has_data": has_data,
                    "saved": bool(save),
                    "bands": eq_bands,
                }
                op_ok = bool(res.get("ok", True))
            else:
                rep = dev.set_eq_preset(slot)
                if slot == 0:
                    keys = dev.peq_nvkeys(jbl.PEQ_APP_SLOT)
                    eq_obj = {
                        "enabled": False,
                        "index": 0,
                        "preset": "off",
                        "nvkey": f"0x{keys['ui']:04X}",
                        "coef_nvkey": f"0x{keys['coef']:04X}",
                        "has_data": True,
                        "saved": True,
                        "bands": jbl.normalize_eq_bands(gains=[0.0] * 10),
                    }
                    op_ok = rep is not None
                else:
                    time.sleep(0.08)
                    curve = self._read_eq_curve_from_dev(dev, slot)
                    eq_obj = {
                        "enabled": True,
                        "index": slot,
                        "preset": preset_name,
                        "nvkey": curve["nvkey"],
                        "coef_nvkey": curve["coef_nvkey"],
                        "has_data": curve["has_data"],
                        "saved": True,
                        "bands": curve["bands"],
                    }
                    op_ok = rep is not None
            with self._state_lock:
                self._live_state["eq"] = eq_obj
            if save and op_ok:
                self._emit_event("eq", {"eq": eq_obj})
            return {"ok": op_ok, "eq": eq_obj}

        self._eq_writing = True
        try:
            return self._with_headset(_set_and_read)
        finally:
            self._eq_writing = False

    def get_eq_curve(self, slot: int | None = None) -> dict[str, Any]:
        if self.demo:
            eq = self._demo_state["eq"]
            target_slot = slot if slot is not None else eq["index"]
            return {
                "ok": True,
                "index": target_slot,
                "preset": "off" if target_slot == 0 else ("slot1" if target_slot == 1 else eq["preset"]),
                "nvkey": "0xEF00",
                "coef_nvkey": "0xE42C",
                "has_data": True,
                "bypassed": target_slot == 0,
                "bands": jbl.normalize_eq_bands(gains=[0.0] * 10) if target_slot == 0 else eq["bands"],
            }
        return self._with_headset(lambda d: self._read_eq_curve_from_dev(d, slot))

    def apply_scene(self, patch: dict[str, Any]) -> dict[str, Any]:
        if self.demo:
            with self._state_lock:
                st = self._demo_state
                anc_before = st.get("anc")
                if "anc" in patch and patch["anc"] in jbl.ANC_WRITES:
                    st["anc"] = patch["anc"]
                if "vaOn" in patch or "va" in patch:
                    st["voiceaware"] = {
                        "enabled": bool(patch.get("vaOn", st["voiceaware"]["enabled"])),
                        "level": patch.get("va") or st["voiceaware"]["level"],
                    }
                if "av" in patch and patch["av"] in jbl.SMART_AV_PRESETS:
                    aac, sbc, lat1, lat2 = jbl.SMART_AV_PRESETS[patch["av"]]
                    st["smart_av"] = {"mode": patch["av"], "aac": aac, "sbc": sbc, "latency": lat1, "latency2": lat2}
                if "maxVol" in patch:
                    st["max_volume"] = bool(patch["maxVol"])
                if "apoOn" in patch or "apo" in patch:
                    mins = max(1, min(1080, int(patch.get("apo", st["auto_off"]["minutes"]))))
                    st["auto_off"] = {"enabled": bool(patch.get("apoOn", st["auto_off"]["enabled"])), "minutes": mins, "seconds": mins * 60}
                if "prompts" in patch and patch["prompts"] in ("voice", "tone", "off"):
                    st["voice_prompts"] = patch["prompts"]
                if "balOn" in patch or "bal" in patch:
                    offset = int(patch.get("bal", st["balance"]["offset"]))
                    level = max(jbl.BALANCE_MIN, min(jbl.BALANCE_MAX, jbl.BALANCE_CENTER + offset))
                    st["balance"] = {"enabled": bool(patch.get("balOn", st["balance"]["enabled"])), "offset": level - jbl.BALANCE_CENTER, "level": level}
            if "eq" in patch:
                eq_key = jbl.normalize_eq_preset_name(str(patch["eq"]))
                self.set_eq(eq_key != "off", preset=eq_key, save=True)
            with self._state_lock:
                snap = dict(self._demo_state)
                eq_obj = dict(snap.get("eq") or {})
            if "anc" in patch and snap.get("anc") != anc_before:
                self._handle_anc_transition(snap.get("anc"), source="ui")
            return {"ok": True, "eq": eq_obj, "status": snap}

        with self._state_lock:
            live = dict(self._live_state) if self._live_state else {}

        def _apply(dev: jbl.JBL770NC) -> dict[str, Any]:
            updates: dict[str, Any] = {}
            eq_obj: dict[str, Any] | None = dict(live["eq"]) if isinstance(live.get("eq"), dict) else None
            anc_target = patch.get("anc")
            anc_changed = False

            if anc_target in jbl.ANC_WRITES and (not live or live.get("anc") != anc_target):
                dev.set_anc_mode(anc_target, verify=(anc_target == "talkthru"))
                updates["anc"] = anc_target
                anc_changed = True

            if "vaOn" in patch or "va" in patch:
                cur_va = live.get("voiceaware") or {}
                va_en = bool(patch.get("vaOn", cur_va.get("enabled", True)))
                va_name = patch.get("va") if patch.get("va") in jbl.VOICEAWARE_LEVELS else cur_va.get("level")
                need_en = (not live) or (va_en != bool(cur_va.get("enabled")))
                need_lvl = bool(patch.get("va") in jbl.VOICEAWARE_LEVELS and ((not live) or patch["va"] != cur_va.get("level")))
                if need_en or need_lvl:
                    va_lvl = jbl.VOICEAWARE_LEVELS.get(patch["va"]) if need_lvl else None
                    dev.set_voiceaware(va_en, va_lvl)
                    updates["voiceaware"] = {"enabled": va_en, "level": va_name or "low"}

            if "maxVol" in patch:
                mv_val = bool(patch["maxVol"])
                if (not live) or mv_val != bool(live.get("max_volume")):
                    dev.set_max_volume(mv_val)
                    updates["max_volume"] = mv_val

            if "apoOn" in patch or "apo" in patch:
                cur_ao = live.get("auto_off") or {}
                apo_en = bool(patch.get("apoOn", cur_ao.get("enabled", True)))
                mins = max(1, min(1080, int(patch.get("apo", cur_ao.get("minutes", 30)))))
                if (not live) or apo_en != bool(cur_ao.get("enabled")) or mins != int(cur_ao.get("minutes", -1)):
                    dev.set_auto_off(apo_en, mins)
                    updates["auto_off"] = {"enabled": apo_en, "minutes": mins, "seconds": mins * 60}

            if "prompts" in patch and patch["prompts"] in ("voice", "tone", "off"):
                pr_val = patch["prompts"]
                if (not live) or pr_val != live.get("voice_prompts"):
                    dev.set_voice_prompts(pr_val)
                    updates["voice_prompts"] = pr_val

            if "balOn" in patch or "bal" in patch:
                cur_bal = live.get("balance") or {}
                bal_en = bool(patch.get("balOn", cur_bal.get("enabled", False)))
                level = max(jbl.BALANCE_MIN, min(jbl.BALANCE_MAX, jbl.BALANCE_CENTER + int(patch.get("bal", cur_bal.get("offset", 0)))))
                if (not live) or bal_en != bool(cur_bal.get("enabled")) or level != int(cur_bal.get("level", jbl.BALANCE_CENTER)):
                    dev.set_lr_balance(bal_en, level)
                    updates["balance"] = {"enabled": bal_en, "offset": level - jbl.BALANCE_CENTER, "level": level}

            if "eq" in patch:
                eq_key = jbl.normalize_eq_preset_name(str(patch["eq"]))
                cur_eq = live.get("eq") or {}
                cur_idx = cur_eq.get("index")
                cur_preset = cur_eq.get("preset")
                already_eq = (
                    (eq_key == "off" and cur_idx == 0)
                    or (eq_key in ("slot1", "1") and cur_idx == 1)
                    or (eq_key in jbl.OFFICIAL_EQ_PRESETS and cur_idx == jbl.PEQ_APP_SLOT and cur_preset == eq_key)
                )
                if not already_eq:
                    self._eq_writing = True
                    try:
                        if eq_key in jbl.OFFICIAL_EQ_PRESETS or eq_key in ("off", "slot1", "0", "1"):
                            res = dev.set_eq_preset_profile(eq_key, save=True)
                            slot = int(res.get("slot", 0))
                            if slot == 1:
                                time.sleep(0.06)
                                curve = self._read_eq_curve_from_dev(dev, 1)
                                eq_obj = {
                                    "enabled": True,
                                    "index": 1,
                                    "preset": curve["preset"],
                                    "nvkey": curve["nvkey"],
                                    "coef_nvkey": curve["coef_nvkey"],
                                    "has_data": curve["has_data"],
                                    "saved": True,
                                    "bands": curve["bands"],
                                }
                            else:
                                keys = dev.peq_nvkeys(jbl.PEQ_APP_SLOT)
                                eq_obj = {
                                    "enabled": slot != 0,
                                    "index": slot,
                                    "preset": res.get("preset", eq_key),
                                    "nvkey": res.get("ui_nvkey") or f"0x{keys['ui']:04X}",
                                    "coef_nvkey": res.get("coef_nvkey") or f"0x{keys['coef']:04X}",
                                    "has_data": True,
                                    "saved": True,
                                    "bands": res.get("bands") or jbl.normalize_eq_bands(gains=[0.0] * 10),
                                }
                        else:
                            slot = EQ_PRESET_SLOTS.get(eq_key, 3)
                            dev.set_eq_preset(slot)
                            time.sleep(0.06)
                            eq_obj = self._read_eq_curve_from_dev(dev, slot)
                    finally:
                        self._eq_writing = False
                    updates["eq"] = eq_obj

            # Run Smart A/V last and only when the live mode actually differs.
            if "av" in patch and patch["av"] in jbl.SMART_AV_PRESETS:
                cur_av = (live.get("smart_av") or {}).get("mode")
                if (not live) or patch["av"] != cur_av:
                    dev.set_smart_av_mode(patch["av"])
                    aac, sbc, lat1, lat2 = jbl.SMART_AV_PRESETS[patch["av"]]
                    updates["smart_av"] = {"mode": patch["av"], "aac": aac, "sbc": sbc, "latency": lat1, "latency2": lat2}

            with self._state_lock:
                if self._live_state and updates:
                    self._live_state.update(updates)
            if anc_changed and anc_target:
                self._handle_anc_transition(anc_target, source="ui")
            return {"ok": True, "eq": eq_obj, "applied_keys": list(updates.keys())}

        return self._with_headset(_apply)

    def set_assistant(self, mode: str) -> dict[str, Any]:
        if mode not in jbl.AI_MODES:
            raise ValueError(f"Invalid assistant mode: {mode}")
        if self.demo:
            self._demo_state["assistant"] = mode
            return {"ok": True, "assistant": mode}
        self._with_headset(lambda d: d.set_voice_assistant(jbl.AI_MODES[mode]))
        with self._state_lock:
            if self._live_state:
                self._live_state["assistant"] = mode
        return {"ok": True, "assistant": mode}

    def set_voice_prompts(self, mode: str) -> dict[str, Any]:
        if mode not in ("voice", "tone", "off"):
            raise ValueError(f"Invalid voice-prompts mode: {mode}")
        if self.demo:
            self._demo_state["voice_prompts"] = mode
            return {"ok": True, "voice_prompts": mode}
        self._with_headset(lambda d: d.set_voice_prompts(mode))
        with self._state_lock:
            if self._live_state:
                self._live_state["voice_prompts"] = mode
        return {"ok": True, "voice_prompts": mode}

    def set_le_audio(self, enabled: bool) -> dict[str, Any]:
        if self.demo:
            self._demo_state["le_audio"] = bool(enabled)
            return {"ok": True, "le_audio": bool(enabled), "note": "Headset may reboot/reconnect."}
        self._with_headset(lambda d: d.set_le_audio(bool(enabled)))
        with self._state_lock:
            if self._live_state:
                self._live_state["le_audio"] = bool(enabled)
        return {"ok": True, "le_audio": bool(enabled), "note": "Headset may reboot/reconnect."}

    def set_max_volume(self, enabled: bool) -> dict[str, Any]:
        if self.demo:
            self._demo_state["max_volume"] = bool(enabled)
            return {"ok": True, "max_volume": bool(enabled)}
        self._with_headset(lambda d: d.set_max_volume(bool(enabled)))
        with self._state_lock:
            if self._live_state:
                self._live_state["max_volume"] = bool(enabled)
        return {"ok": True, "max_volume": bool(enabled)}

    def set_auto_off(self, enabled: bool, minutes: int = 30) -> dict[str, Any]:
        mins = max(1, min(1080, int(minutes)))
        ao_obj = {"enabled": bool(enabled), "minutes": mins, "seconds": mins * 60}
        if self.demo:
            self._demo_state["auto_off"] = ao_obj
            return {"ok": True, "auto_off": dict(ao_obj)}
        self._with_headset(lambda d: d.set_auto_off(bool(enabled), mins))
        with self._state_lock:
            if self._live_state:
                self._live_state["auto_off"] = dict(ao_obj)
        return {"ok": True, "auto_off": ao_obj}

    def shutdown_headset(self) -> dict[str, Any]:
        """Send remote power-off command to the headset and tear down active RFCOMM link."""
        with self._sleep_lock:
            self._sleep_deadline = None
            self._sleep_gen += 1
        if self.demo:
            with self._state_lock:
                self._demo_state["connected"] = False
            self._emit_event("shutdown", {"disconnected": True, "demo": True})
            self._emit_event("sleep_timer", {"sleep_timer": self.get_sleep_timer_state()})
            return {"ok": True, "demo": True, "disconnected": True}
        self._reconnect_cooldown_until = time.monotonic() + 8.0
        try:
            res = self._with_headset(lambda d: d.shut_down())
        finally:
            self._drop_connection()
            with self._state_lock:
                if self._live_state:
                    self._live_state["connected"] = False
        self._emit_event("shutdown", {"disconnected": True})
        self._emit_event("connection", {"connected": False, "reason": "shutdown"})
        self._emit_event("sleep_timer", {"sleep_timer": self.get_sleep_timer_state()})
        return {"ok": bool(res.get("ok", True)), "disconnected": True}

    def start_sleep_timer(self, minutes: float, pause_media: bool = True) -> dict[str, Any]:
        mins = max(0.05, min(720.0, float(minutes)))
        total_secs = max(1, int(round(mins * 60.0)))
        with self._sleep_lock:
            self._sleep_gen += 1
            gen = self._sleep_gen
            self._sleep_total_seconds = total_secs
            self._sleep_pause_media = bool(pause_media)
            self._sleep_deadline = time.monotonic() + total_secs
            t = threading.Thread(
                target=self._run_sleep_timer,
                args=(gen,),
                name=f"sleep-timer-{gen}",
                daemon=True,
            )
            self._sleep_thread = t
            t.start()
        state = self.get_sleep_timer_state()
        self._emit_event("sleep_timer", {"sleep_timer": state})
        return {"ok": True, "sleep_timer": state}

    def cancel_sleep_timer(self) -> dict[str, Any]:
        with self._sleep_lock:
            self._sleep_gen += 1
            self._sleep_deadline = None
            self._sleep_total_seconds = 0
        state = self.get_sleep_timer_state()
        self._emit_event("sleep_timer", {"sleep_timer": state})
        return {"ok": True, "sleep_timer": state}

    def _run_sleep_timer(self, gen: int) -> None:
        while not self._stop_evt.is_set():
            with self._sleep_lock:
                if gen != self._sleep_gen or self._sleep_deadline is None:
                    return
                rem = self._sleep_deadline - time.monotonic()
                pause_media = self._sleep_pause_media
            if rem <= 0:
                break
            self._emit_event("sleep_timer", {"sleep_timer": self.get_sleep_timer_state()})
            if self._stop_evt.wait(min(1.0, rem)):
                return
        with self._sleep_lock:
            if gen != self._sleep_gen or self._sleep_deadline is None:
                return
            self._sleep_deadline = None
            self._sleep_total_seconds = 0
        media_paused = bool(_pause_active_players()) if pause_media else False
        self._emit_event("sleep_timer_fired", {"media_paused": media_paused})
        try:
            self.shutdown_headset()
        except Exception as err:
            self._emit_event("sleep_timer_error", {"error": str(err)})


def make_handler(bridge: HeadsetBridge):
    class JBLHandler(SimpleHTTPRequestHandler):
        extensions_map = {
            **SimpleHTTPRequestHandler.extensions_map,
            ".woff2": "font/woff2",
            ".woff": "font/woff",
        }

        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(WEB_DIR), **kwargs)

        def log_message(self, fmt: str, *args) -> None:
            print(f"[jbl-ui] {self.address_string()} - {fmt % args}")

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/status":
                    self._send_json(bridge.get_status())
                    return
                if path == "/api/eq":
                    query = self.path.split("?", 1)[1] if "?" in self.path else ""
                    slot = None
                    for pair in query.split("&"):
                        if pair.startswith("slot="):
                            slot = int(pair.split("=", 1)[1])
                    self._send_json(bridge.get_eq_curve(slot))
                    return
                if path == "/api/config":
                    self._send_json(bridge.get_config())
                    return
                if path == "/api/bluetooth/devices":
                    self._send_json(bridge.get_bluetooth_devices(scan=False))
                    return
                if path == "/api/audio-status":
                    self._send_json(bridge.audio.snapshot())
                    return
                if path == "/api/find-ping":
                    self._send_json({"ok": True, "find_ping": bridge.get_find_ping_state()})
                    return
                if path == "/api/volume-guard":
                    self._send_json({"ok": True, "volume_guard": bridge.get_volume_guard_state()})
                    return
                if path == "/api/app-update":
                    self._send_json({"ok": True, **bridge.get_app_update_state()})
                    return
                if path == "/api/events":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    q = bridge.subscribe_events()
                    try:
                        snap = bridge.event_snapshot()
                        self.wfile.write(f"event: snapshot\ndata: {json.dumps(snap)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        while not bridge._stop_evt.is_set():
                            try:
                                msg = q.get(timeout=5.0)
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                                continue
                            if msg is None:
                                break
                            ev_name = str(msg.get("event", "message"))
                            self.wfile.write(f"event: {ev_name}\ndata: {json.dumps(msg)}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        bridge.unsubscribe_events(q)
                    return
                if path == "/api/audio-stream":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    q = bridge.audio.subscribe()
                    try:
                        init_payload = f"data: {json.dumps(bridge.audio.snapshot())}\n\n".encode("utf-8")
                        self.wfile.write(init_payload)
                        self.wfile.flush()
                        while True:
                            try:
                                frame = q.get(timeout=1.5)
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                                continue
                            if frame is None:
                                break
                            self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        bridge.audio.unsubscribe(q)
                    return
            except BridgeError as err:
                self._send_json(
                    {"ok": False, "error": str(err), "error_code": err.error_code, **err.meta},
                    HTTPStatus.SERVICE_UNAVAILABLE,
                )
                return
            except Exception as err:
                self._send_json({"ok": False, "error": str(err), "error_code": "bt_error"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            super().do_GET()

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json()
                routes: dict[str, Callable[[], dict[str, Any]]] = {
                    "/api/anc": lambda: bridge.set_anc(str(body["mode"])),
                    "/api/ambient-level": lambda: bridge.set_ambient_level(int(body["level"])),
                    "/api/voiceaware": lambda: bridge.set_voiceaware(bool(body["enabled"]), body.get("level")),
                    "/api/smart-av": lambda: bridge.set_smart_av(str(body["mode"])),
                    "/api/balance": lambda: bridge.set_balance(bool(body["enabled"]), int(body.get("offset", 0))),
                    "/api/eq": lambda: bridge.set_eq(
                        bool(body.get("enabled", True)),
                        str(body.get("preset", "studio")),
                        body.get("index"),
                        bands=body.get("bands"),
                        gains=body.get("gains"),
                        freqs=body.get("freqs"),
                        qs=body.get("q"),
                        save=bool(body.get("save", True)),
                    ),
                    "/api/assistant": lambda: bridge.set_assistant(str(body["mode"])),
                    "/api/voice-prompts": lambda: bridge.set_voice_prompts(str(body["mode"])),
                    "/api/le-audio": lambda: bridge.set_le_audio(bool(body["enabled"])),
                    "/api/max-volume": lambda: bridge.set_max_volume(bool(body["enabled"])),
                    "/api/auto-off": lambda: bridge.set_auto_off(bool(body["enabled"]), int(body.get("minutes", 30))),
                    "/api/shutdown": lambda: bridge.shutdown_headset(),
                    "/api/sleep-timer": lambda: bridge.start_sleep_timer(
                        float(body["minutes"]),
                        pause_media=bool(body.get("pause_media", True)),
                    ),
                    "/api/find-ping": lambda: bridge.start_find_ping(
                        float(body.get("duration_seconds", 20.0)),
                        ramp=bool(body.get("ramp", True)),
                    ),
                    "/api/find-ping/stop": lambda: bridge.stop_find_ping(),
                    "/api/volume-guard/reset": lambda: bridge.reset_volume_guard(
                        int(body["simulate_volume_pct"]) if body.get("simulate_volume_pct") is not None else None
                    ),
                    "/api/volume-guard/test": lambda: bridge.trigger_volume_guard_test(
                        int(body["volume_pct"]) if body.get("volume_pct") is not None else None
                    ),
                    "/api/scene": lambda: bridge.apply_scene(body),
                    "/api/config": lambda: bridge.update_config(body),
                    "/api/app-update/check": lambda: bridge.check_app_update(),
                    "/api/bluetooth/scan": lambda: bridge.get_bluetooth_devices(scan=True),
                    "/api/bluetooth/connect": lambda: bridge.connect_bluetooth(body.get("address"), bool(body.get("persist", True))),
                    "/api/bluetooth/disconnect": lambda: bridge.disconnect_bluetooth(body.get("address")),
                    "/api/adb/force-stop": lambda: bridge.adb_force_stop(),
                    "/api/bridge/reclaim": lambda: bridge.reclaim_local_bridge(),
                    "/api/handoff/to-phone": lambda: bridge.handoff_to_phone(
                        body.get("address"),
                        host_id=body.get("host_id"),
                        host_name=body.get("name"),
                        host_kind=body.get("kind"),
                        disconnect=bool(body.get("disconnect", False)),
                    ),
                    "/api/handoff/to-pc": lambda: bridge.handoff_to_pc(
                        body.get("address"),
                        pause_phone=bool(body.get("pause_phone", False)),
                        claim_spp=bool(body.get("claim_spp", False)),
                    ),
                    "/api/hosts/add": lambda: bridge.add_multipoint_device(
                        str(body.get("name") or ""),
                        str(body.get("kind") or "phone"),
                    ),
                    "/api/hosts/remove": lambda: bridge.remove_multipoint_device(
                        str(body.get("id") or body.get("host_id") or "")
                    ),
                    "/api/audio/switch-sink": lambda: bridge.switch_audio_sink(
                        body.get("address"),
                        body.get("sink"),
                        connect=bool(body.get("connect", False)),
                    ),
                }
                handler = routes.get(path)
                if handler is None:
                    self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(handler())
            except (KeyError, ValueError, TypeError, json.JSONDecodeError) as err:
                self._send_json({"ok": False, "error": str(err)}, HTTPStatus.BAD_REQUEST)
            except BridgeError as err:
                self._send_json(
                    {"ok": False, "error": str(err), "error_code": err.error_code, **err.meta},
                    HTTPStatus.SERVICE_UNAVAILABLE,
                )
            except Exception as err:
                self._send_json({"ok": False, "error": str(err), "error_code": "bt_error"}, HTTPStatus.SERVICE_UNAVAILABLE)

        def do_DELETE(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/sleep-timer":
                    self._send_json(bridge.cancel_sleep_timer())
                    return
                if path == "/api/find-ping":
                    self._send_json(bridge.stop_find_ping())
                    return
                self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)
            except Exception as err:
                self._send_json({"ok": False, "error": str(err)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return JBLHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="JBL Tune 770NC Linux Web UI Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8770, help="HTTP port (default: 8770)")
    parser.add_argument("--address", help="Bluetooth MAC address (auto-detected or loaded from config if omitted)")
    parser.add_argument("--demo", action="store_true", help="Run offline with simulated headset state")
    parser.add_argument("--raw", action="store_true", help="Log raw RACE TX/RX hex frames")
    parser.add_argument("--no-open", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--watch-stdin", action="store_true", help="Exit cleanly when stdin closes (desktop wrapper mode)")
    parser.add_argument("--reclaim-bridge", action="store_true", help="Stop stale local JBL bridge processes holding RFCOMM")
    args = parser.parse_args()

    if not WEB_DIR.is_dir():
        raise SystemExit(f"Missing web directory: {WEB_DIR}")

    bridge = HeadsetBridge(address=args.address, demo=args.demo, raw=args.raw, reclaim_bridge=args.reclaim_bridge)
    bridge.start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(bridge))
    server.daemon_threads = True
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}"
    mode = "DEMO MODE (simulated)" if args.demo else "LIVE BLUETOOTH (RFCOMM ch 21)"
    print(f"JBL Tune 770NC Control Center running at {url}  [{mode}]", flush=True)
    print(f"JBL_READY_URL={url}", flush=True)

    stop_once = threading.Event()

    def _shutdown_async() -> None:
        if stop_once.is_set():
            return
        stop_once.set()
        bridge.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        _shutdown_async()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    if args.watch_stdin:
        def _watch_parent_stdin() -> None:
            try:
                while sys.stdin.read(1):
                    pass
            except Exception:
                pass
            _shutdown_async()

        threading.Thread(target=_watch_parent_stdin, name="stdin-watch", daemon=True).start()

    if not args.no_open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        bridge.stop()
        server.server_close()


if __name__ == "__main__":
    main()
