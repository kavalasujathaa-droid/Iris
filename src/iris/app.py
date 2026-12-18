"""IRIS native Windows desktop window host (pywebview WebView2 + Win32 tray)."""

from __future__ import annotations

import asyncio
import ctypes
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from . import __app_name__, __full_name__
from .server import ASSETS_DIR, IrisRuntime, create_app
from .tray import WindowsTrayHost


def _acquire_single_instance_mutex(name: str = "Local\\IRIS_DesktopAssistant_SingleInstance"):
    if sys.platform != "win32":
        return True, None
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    ERROR_ALREADY_EXISTS = 183
    if ctypes.GetLastError() == ERROR_ALREADY_EXISTS:
        return False, handle
    return True, handle


def _pick_free_port(preferred: int = 8787) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 30)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_server(port: int, timeout_s: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def launch_desktop_app(*, port: int | None = None, headless: bool = False) -> int:
    """Start the IRIS backend server, native system tray, and WebView2 desktop window."""
    if not headless:
        ok, _mutex = _acquire_single_instance_mutex()
        if not ok:
            if sys.platform == "win32":
                ctypes.windll.user32.MessageBoxW(
                    0,
                    "IRIS is already running. Check your system tray (bottom-right corner).",
                    "IRIS",
                    0x40,
                )
            else:
                print("IRIS is already running.")
            return 0

    chosen_port = port or _pick_free_port(8787)
    exe_cmd = f'"{sys.executable}" -m iris'
    runtime = IrisRuntime(startup_command=exe_cmd)
    asgi_app = create_app(runtime)

    if headless:
        print(f"{__app_name__} ({__full_name__}) server running at http://127.0.0.1:{chosen_port}/")
        uvicorn.run(asgi_app, host="127.0.0.1", port=chosen_port, log_level="warning", log_config=None)
        return 0

    config = uvicorn.Config(asgi_app, host="127.0.0.1", port=chosen_port, log_level="error", log_config=None)
    server = uvicorn.Server(config)
    server_loop_holder: dict[str, asyncio.AbstractEventLoop] = {}

    def _run_server():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        server_loop_holder["loop"] = loop
        loop.run_until_complete(server.serve())

    srv_thread = threading.Thread(target=_run_server, name="iris-backend-server", daemon=True)
    srv_thread.start()
    if not _wait_for_server(chosen_port):
        print("Failed to start IRIS backend server.", file=sys.stderr)
        return 1

    url = f"http://127.0.0.1:{chosen_port}/"
    window_ref: list = []
    quitting = {"flag": False}

    def _dispatch_coro(coro):
        loop = server_loop_holder.get("loop")
        if loop and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(coro, loop)

    def _show_window():
        if window_ref:
            try:
                window_ref[0].show()
                window_ref[0].restore()
            except Exception:
                pass

    def _toggle_mute():
        new_muted = not runtime.settings.data.mic_muted
        runtime.settings.update({"mic_muted": new_muted})
        if new_muted:
            runtime.voice.stop_mic_monitor()
            runtime.permissions.mic_active = False
        elif runtime.settings.data.wake_word_enabled:
            st = runtime.voice.set_wake_word_enabled(True)
            runtime.permissions.mic_active = bool(st["mic_running"])
        _dispatch_coro(runtime.broadcast({"type": "settings_updated", "settings": runtime.settings.data.to_dict()}))
        _dispatch_coro(runtime.broadcast({"type": "voice_status", **runtime.voice.get_status()}))

    def _toggle_wake():
        new_wake = not runtime.settings.data.wake_word_enabled
        runtime.settings.update({"wake_word_enabled": new_wake})
        runtime.permissions.set("background_wake_word", new_wake)
        st = runtime.voice.set_wake_word_enabled(new_wake and not runtime.settings.data.mic_muted)
        runtime.permissions.mic_active = bool(st["mic_running"])
        _dispatch_coro(runtime.broadcast({"type": "settings_updated", "settings": runtime.settings.data.to_dict()}))
        _dispatch_coro(runtime.broadcast({"type": "voice_status", **st}))

    def _ptt_listen():
        _show_window()
        runtime.voice.start_command_listen(timeout_s=12.0)
        _dispatch_coro(runtime.broadcast({"type": "voice_status", **runtime.voice.get_status()}))

    def _emergency_stop():
        _dispatch_coro(runtime.emergency_stop())

    def _exit_app():
        quitting["flag"] = True
        if window_ref:
            try:
                window_ref[0].destroy()
            except Exception:
                pass

    tray = WindowsTrayHost(
        icon_path=ASSETS_DIR / "iris.ico",
        on_show=_show_window,
        on_toggle_mute=_toggle_mute,
        on_toggle_wake=_toggle_wake,
        on_push_to_talk=_ptt_listen,
        on_emergency_stop=_emergency_stop,
        on_exit=_exit_app,
    )
    tray.start()

    try:
        import webview

        win = webview.create_window(
            title=f"{__app_name__} — {__full_name__}",
            url=url,
            width=1280,
            height=800,
            min_size=(960, 640),
            background_color="#03060E",
            text_select=True,
            hidden=runtime.settings.data.start_minimized,
        )
        window_ref.append(win)

        def on_closing():
            if not quitting["flag"] and runtime.settings.data.minimize_to_tray:
                win.hide()
                return False
            return True

        win.events.closing += on_closing
        webview.start(gui="edgechromium" if sys.platform == "win32" else None, debug=False)
    except Exception:
        # Clean fallback if WebView2 host is unavailable: open browser app window
        import webbrowser

        webbrowser.open(url)
        try:
            while srv_thread.is_alive() and not quitting["flag"]:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        tray.stop()
        server.should_exit = True
        srv_thread.join(timeout=3.0)
    return 0
