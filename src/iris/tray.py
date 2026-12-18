"""Native Windows system tray icon, global hotkeys, and startup registry helper.

Uses `pywin32` (already pinned) with zero extra dependencies.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Callable

APP_RUN_NAME = "IRIS"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_windows_startup_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_RUN_NAME)
            return bool(val)
    except OSError:
        return False


def set_windows_startup_enabled(enabled: bool, command: str) -> dict:
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows startup is only available on Windows."}
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_RUN_NAME, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, APP_RUN_NAME)
                except FileNotFoundError:
                    pass
        return {"ok": True, "enabled": enabled}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


class WindowsTrayHost:
    """Lightweight native Win32 tray icon + global hotkeys on a dedicated thread."""

    def __init__(
        self,
        *,
        icon_path: Path,
        on_show: Callable[[], None],
        on_toggle_mute: Callable[[], None],
        on_toggle_wake: Callable[[], None],
        on_push_to_talk: Callable[[], None],
        on_emergency_stop: Callable[[], None],
        on_exit: Callable[[], None],
    ):
        self.icon_path = Path(icon_path)
        self.on_show = on_show
        self.on_toggle_mute = on_toggle_mute
        self.on_toggle_wake = on_toggle_wake
        self.on_push_to_talk = on_push_to_talk
        self.on_emergency_stop = on_emergency_stop
        self.on_exit = on_exit
        self._thread: threading.Thread | None = None
        self._hwnd = None
        self._running = False

    def start(self) -> bool:
        if sys.platform != "win32" or self._running:
            return False
        self._running = True
        self._thread = threading.Thread(target=self._run, name="iris-win-tray", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        if sys.platform != "win32" or not self._hwnd:
            return
        try:
            import win32con
            import win32gui

            win32gui.PostMessage(self._hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass

    def _run(self) -> None:
        try:
            import win32api
            import win32con
            import win32gui
        except ImportError:
            self._running = False
            return

        TRAY_MSG = win32con.WM_USER + 20
        CMD_SHOW = 1001
        CMD_MUTE = 1002
        CMD_WAKE = 1003
        CMD_PTT = 1004
        CMD_STOP = 1005
        CMD_EXIT = 1006

        HK_TOGGLE = 201
        HK_PTT = 202
        HK_STOP = 203

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == TRAY_MSG:
                if lparam == win32con.WM_LBUTTONDBLCLK or lparam == win32con.WM_LBUTTONUP:
                    self.on_show()
                elif lparam == win32con.WM_RBUTTONUP:
                    menu = win32gui.CreatePopupMenu()
                    win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_SHOW, "Open IRIS")
                    win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
                    win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_PTT, "Voice Listen  (Alt+Shift+I)")
                    win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_MUTE, "Toggle Microphone Mute")
                    win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_WAKE, "Toggle Wake Word ('Hey IRIS')")
                    win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
                    win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_STOP, "Emergency Stop  (Ctrl+Shift+Alt+S)")
                    win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_EXIT, "Exit IRIS")
                    pos = win32gui.GetCursorPos()
                    win32gui.SetForegroundWindow(hwnd)
                    win32gui.TrackPopupMenu(menu, win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN, pos[0], pos[1], 0, hwnd, None)
                    win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
                return 0
            if msg == win32con.WM_COMMAND:
                cid = win32gui.LOWORD(wparam)
                if cid == CMD_SHOW:
                    self.on_show()
                elif cid == CMD_MUTE:
                    self.on_toggle_mute()
                elif cid == CMD_WAKE:
                    self.on_toggle_wake()
                elif cid == CMD_PTT:
                    self.on_push_to_talk()
                elif cid == CMD_STOP:
                    self.on_emergency_stop()
                elif cid == CMD_EXIT:
                    self.on_exit()
                return 0
            if msg == win32con.WM_HOTKEY:
                if wparam == HK_TOGGLE:
                    self.on_show()
                elif wparam == HK_PTT:
                    self.on_push_to_talk()
                elif wparam == HK_STOP:
                    self.on_emergency_stop()
                return 0
            if msg == win32con.WM_DESTROY:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (hwnd, 0))
                except Exception:
                    pass
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "IRIS_TrayHostWindow"
        wc.lpfnWndProc = wndproc
        try:
            class_atom = win32gui.RegisterClass(wc)
        except Exception:
            class_atom = wc.lpszClassName

        hwnd = win32gui.CreateWindow(
            class_atom,
            "IRIS Tray Host",
            0,
            0, 0, 0, 0,
            0, 0,
            wc.hInstance,
            None,
        )
        self._hwnd = hwnd

        hicon = None
        if self.icon_path.exists():
            try:
                hicon = win32gui.LoadImage(
                    0,
                    str(self.icon_path),
                    win32con.IMAGE_ICON,
                    0, 0,
                    win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
                )
            except Exception:
                hicon = None
        if hicon is None:
            hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)

        nid = (
            hwnd,
            0,
            win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
            TRAY_MSG,
            hicon,
            "IRIS — Intelligent Responsive Interactive System",
        )
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
        except Exception:
            pass

        # Register global hotkeys (ignore failures if already taken by another app)
        try:
            import ctypes

            user32 = ctypes.windll.user32
            MOD_ALT, MOD_CTRL, MOD_SHIFT = 0x0001, 0x0002, 0x0004
            user32.RegisterHotKey(hwnd, HK_TOGGLE, MOD_ALT, ord("I"))
            user32.RegisterHotKey(hwnd, HK_PTT, MOD_ALT | MOD_SHIFT, ord("I"))
            user32.RegisterHotKey(hwnd, HK_STOP, MOD_CTRL | MOD_SHIFT | MOD_ALT, ord("S"))
        except Exception:
            pass

        try:
            win32gui.PumpMessages()
        finally:
            try:
                import ctypes

                for hkid in (HK_TOGGLE, HK_PTT, HK_STOP):
                    ctypes.windll.user32.UnregisterHotKey(hwnd, hkid)
            except Exception:
                pass
            self._running = False
            self._hwnd = None
