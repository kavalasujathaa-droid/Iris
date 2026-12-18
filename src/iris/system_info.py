"""Real Windows hardware telemetry & capability detection (lightweight, cached).

Designed for low overhead on HP Victus 15 (8 GB RAM / 4 GB GPU):
- Uses Win32 ctypes (`GlobalMemoryStatusEx`, `GetSystemTimes`, `GetSystemPowerStatus`)
- Uses `shutil.disk_usage` for storage
- Queries NVIDIA GPU via `nvidia-smi` (cached) if available
- Uses WMI/CIM only for infrequent probes (brightness, GPU model, hardware caps)
- Never fakes unsupported controls like fan speed or keyboard RGB.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from typing import Any

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_last_cpu_times: tuple[int, int, int] | None = None
_gpu_cache: tuple[float, list[dict[str, Any]]] | None = None
_cap_cache: tuple[float, dict[str, Any]] | None = None


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def _ft_to_int(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def get_cpu_percent() -> float:
    global _last_cpu_times
    if sys.platform != "win32":
        return 0.0
    idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return 0.0
    cur = (_ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user))
    if _last_cpu_times is None:
        _last_cpu_times = cur
        time.sleep(0.05)
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        cur = (_ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user))
    d_idle = cur[0] - _last_cpu_times[0]
    d_total = (cur[1] - _last_cpu_times[1]) + (cur[2] - _last_cpu_times[2])
    _last_cpu_times = cur
    if d_total <= 0:
        return 0.0
    return round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 1)


def get_memory_info() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"total_gb": 0, "used_gb": 0, "available_gb": 0, "percent": 0}
    stat = _MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
    gb = 1024 ** 3
    total = stat.ullTotalPhys / gb
    avail = stat.ullAvailPhys / gb
    used = total - avail
    return {
        "total_gb": round(total, 2),
        "used_gb": round(used, 2),
        "available_gb": round(avail, 2),
        "percent": int(stat.dwMemoryLoad),
    }


def get_battery_info() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"present": False, "percent": None, "charging": False, "ac_online": None}
    ps = _SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)):
        return {"present": False, "percent": None, "charging": False, "ac_online": None}
    no_battery = (ps.BatteryFlag & 128) != 0 or ps.BatteryLifePercent == 255
    charging = (ps.BatteryFlag & 8) != 0
    ac_online = ps.ACLineStatus == 1
    pct = None if no_battery else int(ps.BatteryLifePercent)
    mins = None if ps.BatteryLifeTime == 0xFFFFFFFF else int(ps.BatteryLifeTime // 60)
    return {
        "present": not no_battery,
        "percent": pct,
        "charging": charging,
        "ac_online": ac_online,
        "minutes_remaining": mins,
        "status": "Charging" if charging else ("Plugged in" if ac_online else "On battery") if not no_battery else "Desktop (no battery)",
    }


def get_storage_info() -> list[dict[str, Any]]:
    drives: list[dict[str, Any]] = []
    if sys.platform == "win32":
        for letter in "CDEFGHIJ":
            root = f"{letter}:\\"
            if os.path.exists(root):
                try:
                    usage = shutil.disk_usage(root)
                    gb = 1024 ** 3
                    drives.append({
                        "drive": root,
                        "total_gb": round(usage.total / gb, 1),
                        "used_gb": round(usage.used / gb, 1),
                        "free_gb": round(usage.free / gb, 1),
                        "percent": round(usage.used / usage.total * 100, 1) if usage.total else 0.0,
                    })
                except OSError:
                    continue
    else:
        usage = shutil.disk_usage("/")
        gb = 1024 ** 3
        drives.append({
            "drive": "/",
            "total_gb": round(usage.total / gb, 1),
            "used_gb": round(usage.used / gb, 1),
            "free_gb": round(usage.free / gb, 1),
            "percent": round(usage.used / usage.total * 100, 1) if usage.total else 0.0,
        })
    return drives


def get_gpu_info(ttl_s: float = 10.0) -> list[dict[str, Any]]:
    global _gpu_cache
    now = time.monotonic()
    if _gpu_cache and now - _gpu_cache[0] < ttl_s:
        return _gpu_cache[1]
    gpus: list[dict[str, Any]] = []
    if shutil.which("nvidia-smi"):
        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=_NO_WINDOW,
            )
            if res.returncode == 0:
                for line in res.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 5:
                        gpus.append({
                            "name": parts[0],
                            "vram_total_mb": int(float(parts[1])),
                            "vram_used_mb": int(float(parts[2])),
                            "utilization_pct": int(float(parts[3])),
                            "temperature_c": int(float(parts[4])),
                            "vendor": "NVIDIA",
                        })
        except Exception:
            pass
    if not gpus and sys.platform == "win32":
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_VideoController | ForEach-Object { \"$($_.Name)|$($_.AdapterRAM)\" }",
                ],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
            if res.returncode == 0:
                for line in res.stdout.strip().splitlines():
                    if "|" in line:
                        name, ram = line.split("|", 1)
                        try:
                            vram_mb = int(int(ram.strip() or 0) / (1024 * 1024))
                        except ValueError:
                            vram_mb = 0
                        gpus.append({
                            "name": name.strip(),
                            "vram_total_mb": vram_mb,
                            "vram_used_mb": None,
                            "utilization_pct": None,
                            "temperature_c": None,
                            "vendor": "System",
                        })
        except Exception:
            pass
    _gpu_cache = (now, gpus)
    return gpus


def get_network_info() -> dict[str, Any]:
    local_ip = "Unavailable"
    online = False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            online = True
    except OSError:
        try:
            local_ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            pass
    return {
        "online": online,
        "hostname": socket.gethostname(),
        "local_ip": local_ip,
    }


def get_brightness() -> int | None:
    if sys.platform != "win32":
        return None
    try:
        res = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop).CurrentBrightness",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout.strip().isdigit():
            return int(res.stdout.strip())
    except Exception:
        pass
    return None


def probe_capabilities(force: bool = False) -> dict[str, Any]:
    """Detect real OS & hardware capabilities honestly."""
    global _cap_cache
    now = time.monotonic()
    if not force and _cap_cache and now - _cap_cache[0] < 60.0:
        return _cap_cache[1]

    brightness_val = get_brightness()
    brightness_supported = brightness_val is not None
    nvidia_present = bool(shutil.which("nvidia-smi"))
    caps = {
        "app_launcher": {"supported": True, "detail": "Start Menu, App Paths, PATH & common Windows apps with PID verification"},
        "web_and_search": {"supported": True, "detail": "Default browser, YouTube, WhatsApp Web/App, web search"},
        "file_operations": {"supported": True, "detail": "Open files/folders and bounded file search"},
        "volume_control": {"supported": sys.platform == "win32", "detail": "Windows audio endpoint keys & PowerShell CoreAudio"},
        "media_controls": {"supported": sys.platform == "win32", "detail": "Hardware media keys (play/pause, next, previous, stop)"},
        "brightness_control": {
            "supported": brightness_supported,
            "value": brightness_val,
            "detail": (
                f"WMI internal display brightness control available ({brightness_val}%)"
                if brightness_supported
                else "No WMI brightness interface reported (external monitor or restricted driver)"
            ),
        },
        "gpu_telemetry": {
            "supported": True,
            "detail": "nvidia-smi real-time GPU metrics" if nvidia_present else "Basic Win32_VideoController info",
        },
        "battery_telemetry": {"supported": get_battery_info()["present"], "detail": "Win32 GetSystemPowerStatus"},
        "fan_speed_control": {
            "supported": False,
            "detail": (
                "Unsupported via standard documented Windows APIs. Manufacturer-specific thermal/fan curves "
                "require OMEN Gaming Hub or signed vendor SDKs; IRIS will not bypass firmware security."
            ),
        },
        "keyboard_rgb_control": {
            "supported": False,
            "detail": (
                "Unsupported via standard documented Windows APIs. Backlight/RGB control requires HP OMEN "
                "Lighting SDK or vendor utility; IRIS reports this honestly instead of faking success."
            ),
        },
        "screen_capture": {
            "supported": True,
            "default_enabled": False,
            "detail": "Optional MSS / Windows.Graphics.Capture backend (disabled by default for privacy)",
        },
        "input_automation": {
            "supported": sys.platform == "win32",
            "detail": "Win32 SendInput + UI Automation (requires explicit opt-in & safety gate)",
        },
        "notifications": {"supported": sys.platform == "win32", "detail": "Windows Toast notifications with tray balloon fallback"},
    }
    _cap_cache = (now, caps)
    return caps


def get_system_snapshot() -> dict[str, Any]:
    return {
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cpu_percent": get_cpu_percent(),
        "cpu_cores": os.cpu_count() or 1,
        "memory": get_memory_info(),
        "battery": get_battery_info(),
        "storage": get_storage_info(),
        "gpus": get_gpu_info(),
        "network": get_network_info(),
        "timestamp": time.time(),
    }
