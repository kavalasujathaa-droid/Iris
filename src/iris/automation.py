"""Verified Windows desktop automation engine for IRIS.

Enforces the strict action execution pipeline:
    User command -> Intent/Tool -> Capability & safety validation
    -> Action execution -> Result verification -> Natural-language response

Never claims an application opened unless process creation or an active
matching process is verified. Vendor-locked hardware controls (fan speed,
keyboard RGB) honestly return unsupported status.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

from .db import IrisDatabase
from .permissions import PermissionManager
from .system_info import get_brightness, get_system_snapshot, probe_capabilities

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Well-known Windows app aliases -> (executable / URI candidates, process match tokens)
KNOWN_APPS: dict[str, tuple[list[str], list[str]]] = {
    "notepad": (["notepad.exe"], ["notepad"]),
    "calculator": (["calc.exe"], ["calculator", "calc"]),
    "calc": (["calc.exe"], ["calculator", "calc"]),
    "paint": (["mspaint.exe"], ["mspaint"]),
    "explorer": (["explorer.exe"], ["explorer"]),
    "file explorer": (["explorer.exe"], ["explorer"]),
    "files": (["explorer.exe"], ["explorer"]),
    "task manager": (["taskmgr.exe"], ["taskmgr"]),
    "cmd": (["cmd.exe"], ["cmd"]),
    "command prompt": (["cmd.exe"], ["cmd"]),
    "terminal": (["wt.exe", "powershell.exe"], ["windowsterminal", "powershell", "wt"]),
    "powershell": (["powershell.exe"], ["powershell"]),
    "settings": (["ms-settings:"], ["systemsettings"]),
    "control panel": (["control.exe"], ["control", "explorer"]),
    "chrome": (
        [
            "chrome.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
        ["chrome"],
    ),
    "google chrome": (
        [
            "chrome.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
        ["chrome"],
    ),
    "edge": (
        [
            "msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
        ["msedge"],
    ),
    "microsoft edge": (
        [
            "msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        ],
        ["msedge"],
    ),
    "firefox": (
        [
            "firefox.exe",
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
        ],
        ["firefox"],
    ),
    "vscode": (
        ["code.cmd", "code.exe", "Code.exe"],
        ["code"],
    ),
    "vs code": (
        ["code.cmd", "code.exe", "Code.exe"],
        ["code"],
    ),
    "visual studio code": (
        ["code.cmd", "code.exe", "Code.exe"],
        ["code"],
    ),
    "spotify": (["spotify:", "spotify.exe"], ["spotify"]),
    "discord": (["discord:", "Discord.exe"], ["discord"]),
    "whatsapp": (["whatsapp:", "WhatsApp.exe"], ["whatsapp"]),
    "telegram": (["tg:", "Telegram.exe"], ["telegram"]),
    "word": (["winword.exe"], ["winword"]),
    "excel": (["excel.exe"], ["excel"]),
    "powerpoint": (["powerpnt.exe"], ["powerpnt"]),
    "snipping tool": (["ms-screenclip:"], ["snippingtool", "screenclip"]),
    "camera": (["microsoft.windows.camera:"], ["windowscamera"]),
    "clock": (["ms-clock:"], ["time"]),
    "store": (["ms-windows-store:"], ["winstore"]),
}

SITE_SHORTCUTS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "whatsapp": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "reddit": "https://www.reddit.com",
    "instagram": "https://www.instagram.com",
    "x": "https://x.com",
    "twitter": "https://x.com",
    "linkedin": "https://www.linkedin.com",
    "spotify web": "https://open.spotify.com",
    "netflix": "https://www.netflix.com",
}

SENSITIVE_PROCESSES = frozenset({
    "explorer", "svchost", "csrss", "wininit", "winlogon", "lsass", "services",
    "smss", "dwm", "taskmgr", "system", "registry", "securityhealthservice",
    "msmpeng", "powershell", "cmd", "windowsterminal", "code", "iris",
})

# Win32 virtual keys for volume and media control
_VK_MAP = {
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
    "play_pause": 0xB3,
}


def _send_vk(vk_code: int, presses: int = 1) -> bool:
    if sys.platform != "win32":
        return False
    KEYEVENTF_KEYUP = 0x0002
    user32 = ctypes.windll.user32
    for _ in range(max(1, min(25, presses))):
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.02)
    return True


def _list_running_processes() -> list[tuple[int, str]]:
    if sys.platform != "win32":
        return []
    try:
        res = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=_NO_WINDOW,
        )
        if res.returncode != 0:
            return []
        procs: list[tuple[int, str]] = []
        for line in res.stdout.splitlines():
            parts = [p.strip().strip('"') for p in line.split('","')]
            if len(parts) >= 2:
                name = parts[0]
                try:
                    pid = int(parts[1])
                except ValueError:
                    continue
                procs.append((pid, name))
        return procs
    except Exception:
        return []


def _find_matching_pids(tokens: list[str]) -> list[tuple[int, str]]:
    low_tokens = [t.lower().removesuffix(".exe") for t in tokens if t]
    matches: list[tuple[int, str]] = []
    for pid, name in _list_running_processes():
        stem = name.lower().removesuffix(".exe")
        if any(stem == tok or tok in stem for tok in low_tokens):
            matches.append((pid, name))
    return matches


def _discover_start_menu_shortcut(query: str) -> Path | None:
    if sys.platform != "win32":
        return None
    q = query.strip().lower()
    dirs = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
    ]
    best: Path | None = None
    for root in dirs:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == q:
                return lnk
            if q in stem and best is None and "uninstall" not in stem:
                best = lnk
    return best


def list_installed_apps(limit: int = 80) -> list[dict[str, str]]:
    apps: list[dict[str, str]] = []
    seen: set[str] = set()
    if sys.platform != "win32":
        return apps
    dirs = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
    ]
    for root in dirs:
        if not root.is_dir():
            continue
        for lnk in sorted(root.rglob("*.lnk")):
            name = lnk.stem.strip()
            low = name.lower()
            if low in seen or "uninstall" in low or "readme" in low or "help" in low:
                continue
            seen.add(low)
            apps.append({"name": name, "path": str(lnk)})
            if len(apps) >= limit:
                return apps
    return apps


def send_windows_toast(title: str, body: str) -> dict[str, Any]:
    """Show a native Windows toast notification (graceful failure if blocked)."""
    if sys.platform != "win32":
        return {"ok": False, "reason": "Windows toast notifications are only available on Windows."}
    safe_title = title.replace("'", "''").replace("<", "").replace(">", "")[:100]
    safe_body = body.replace("'", "''").replace("<", "").replace(">", "")[:240]
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$nodes = $xml.GetElementsByTagName('text');"
        f"$nodes.Item(0).AppendChild($xml.CreateTextNode('{safe_title}')) > $null;"
        f"$nodes.Item(1).AppendChild($xml.CreateTextNode('{safe_body}')) > $null;"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('IRIS').Show($toast);"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=_NO_WINDOW,
        )
        if res.returncode == 0:
            return {"ok": True, "method": "winrt_toast"}
        return {"ok": False, "method": "winrt_toast", "error": res.stderr.strip()[:200]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


class AutomationEngine:
    """Executes verified Windows actions through permission & safety gates."""

    def __init__(self, db: IrisDatabase, permissions: PermissionManager):
        self.db = db
        self.permissions = permissions
        self.last_results: list[dict[str, Any]] = []

    def _record(self, action: str, ok: bool, message: str, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        entry = {
            "action": action,
            "ok": ok,
            "verified": ok,
            "message": message,
            "detail": detail or {},
            "timestamp": time.time(),
        }
        self.last_results.insert(0, entry)
        self.last_results = self.last_results[:50]
        self.db.log_audit("automation", action, "ok" if ok else "failed", message[:300])
        return entry

    async def execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Dispatch Gemini function calls or UI automation requests."""
        if name == "open_application":
            return await self.open_app(str(args.get("app_name", "")))
        if name == "close_application":
            return await self.close_app(str(args.get("app_name", "")))
        if name == "open_website":
            return await self.open_website(str(args.get("target", "")), str(args.get("query", "")))
        if name == "search_files":
            return await asyncio.to_thread(self.search_files, str(args.get("query", "")))
        if name == "set_volume":
            return await asyncio.to_thread(self.set_volume, str(args.get("action", "up")), args.get("level"))
        if name == "set_brightness":
            return await asyncio.to_thread(self.set_brightness, int(args.get("level", 70)))
        if name == "media_control":
            return await asyncio.to_thread(self.media_control, str(args.get("action", "play_pause")))
        if name == "get_system_status":
            return await asyncio.to_thread(self.get_status, str(args.get("metric", "all")))
        if name == "create_reminder":
            mins = args.get("minutes_from_now")
            due = time.time() + float(mins) * 60.0 if mins is not None else None
            r = self.db.add_reminder(str(args.get("title", "Reminder")), due_at=due)
            return self._record("create_reminder", True, f"Reminder saved: {r['title']}", r)
        if name == "create_note":
            n = self.db.add_note(
                str(args.get("title", "Note")),
                str(args.get("content", "")),
                "todo" if args.get("kind") == "todo" else "note",
            )
            return self._record("create_note", True, f"Saved {n['kind']}: {n['title']}", n)
        if name == "fan_speed_control":
            caps = probe_capabilities()
            return self._record("fan_speed_control", False, caps["fan_speed_control"]["detail"])
        if name == "keyboard_rgb_control":
            caps = probe_capabilities()
            return self._record("keyboard_rgb_control", False, caps["keyboard_rgb_control"]["detail"])
        return self._record(name, False, f"Unknown automation action: {name}")

    async def open_app(self, app_name: str) -> dict[str, Any]:
        if not self.permissions.is_granted("app_launch"):
            return self._record("open_application", False, "App launching is disabled in Privacy & Permissions.")
        clean = app_name.strip()
        if not clean:
            return self._record("open_application", False, "No application name was provided.")

        low = clean.lower()
        if low in ("youtube",):
            return await self.open_website("youtube")
        if low in ("whatsapp web",):
            return await self.open_website("whatsapp")

        candidates, match_tokens = KNOWN_APPS.get(low, ([clean, f"{clean}.exe"], [clean]))
        before_pids = {pid for pid, _ in await asyncio.to_thread(_find_matching_pids, match_tokens)}

        # Try known candidates
        launched_via = ""
        spawned_pid: int | None = None
        for cand in candidates:
            try:
                if cand.endswith(":"):
                    if sys.platform == "win32":
                        os.startfile(cand)
                        launched_via = cand
                        break
                else:
                    exe_path = cand if Path(cand).is_absolute() and Path(cand).exists() else shutil.which(cand)
                    if exe_path:
                        proc = subprocess.Popen([exe_path], creationflags=_NO_WINDOW)
                        spawned_pid = proc.pid
                        launched_via = exe_path
                        break
            except OSError:
                continue

        # Fallback: Start Menu shortcut discovery
        if not launched_via and sys.platform == "win32":
            shortcut = await asyncio.to_thread(_discover_start_menu_shortcut, clean)
            if shortcut is not None:
                try:
                    os.startfile(str(shortcut))
                    launched_via = str(shortcut)
                    match_tokens = list(set(match_tokens + [shortcut.stem.lower()]))
                except OSError:
                    pass

        # WhatsApp special fallback to WhatsApp Web when desktop app is not installed
        if not launched_via and low == "whatsapp":
            web_res = await self.open_website("whatsapp")
            if web_res["ok"]:
                return self._record(
                    "open_application",
                    True,
                    "WhatsApp desktop app was not found, so I opened WhatsApp Web in your browser.",
                    {"fallback": "web", "url": "https://web.whatsapp.com"},
                )

        if not launched_via:
            return self._record(
                "open_application",
                False,
                f"Could not find installed application '{clean}'. Nothing was launched.",
                {"app_name": clean},
            )

        # VERIFY actual process started (never fake success!)
        await asyncio.sleep(0.9)
        if spawned_pid is not None:
            after_matches = await asyncio.to_thread(_find_matching_pids, match_tokens)
            new_pids = [p for p in after_matches if p[0] not in before_pids]
            if new_pids or after_matches:
                return self._record(
                    "open_application",
                    True,
                    f"Opened {clean} and verified it is running (PID {(new_pids or after_matches)[0][0]}).",
                    {"app_name": clean, "pid": (new_pids or after_matches)[0][0], "launched_via": launched_via},
                )
            # Check if spawned PID is still alive even if renamed
            try:
                os.kill(spawned_pid, 0)
                return self._record(
                    "open_application",
                    True,
                    f"Opened {clean} (PID {spawned_pid} verified alive).",
                    {"app_name": clean, "pid": spawned_pid, "launched_via": launched_via},
                )
            except OSError:
                return self._record(
                    "open_application",
                    False,
                    f"Launched {clean}, but could not verify that its process stayed running.",
                    {"app_name": clean, "launched_via": launched_via},
                )

        # URI / shortcut launch verification
        after_matches = await asyncio.to_thread(_find_matching_pids, match_tokens)
        if after_matches:
            return self._record(
                "open_application",
                True,
                f"Opened {clean} and verified process '{after_matches[0][1]}' (PID {after_matches[0][0]}).",
                {"app_name": clean, "pid": after_matches[0][0], "launched_via": launched_via},
            )
        return self._record(
            "open_application",
            False,
            f"Launch command was sent for {clean} ({launched_via}), but Windows did not show a verified running process yet.",
            {"app_name": clean, "launched_via": launched_via},
        )

    async def close_app(self, app_name: str) -> dict[str, Any]:
        if not self.permissions.is_granted("app_close"):
            return self._record("close_application", False, "Closing apps is disabled in Privacy & Permissions.")
        clean = app_name.strip().lower().removesuffix(".exe")
        if not clean:
            return self._record("close_application", False, "No application name was provided.")

        _, match_tokens = KNOWN_APPS.get(clean, ([clean], [clean]))
        matches = await asyncio.to_thread(_find_matching_pids, match_tokens)
        if not matches:
            return self._record("close_application", False, f"No running process matched '{app_name}'.")

        is_sensitive = any(
            m[1].lower().removesuffix(".exe") in SENSITIVE_PROCESSES for m in matches
        )
        if is_sensitive:
            approved = await self.permissions.request_confirmation(
                "close_application",
                f"Close sensitive application '{matches[0][1]}' ({len(matches)} process(es))?",
                risk="high",
            )
            if not approved:
                return self._record("close_application", False, f"Closing '{app_name}' was denied or timed out.")

        # Request graceful close first (no /F!)
        closed_pids: list[int] = []
        for pid, pname in matches:
            res = await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/PID", str(pid)],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
            if res.returncode == 0:
                closed_pids.append(pid)

        await asyncio.sleep(0.5)
        still_running = await asyncio.to_thread(_find_matching_pids, match_tokens)
        if not still_running and closed_pids:
            return self._record("close_application", True, f"Closed {app_name} gracefully and verified it exited.", {"closed_pids": closed_pids})
        if closed_pids:
            return self._record("close_application", True, f"Sent close signal to {len(closed_pids)} process(es) of {app_name}; {len(still_running)} still closing (possibly unsaved work dialog).", {"closed_pids": closed_pids, "remaining": len(still_running)})
        return self._record("close_application", False, f"Windows could not close {app_name} gracefully (may require confirmation inside the app or elevated rights).")

    async def open_website(self, target: str, query: str = "") -> dict[str, Any]:
        if not self.permissions.is_granted("web_access"):
            return self._record("open_website", False, "Web access is disabled in Privacy & Permissions.")
        t = target.strip()
        q = query.strip()
        low = t.lower()

        if low == "youtube" and q:
            url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
        elif low in ("search", "google", "web") and q:
            url = f"https://www.google.com/search?q={urllib.parse.quote_plus(q)}"
        elif low in SITE_SHORTCUTS:
            url = SITE_SHORTCUTS[low]
        elif t.startswith(("http://", "https://")):
            url = t
        elif "." in t and " " not in t:
            url = f"https://{t}"
        else:
            search_term = f"{t} {q}".strip()
            url = f"https://www.google.com/search?q={urllib.parse.quote_plus(search_term)}"

        # Reject non-http/https schemes for safety
        if not url.startswith(("https://", "http://")):
            return self._record("open_website", False, f"Blocked unsafe URL scheme for '{target}'.")

        opened = await asyncio.to_thread(webbrowser.open, url, 2)
        if opened:
            return self._record("open_website", True, f"Opened {url} in your default browser.", {"url": url})
        return self._record("open_website", False, f"Browser did not confirm opening {url}.", {"url": url})

    def search_files(self, query: str, limit: int = 20) -> dict[str, Any]:
        if not self.permissions.is_granted("file_access"):
            return self._record("search_files", False, "File access is disabled in Privacy & Permissions.")
        q = query.strip().lower()
        if len(q) < 2:
            return self._record("search_files", False, "Please enter at least 2 characters to search files.")

        home = Path.home()
        roots = [home / name for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos") if (home / name).is_dir()]
        results: list[dict[str, Any]] = []
        deadline = time.monotonic() + 3.5

        for root in roots:
            if time.monotonic() > deadline or len(results) >= limit:
                break
            for dirpath, dirnames, filenames in os.walk(root):
                if time.monotonic() > deadline or len(results) >= limit:
                    break
                # Skip noisy/hidden directories
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in ("node_modules", "__pycache__", ".git")]
                depth = len(Path(dirpath).relative_to(root).parts)
                if depth > 4:
                    dirnames.clear()
                    continue
                for fname in filenames:
                    if q in fname.lower():
                        full = Path(dirpath) / fname
                        try:
                            st = full.stat()
                            results.append({"name": fname, "path": str(full), "size_bytes": st.st_size, "modified": st.st_mtime})
                        except OSError:
                            continue
                        if len(results) >= limit:
                            break
        return self._record("search_files", True, f"Found {len(results)} matching file(s) for '{query}'.", {"results": results, "count": len(results)})

    def open_path(self, path_str: str) -> dict[str, Any]:
        if not self.permissions.is_granted("file_access"):
            return self._record("open_path", False, "File access is disabled in Privacy & Permissions.")
        p = Path(path_str).expanduser()
        if not p.exists():
            return self._record("open_path", False, f"Path does not exist: {path_str}")
        if sys.platform == "win32":
            os.startfile(str(p))
            return self._record("open_path", True, f"Opened {p.name}.", {"path": str(p)})
        return self._record("open_path", False, "Opening files is only implemented on Windows.")

    def set_volume(self, action: str, level: int | None = None) -> dict[str, Any]:
        if sys.platform != "win32":
            return self._record("set_volume", False, "Volume control requires Windows.")
        act = action.strip().lower()
        if act == "mute":
            _send_vk(_VK_MAP["volume_mute"], 1)
            return self._record("set_volume", True, "Toggled Windows audio mute.")
        if act == "up":
            steps = max(1, min(15, int((level or 10) / 2)))
            _send_vk(_VK_MAP["volume_up"], steps)
            return self._record("set_volume", True, f"Raised system volume ({steps * 2}% approximate step).")
        if act == "down":
            steps = max(1, min(15, int((level or 10) / 2)))
            _send_vk(_VK_MAP["volume_down"], steps)
            return self._record("set_volume", True, f"Lowered system volume ({steps * 2}% approximate step).")
        if act == "set" and level is not None:
            target = max(0, min(100, int(level)))
            # Zero out with 50 down steps then climb accurately in 2% steps
            _send_vk(_VK_MAP["volume_down"], 50)
            time.sleep(0.05)
            steps = round(target / 2)
            if steps > 0:
                _send_vk(_VK_MAP["volume_up"], steps)
            return self._record("set_volume", True, f"Set system volume to approximately {target}%.", {"level": target})
        return self._record("set_volume", False, f"Unknown volume action '{action}'.")

    def set_brightness(self, level: int) -> dict[str, Any]:
        if sys.platform != "win32":
            return self._record("set_brightness", False, "Brightness control requires Windows.")
        target = max(0, min(100, int(level)))
        try:
            ps = (
                f"$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop; "
                f"$m.WmiSetBrightness(1, {target}) | Out-Null"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
            if res.returncode != 0:
                return self._record(
                    "set_brightness",
                    False,
                    "Display brightness control is unsupported on this monitor/driver (WMI interface unavailable).",
                )
            verified = get_brightness()
            if verified is not None:
                return self._record(
                    "set_brightness",
                    True,
                    f"Display brightness updated and verified at {verified}%.",
                    {"requested": target, "verified_level": verified},
                )
            return self._record("set_brightness", True, f"Brightness set command accepted ({target}%).", {"requested": target})
        except Exception as exc:
            return self._record("set_brightness", False, f"Brightness adjustment failed: {str(exc)[:160]}")

    def media_control(self, action: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return self._record("media_control", False, "Media controls require Windows.")
        act = action.strip().lower().replace(" ", "_").replace("-", "_")
        aliases = {"play": "play_pause", "pause": "play_pause", "skip": "next", "prev": "previous", "back": "previous"}
        key = aliases.get(act, act)
        vk = _VK_MAP.get(key)
        if vk is None:
            return self._record("media_control", False, f"Unknown media action '{action}'.")
        _send_vk(vk, 1)
        return self._record("media_control", True, f"Sent media control command: {key}.")

    def get_status(self, metric: str = "all") -> dict[str, Any]:
        snap = get_system_snapshot()
        m = metric.strip().lower()
        if m == "cpu":
            return self._record("get_system_status", True, f"CPU usage is {snap['cpu_percent']}% across {snap['cpu_cores']} logical cores.", snap)
        if m in ("ram", "memory"):
            mem = snap["memory"]
            return self._record("get_system_status", True, f"RAM usage is {mem['used_gb']} GB / {mem['total_gb']} GB ({mem['percent']}%).", mem)
        if m == "gpu":
            gpus = snap["gpus"]
            summary = ", ".join(g["name"] for g in gpus) if gpus else "No GPU reported"
            return self._record("get_system_status", True, f"GPU: {summary}", {"gpus": gpus})
        if m == "battery":
            bat = snap["battery"]
            msg = f"Battery is at {bat['percent']}% ({bat['status']})." if bat["present"] else "No battery detected (desktop AC power)."
            return self._record("get_system_status", True, msg, bat)
        if m == "storage":
            parts = [f"{d['drive']} {d['free_gb']} GB free of {d['total_gb']} GB ({d['percent']}% used)" for d in snap["storage"]]
            return self._record("get_system_status", True, "Storage: " + "; ".join(parts), {"storage": snap["storage"]})
        if m == "network":
            net = snap["network"]
            return self._record("get_system_status", True, f"Network is {'online' if net['online'] else 'offline'} (IP: {net['local_ip']}).", net)
        return self._record("get_system_status", True, f"CPU {snap['cpu_percent']}% | RAM {snap['memory']['percent']}% | Network {'Online' if snap['network']['online'] else 'Offline'}", snap)

    async def quick_intent_match(self, text: str) -> dict[str, Any] | None:
        """Fast deterministic local intent matcher for instant Windows commands.

        Works even when offline or without an API key for core local tasks.
        Returns None when the request should be routed to Gemini AI.
        """
        raw = text.strip()
        low = raw.lower()
        # Normalize common offline-ASR spaced/clipped tokens (e.g. Vosk outputs)
        low = re.sub(r"\bc\s+p\s+u\b", "cpu", low)
        low = re.sub(r"\br\s+a\s+m\b", "ram", low)
        low = re.sub(r"\bg\s+p\s+u\b", "gpu", low)
        low = re.sub(r"\byou\s+tube\b", "youtube", low)
        low = re.sub(r"\bwhats\s+app\b", "whatsapp", low)
        low = re.sub(r"\bnote\s+pad\b", "notepad", low)
        low = re.sub(r"\bpower\s+shell\b", "powershell", low)
        low = re.sub(r"\bstats\b", "status", low)

        if m := re.fullmatch(r"(?:open|launch|start)\s+youtube(?:\s+(?:and\s+)?(?:search|play|for)\s+(.+))?", low):
            return await self.open_website("youtube", (m.group(1) or "").strip())
        if m := re.fullmatch(r"(?:open|launch|start)\s+whatsapp(?:\s+web)?", low):
            return await self.open_website("whatsapp") if "web" in low else await self.open_app("whatsapp")
        if m := re.fullmatch(r"(?:search(?:\s+the\s+web|\s+google)?\s+for|google)\s+(.+)", low):
            return await self.open_website("google", m.group(1).strip())
        if m := re.fullmatch(r"(?:open|launch|start)\s+(notepad|calculator|calc|chrome|edge|vscode|vs code|spotify|discord|explorer|file explorer|files|settings|task manager|terminal|powershell|paint|cmd|control panel|snipping tool|camera)", low):
            return await self.open_app(m.group(1))
        if m := re.fullmatch(r"close\s+([a-z0-9 ._-]{2,32})", low):
            return await self.close_app(m.group(1))
        if m := re.fullmatch(r"(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*%?", low):
            return await asyncio.to_thread(self.set_volume, "set", int(m.group(1)))
        if re.fullmatch(r"(?:mute|unmute)(?:\s+(?:volume|audio|sound))?", low):
            return await asyncio.to_thread(self.set_volume, "mute")
        if re.fullmatch(r"(?:volume\s+up|increase\s+volume|turn\s+up\s+(?:the\s+)?volume)", low):
            return await asyncio.to_thread(self.set_volume, "up", 10)
        if re.fullmatch(r"(?:volume\s+down|decrease\s+volume|turn\s+down\s+(?:the\s+)?volume)", low):
            return await asyncio.to_thread(self.set_volume, "down", 10)
        if m := re.fullmatch(r"(?:set\s+)?brightness\s+(?:to\s+)?(\d{1,3})\s*%?", low):
            return await asyncio.to_thread(self.set_brightness, int(m.group(1)))
        if re.fullmatch(r"(?:play|pause|resume|play\s+pause)(?:\s+music|\s+media)?", low):
            return await asyncio.to_thread(self.media_control, "play_pause")
        if re.fullmatch(r"(?:next|skip)(?:\s+track|\s+song)?", low):
            return await asyncio.to_thread(self.media_control, "next")
        if re.fullmatch(r"(?:previous|prev)(?:\s+track|\s+song)?", low):
            return await asyncio.to_thread(self.media_control, "previous")
        if re.search(r"\b(battery|cpu|ram|memory|gpu|storage|disk|network)\b", low) and re.search(r"\b(status|check|usage|level|info|show|how much|what is)\b", low):
            for key in ("battery", "cpu", "ram", "memory", "gpu", "storage", "disk", "network"):
                if key in low:
                    metric = "storage" if key == "disk" else key
                    return await asyncio.to_thread(self.get_status, metric)
        if re.search(r"\b(fan\s+speed|fans?|keyboard\s+(?:light|rgb|backlight))\b", low):
            kind = "fan_speed_control" if "fan" in low else "keyboard_rgb_control"
            return await self.execute_tool(kind, {})
        if m := re.fullmatch(r"find\s+files?\s+(?:named\s+)?(.+)", low):
            return await asyncio.to_thread(self.search_files, m.group(1).strip())
        return None
