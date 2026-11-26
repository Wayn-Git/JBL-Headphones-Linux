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
import threading
import time
import webbrowser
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
    "low_battery_alert": True,
    "low_battery_threshold": 20,
    "reapply_scene_on_reconnect": False,
    "active_scene": None,
    "custom_scenes": [],
}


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
}
EQ_SLOT_NAMES = {0: "off", 1: "slot1", 3: "studio"}
HARDWARE_DEFAULT_FREQS = [200.0, 280.0, 400.0, 550.0, 770.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0]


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
        "icon": icon_m.group(1).strip() if icon_m else None,
        "has_airoha_uuid": has_airoha,
        "is_tune_770nc": is_tune,
        "is_jbl": is_jbl,
    }


def list_bluetooth_devices(scan: bool = False) -> list[dict[str, Any]]:
    if scan:
        try:
            _run_btctl(["--timeout", "5", "scan", "on"], timeout=7.5)
        except BridgeError:
            pass
    _, out = _run_btctl(["devices"], timeout=5.0)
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
                "is_tune_770nc": is_tune,
                "is_jbl": is_jbl,
            }
        if info.get("is_jbl") or info.get("is_tune_770nc") or info.get("has_airoha_uuid"):
            devices.append(info)
    devices.sort(key=lambda d: (not d["is_tune_770nc"], not d["connected"], not d["paired"], d["name"].lower()))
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


class HeadsetBridge:
    """Thread-safe wrapper around jbl.JBL770NC with persistent config and optional CLI demo mode."""

    def __init__(self, address: str | None = None, demo: bool = False, raw: bool = False):
        self.config = load_config()
        self.cli_address = address
        self.address = address or self.config.get("address")
        self.demo = demo
        self.raw = raw
        self._lock = threading.Lock()
        self._last_notified_low_bat = False
        self.audio = AudioMonitorHub(get_address=lambda: self.address, demo=demo)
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
                "nvkey": "0xEF03",
                "has_data": True,
                "bands": [{"freq": f, "gain": 0.0, "enable": False, "q": 2.0, "bw": f / 2.0, "type": 2} for f in HARDWARE_DEFAULT_FREQS],
            },
            "assistant": "native",
            "voice_prompts": "voice",
            "le_audio": False,
            "max_volume": True,
            "auto_off": {"enabled": True, "minutes": 30, "seconds": 1800},
            "color_id": 0,
            "serial": "SIMULATED-770NC",
            "hw_version": "0.1.0",
        }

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
        if "low_battery_alert" in patch:
            cfg["low_battery_alert"] = bool(patch["low_battery_alert"])
        if "low_battery_threshold" in patch:
            cfg["low_battery_threshold"] = max(5, min(50, int(patch["low_battery_threshold"])))
        if "reapply_scene_on_reconnect" in patch:
            cfg["reapply_scene_on_reconnect"] = bool(patch["reapply_scene_on_reconnect"])
        if "active_scene" in patch:
            cfg["active_scene"] = patch["active_scene"]
        if "custom_scenes" in patch and isinstance(patch["custom_scenes"], list):
            cfg["custom_scenes"] = [s for s in patch["custom_scenes"] if isinstance(s, dict) and s.get("id") and s.get("name")]
        self.config = save_config(cfg)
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

    def _with_headset(self, fn: Callable[[jbl.JBL770NC], Any]) -> Any:
        addr = self._resolve_address()
        with self._lock:
            last_err: OSError | None = None
            for attempt in range(2):
                with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM) as sock:
                    sock.settimeout(8)
                    try:
                        sock.connect((addr, jbl.CHANNEL))
                    except OSError as err:
                        last_err = err
                        if err.errno in (errno.EAGAIN, errno.EBUSY) and attempt == 0:
                            time.sleep(0.25)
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
                                {"address": addr, "device": info},
                            ) from err
                        if err.errno in (errno.ENOTCONN, errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT):
                            raise BridgeError(
                                f"Headset {addr} unreachable ({err.strerror or err}).",
                                "not_connected" if (info and info["paired"]) else "not_found",
                                {"address": addr, "device": info},
                            ) from err
                        raise BridgeError(f"Bluetooth error with {addr}: {err}", "bt_error", {"address": addr}) from err
                    sock.settimeout(0.25)
                    dev = jbl.JBL770NC(jbl.RaceTransport(sock, raw=self.raw))
                    return fn(dev)
            raise BridgeError(f"Bluetooth error with {addr}: {last_err}", "bt_error", {"address": addr})

    def _read_eq_curve_from_dev(self, dev: jbl.JBL770NC, slot: int | None = None) -> dict[str, Any]:
        active = dev.get_eq_preset()
        target_slot = slot if slot is not None else (active["index"] if active else 0)
        name = EQ_SLOT_NAMES.get(target_slot, active["name"] if active else f"slot{target_slot}")
        if target_slot == 0:
            return {
                "ok": True,
                "index": 0,
                "preset": "off",
                "nvkey": "0xEF00",
                "has_data": True,
                "bypassed": True,
                "bands": [{"freq": f, "gain": 0.0, "enable": False, "q": 2.0, "bw": round(f / 2.0, 2), "type": 2} for f in HARDWARE_DEFAULT_FREQS],
            }
        nvkey = jbl.NVKEY_PEQ_UI_BASE + target_slot
        raw = dev.read_nvkey(nvkey)
        parsed = jbl.parse_peq_ui_data(raw) if raw else None
        bands = parsed["bands"][:10] if (parsed and parsed.get("bands")) else []
        return {
            "ok": True,
            "index": target_slot,
            "preset": name,
            "nvkey": f"0x{nvkey:04X}",
            "has_data": bool(bands),
            "bypassed": False,
            "bands": bands,
        }

    def get_status(self) -> dict[str, Any]:
        if self.demo:
            return dict(self._demo_state)

        def _read(dev: jbl.JBL770NC) -> dict[str, Any]:
            anc = dev.get_anc_mode()
            anc_code_to_key = {
                0x00: "off",
                0x01: "on",
                0x02: "on",
                0x03: "on",
                0x04: "on",
                0x09: "talkthru",
                0x0A: "ambient",
                0x0B: "talkthru",
            }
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

            return {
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
                    "preset": EQ_SLOT_NAMES.get(eq["index"], eq["name"]) if eq else "off",
                    "nvkey": eq_curve["nvkey"],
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
                "color_id": col["color_id"] if col else None,
                "serial": sn["serial"] if sn else None,
                "hw_version": sn.get("hw_version") if sn else None,
            }

        return self._with_headset(_read)

    def connect_bluetooth(self, address: str | None = None, persist: bool = True) -> dict[str, Any]:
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
        if self.demo:
            return {"ok": True}
        target = (address or self.address or "").strip().upper()
        if not target:
            return {"ok": True}
        _run_btctl(["disconnect", target], timeout=8.0)
        return {"ok": True, "address": target}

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
            return {"ok": True, "message": "Stopped JBL Headphones app on Android phone."}
        except (OSError, subprocess.TimeoutExpired) as err:
            return {"ok": False, "error": str(err)}

    def set_anc(self, mode: str) -> dict[str, Any]:
        if mode not in jbl.ANC_WRITES:
            raise ValueError(f"Invalid ANC mode: {mode}")
        if self.demo:
            self._demo_state["anc"] = mode
            return {"ok": True, "mode": mode, "actual_mode": mode}
        res = self._with_headset(lambda d: d.set_anc_mode(mode))
        after = res.get("after")
        anc_code_to_key = {
            0x00: "off",
            0x01: "on",
            0x02: "on",
            0x03: "on",
            0x04: "on",
            0x09: "talkthru",
            0x0A: "ambient",
            0x0B: "talkthru",
        }
        actual_mode = anc_code_to_key.get(after["code"]) if after else None
        return {
            "ok": bool(res["ok"]),
            "mode": actual_mode or mode,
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
        return {"ok": True, "voiceaware": {"enabled": bool(enabled), "level": level}}

    def set_smart_av(self, mode: str) -> dict[str, Any]:
        if mode not in jbl.SMART_AV_PRESETS:
            raise ValueError(f"Invalid Smart Audio/Video mode: {mode}")
        aac, sbc, lat1, lat2 = jbl.SMART_AV_PRESETS[mode]
        if self.demo:
            self._demo_state["smart_av"] = {
                "mode": mode, "aac": aac, "sbc": sbc, "latency": lat1, "latency2": lat2,
            }
            return {"ok": True, "smart_av": self._demo_state["smart_av"]}
        self._with_headset(lambda d: d.set_smart_av_mode(mode))
        return {"ok": True, "smart_av": {"mode": mode, "aac": aac, "sbc": sbc, "latency": lat1, "latency2": lat2}}

    def set_balance(self, enabled: bool, offset: int = 0) -> dict[str, Any]:
        level = max(jbl.BALANCE_MIN, min(jbl.BALANCE_MAX, jbl.BALANCE_CENTER + int(offset)))
        real_offset = level - jbl.BALANCE_CENTER
        if self.demo:
            self._demo_state["balance"] = {"enabled": bool(enabled), "offset": real_offset, "level": level}
            return {"ok": True, "balance": self._demo_state["balance"]}
        self._with_headset(lambda d: d.set_lr_balance(bool(enabled), level))
        return {"ok": True, "balance": {"enabled": bool(enabled), "offset": real_offset, "level": level}}

    def set_eq(self, enabled: bool, preset: str = "studio", index: int | None = None) -> dict[str, Any]:
        if index is not None:
            slot = int(index)
        elif not enabled or preset == "off":
            slot = 0
        else:
            slot = EQ_PRESET_SLOTS.get(preset, 3)
        name = EQ_SLOT_NAMES.get(slot, preset if enabled else "off")
        if self.demo:
            self._demo_state["eq"] = {
                "enabled": slot != 0,
                "index": slot,
                "preset": name,
                "nvkey": f"0x{jbl.NVKEY_PEQ_UI_BASE + slot:04X}",
                "has_data": True,
                "bands": self._demo_state["eq"]["bands"],
            }
            return {"ok": True, "eq": self._demo_state["eq"]}

        def _set_and_read(dev: jbl.JBL770NC) -> dict[str, Any]:
            dev.set_eq_preset(slot)
            time.sleep(0.15)
            curve = self._read_eq_curve_from_dev(dev, slot)
            return {
                "ok": True,
                "eq": {
                    "enabled": slot != 0,
                    "index": slot,
                    "preset": name,
                    "nvkey": curve["nvkey"],
                    "has_data": curve["has_data"],
                    "bands": curve["bands"],
                },
            }

        return self._with_headset(_set_and_read)

    def get_eq_curve(self, slot: int | None = None) -> dict[str, Any]:
        if self.demo:
            eq = self._demo_state["eq"]
            target_slot = slot if slot is not None else eq["index"]
            return {
                "ok": True,
                "index": target_slot,
                "preset": EQ_SLOT_NAMES.get(target_slot, eq["preset"]),
                "nvkey": f"0x{jbl.NVKEY_PEQ_UI_BASE + target_slot:04X}",
                "has_data": True,
                "bypassed": target_slot == 0,
                "bands": eq["bands"],
            }
        return self._with_headset(lambda d: self._read_eq_curve_from_dev(d, slot))

    def apply_scene(self, patch: dict[str, Any]) -> dict[str, Any]:
        if self.demo:
            st = self._demo_state
            if "anc" in patch and patch["anc"] in jbl.ANC_WRITES:
                st["anc"] = patch["anc"]
            if "vaOn" in patch or "va" in patch:
                st["voiceaware"] = {
                    "enabled": bool(patch.get("vaOn", st["voiceaware"]["enabled"])),
                    "level": patch.get("va", st["voiceaware"]["level"]),
                }
            if "av" in patch and patch["av"] in jbl.SMART_AV_PRESETS:
                aac, sbc, lat1, lat2 = jbl.SMART_AV_PRESETS[patch["av"]]
                st["smart_av"] = {"mode": patch["av"], "aac": aac, "sbc": sbc, "latency": lat1, "latency2": lat2}
            if "eq" in patch:
                slot = EQ_PRESET_SLOTS.get(patch["eq"], 3)
                st["eq"]["enabled"] = slot != 0
                st["eq"]["index"] = slot
                st["eq"]["preset"] = EQ_SLOT_NAMES.get(slot, patch["eq"])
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
            return {"ok": True, "status": dict(st)}

        def _apply(dev: jbl.JBL770NC) -> dict[str, Any]:
            if "anc" in patch and patch["anc"] in jbl.ANC_WRITES:
                dev.set_anc_mode(patch["anc"])
            if "vaOn" in patch or "va" in patch:
                va_en = bool(patch.get("vaOn", True))
                va_lvl = jbl.VOICEAWARE_LEVELS.get(patch.get("va"))
                dev.set_voiceaware(va_en, va_lvl)
            if "av" in patch and patch["av"] in jbl.SMART_AV_PRESETS:
                dev.set_smart_av_mode(patch["av"])
            if "eq" in patch:
                slot = EQ_PRESET_SLOTS.get(patch["eq"], 3)
                dev.set_eq_preset(slot)
            if "maxVol" in patch:
                dev.set_max_volume(bool(patch["maxVol"]))
            if "apoOn" in patch or "apo" in patch:
                mins = max(1, min(1080, int(patch.get("apo", 30))))
                dev.set_auto_off(bool(patch.get("apoOn", True)), mins)
            if "prompts" in patch and patch["prompts"] in ("voice", "tone", "off"):
                dev.set_voice_prompts(patch["prompts"])
            if "balOn" in patch or "bal" in patch:
                level = max(jbl.BALANCE_MIN, min(jbl.BALANCE_MAX, jbl.BALANCE_CENTER + int(patch.get("bal", 0))))
                dev.set_lr_balance(bool(patch.get("balOn", False)), level)
            return {"ok": True}

        return self._with_headset(_apply)

    def set_assistant(self, mode: str) -> dict[str, Any]:
        if mode not in jbl.AI_MODES:
            raise ValueError(f"Invalid assistant mode: {mode}")
        if self.demo:
            self._demo_state["assistant"] = mode
            return {"ok": True, "assistant": mode}
        self._with_headset(lambda d: d.set_voice_assistant(jbl.AI_MODES[mode]))
        return {"ok": True, "assistant": mode}

    def set_voice_prompts(self, mode: str) -> dict[str, Any]:
        if mode not in ("voice", "tone", "off"):
            raise ValueError(f"Invalid voice-prompts mode: {mode}")
        if self.demo:
            self._demo_state["voice_prompts"] = mode
            return {"ok": True, "voice_prompts": mode}
        self._with_headset(lambda d: d.set_voice_prompts(mode))
        return {"ok": True, "voice_prompts": mode}

    def set_le_audio(self, enabled: bool) -> dict[str, Any]:
        if self.demo:
            self._demo_state["le_audio"] = bool(enabled)
            return {"ok": True, "le_audio": bool(enabled), "note": "Headset may reboot/reconnect."}
        self._with_headset(lambda d: d.set_le_audio(bool(enabled)))
        return {"ok": True, "le_audio": bool(enabled), "note": "Headset may reboot/reconnect."}

    def set_max_volume(self, enabled: bool) -> dict[str, Any]:
        if self.demo:
            self._demo_state["max_volume"] = bool(enabled)
            return {"ok": True, "max_volume": bool(enabled)}
        self._with_headset(lambda d: d.set_max_volume(bool(enabled)))
        return {"ok": True, "max_volume": bool(enabled)}

    def set_auto_off(self, enabled: bool, minutes: int = 30) -> dict[str, Any]:
        mins = max(1, min(1080, int(minutes)))
        if self.demo:
            self._demo_state["auto_off"] = {"enabled": bool(enabled), "minutes": mins, "seconds": mins * 60}
            return {"ok": True, "auto_off": self._demo_state["auto_off"]}
        self._with_headset(lambda d: d.set_auto_off(bool(enabled), mins))
        return {"ok": True, "auto_off": {"enabled": bool(enabled), "minutes": mins, "seconds": mins * 60}}


def make_handler(bridge: HeadsetBridge):
    class JBLHandler(SimpleHTTPRequestHandler):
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
                    devs = list_bluetooth_devices(scan=False)
                    self._send_json({"ok": True, "devices": devs, "selected": bridge.address})
                    return
                if path == "/api/audio-status":
                    self._send_json(bridge.audio.snapshot())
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
                    "/api/eq": lambda: bridge.set_eq(bool(body["enabled"]), str(body.get("preset", "studio")), body.get("index")),
                    "/api/assistant": lambda: bridge.set_assistant(str(body["mode"])),
                    "/api/voice-prompts": lambda: bridge.set_voice_prompts(str(body["mode"])),
                    "/api/le-audio": lambda: bridge.set_le_audio(bool(body["enabled"])),
                    "/api/max-volume": lambda: bridge.set_max_volume(bool(body["enabled"])),
                    "/api/auto-off": lambda: bridge.set_auto_off(bool(body["enabled"]), int(body.get("minutes", 30))),
                    "/api/scene": lambda: bridge.apply_scene(body),
                    "/api/config": lambda: bridge.update_config(body),
                    "/api/bluetooth/scan": lambda: {"ok": True, "devices": list_bluetooth_devices(scan=True), "selected": bridge.address},
                    "/api/bluetooth/connect": lambda: bridge.connect_bluetooth(body.get("address"), bool(body.get("persist", True))),
                    "/api/bluetooth/disconnect": lambda: bridge.disconnect_bluetooth(body.get("address")),
                    "/api/adb/force-stop": lambda: bridge.adb_force_stop(),
                }
                handler = routes.get(path)
                if handler is None:
                    self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(handler())
            except (KeyError, ValueError, json.JSONDecodeError) as err:
                self._send_json({"ok": False, "error": str(err)}, HTTPStatus.BAD_REQUEST)
            except BridgeError as err:
                self._send_json(
                    {"ok": False, "error": str(err), "error_code": err.error_code, **err.meta},
                    HTTPStatus.SERVICE_UNAVAILABLE,
                )
            except Exception as err:
                self._send_json({"ok": False, "error": str(err), "error_code": "bt_error"}, HTTPStatus.SERVICE_UNAVAILABLE)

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
    args = parser.parse_args()

    if not WEB_DIR.is_dir():
        raise SystemExit(f"Missing web directory: {WEB_DIR}")

    bridge = HeadsetBridge(address=args.address, demo=args.demo, raw=args.raw)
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
        bridge.audio.stop()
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
        bridge.audio.stop()
        server.server_close()


if __name__ == "__main__":
    main()
