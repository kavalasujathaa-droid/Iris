"""IRIS local loopback Starlette HTTP + WebSocket server.

Serves the premium IRIS desktop UI and exposes authenticated, redacted REST +
WebSocket APIs for Gemini AI, voice, Windows automation, plugins, privacy,
diagnostics, reminders, notes, and notifications.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import json
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Callable

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import (
    __app_name__,
    __full_name__,
    __github_user__,
    __maintainer__,
    __repo_url__,
    __startup_greeting__,
    __upstream_url__,
    __version__,
)
from .automation import AutomationEngine, list_installed_apps, send_windows_toast
from .config import (
    DEFAULT_TTS_VOICES,
    GEMINI_MODELS,
    PERSONALITIES,
    SettingsStore,
    build_system_prompt,
    default_data_dir,
)
from .db import IrisDatabase
from .gemini import GeminiClient, GeminiError
from .permissions import PermissionManager
from .plugins import PluginManager
from .system_info import get_system_snapshot, probe_capabilities
from .tray import get_windows_startup_enabled, set_windows_startup_enabled
from .vault import CredentialVault
from .voice import VoiceEngine, list_audio_devices, match_wake_word

def _resource_root() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS)
        return base / "iris" / "ui", base / "assets" / "iris"
    return Path(__file__).resolve().parent / "ui", Path(__file__).resolve().parents[2] / "assets" / "iris"


UI_DIR, ASSETS_DIR = _resource_root()

VALID_STATES = ("idle", "listening", "processing", "speaking", "executing", "success", "error")


class IrisRuntime:
    """Orchestrates all IRIS subsystems inside one lightweight process."""

    def __init__(
        self,
        data_dir: Path | None = None,
        *,
        session_token: str | None = None,
        on_window_show: Callable[[], None] | None = None,
        on_app_exit: Callable[[], None] | None = None,
        startup_command: str = "",
    ):
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.session_token = session_token or secrets.token_urlsafe(32)
        self.on_window_show = on_window_show
        self.on_app_exit = on_app_exit
        self.startup_command = startup_command

        self.settings = SettingsStore(self.data_dir / "settings.json")
        self.vault = CredentialVault(self.data_dir / "vault.dat")
        self.db = IrisDatabase(self.data_dir / "iris.sqlite")
        self.plugins = PluginManager(self.data_dir / "plugins", self.db)
        self.permissions = PermissionManager(self.db, broadcast=self.broadcast)
        self.automation = AutomationEngine(self.db, self.permissions)
        self.gemini = GeminiClient(self.vault)
        self.voice = VoiceEngine(
            self.settings,
            on_event=self.broadcast,
            data_dir=self.data_dir,
            gemini_client=self.gemini,
            on_command=self._handle_voice_command,
        )
        self.active_conv_id: str | None = None
        self._speaking_timer: asyncio.Task | None = None

        self.clients: set[WebSocket] = set()
        self.state: str = "idle"
        self.status_text: str = "Ready"
        self.active_cancel: asyncio.Event | None = None
        self.active_task: asyncio.Task | None = None
        self.started_at: float = time.time()
        self._bg_tasks: list[asyncio.Task] = []

        # Sync startup registry state cleanly
        if sys.platform == "win32":
            self.settings.data.start_with_windows = get_windows_startup_enabled()

        self.db.log_audit("system", "startup", "ok", f"IRIS v{__version__} initialized")

    async def start_background_tasks(self) -> None:
        loop = asyncio.get_running_loop()
        self.voice.attach_loop(loop)
        self._bg_tasks.append(asyncio.create_task(self._reminder_loop()))
        self._bg_tasks.append(asyncio.create_task(self._telemetry_loop()))
        if self.settings.data.wake_word_enabled and self.permissions.is_granted("microphone") and not self.settings.data.mic_muted:
            self.voice.set_wake_word_enabled(True)
            self.permissions.mic_active = True
        await self.broadcast({"type": "voice_status", **self.voice.get_status()})

    async def _handle_voice_command(self, text: str, source: str = "voice") -> None:
        if not self.active_conv_id:
            conv = self.db.create_conversation(text[:48] or "Voice Conversation")
            self.active_conv_id = conv["id"]
        await self.handle_user_message(self.active_conv_id, text, speak_reply=bool(self.settings.data.tts_enabled), source=source)

    async def shutdown(self) -> None:
        self.emergency_stop_sync()
        self.voice.stop_mic_monitor()
        for t in self._bg_tasks:
            t.cancel()
        self._bg_tasks.clear()
        self.db.log_audit("system", "shutdown", "ok", "Graceful shutdown completed")
        self.db.close()

    async def broadcast(self, event: dict[str, Any]) -> None:
        if not self.clients:
            return
        data = json.dumps(event)
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def set_state(self, new_state: str, text: str = "") -> None:
        if new_state not in VALID_STATES:
            new_state = "idle"
        self.state = new_state
        self.status_text = text or new_state.capitalize()
        await self.broadcast({
            "type": "state",
            "state": self.state,
            "status_text": self.status_text,
            "timestamp": time.time(),
        })

    def emergency_stop_sync(self) -> None:
        if self.active_cancel:
            self.active_cancel.set()
        if self.active_task and not self.active_task.done():
            self.active_task.cancel()
        self.voice.stop_speaking()
        self.permissions.cancel_all_confirmations()
        self.permissions.screen_capture_active = False

    async def emergency_stop(self) -> dict[str, Any]:
        self.emergency_stop_sync()
        self.db.log_audit("security", "emergency_stop", "ok", "User triggered emergency stop")
        await self.broadcast({"type": "tts_stop"})
        await self.set_state("idle", "Stopped")
        return {"ok": True, "state": "idle"}

    async def notify(self, title: str, body: str, level: str = "info", toast: bool = True) -> dict[str, Any]:
        entry = self.db.add_notification(title, body, level)
        await self.broadcast({"type": "notification", "notification": entry})
        if toast and self.permissions.is_granted("notifications"):
            asyncio.create_task(asyncio.to_thread(send_windows_toast, title, body))
        return entry

    async def _reminder_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(5.0)
                due = self.db.due_reminders()
                for rem in due:
                    self.db.update_reminder(rem["id"], triggered=True)
                    await self.notify(
                        f"IRIS {rem['kind'].capitalize()}",
                        rem["title"],
                        level="warning",
                        toast=True,
                    )
                    if self.settings.data.tts_enabled:
                        audio = await self.voice.synthesize_to_base64(f"Reminder: {rem['title']}")
                        if audio.get("ok"):
                            await self.broadcast({"type": "tts_audio", "text": rem["title"], **audio})
            except asyncio.CancelledError:
                return
            except Exception:
                await asyncio.sleep(10.0)

    async def _telemetry_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(4.0)
                if not self.clients:
                    continue
                snap = await asyncio.to_thread(get_system_snapshot)
                await self.broadcast({"type": "telemetry", "snapshot": snap})
            except asyncio.CancelledError:
                return
            except Exception:
                await asyncio.sleep(8.0)

    async def handle_user_message(self, conv_id: str, text: str, *, speak_reply: bool = True, source: str = "text") -> dict[str, Any]:
        """Main pipeline: wake word -> local verified intent -> Gemini streaming -> TTS."""
        raw = text.strip()
        if not raw:
            return {"ok": False, "error": "Empty message"}

        # Cancel any prior in-flight reply (supports voice interruption!)
        if self.active_cancel:
            self.active_cancel.set()
        self.voice.stop_speaking()
        self.voice.reset_tts_cancel()
        await self.broadcast({"type": "tts_stop"})

        # Check wake word prefix if came from voice
        if source == "voice":
            matched, trailing = match_wake_word(raw)
            if matched and not trailing:
                reply = f"Yes {self.settings.data.user_display_name}, I'm listening."
                await self.set_state("listening", "Listening for command...")
                if speak_reply and self.settings.data.tts_enabled:
                    audio = await self.voice.synthesize_to_base64(reply)
                    if audio.get("ok"):
                        self.voice.is_speaking = True
                        await self.broadcast({"type": "tts_audio", "text": reply, **audio})
                        self._schedule_speaking_watchdog(reply)
                return {"ok": True, "reply": reply, "wake_only": True}
            if matched and trailing:
                raw = trailing

        self.active_conv_id = conv_id

        user_msg = self.db.add_message(conv_id, "user", raw, {"source": source})
        await self.broadcast({"type": "message", "conversation_id": conv_id, "message": user_msg})
        await self.set_state("processing", "Understanding request...")

        cancel_event = asyncio.Event()
        self.active_cancel = cancel_event

        # 1) Try fast verified local Windows intent first (works even offline/no key)
        local_result = await self.automation.quick_intent_match(raw)
        if local_result is not None:
            await self.set_state("executing", f"Executed {local_result['action']}")
            reply_text = local_result["message"]
            ok = bool(local_result.get("ok"))
            assistant_msg = self.db.add_message(
                conv_id,
                "assistant",
                reply_text,
                {"provider": "local-verified", "action": local_result},
            )
            await self.broadcast({"type": "action_result", "conversation_id": conv_id, "result": local_result})
            await self.broadcast({"type": "message", "conversation_id": conv_id, "message": assistant_msg})
            await self.set_state("success" if ok else "error", "Verified" if ok else "Action failed")
            if speak_reply and self.settings.data.tts_enabled:
                await self._speak_and_broadcast(reply_text)
            else:
                await asyncio.sleep(0.9)
                await self.set_state("idle", "Ready")
            return {"ok": ok, "reply": reply_text, "message": assistant_msg, "action": local_result}

        # 2) Route to Google Gemini AI (preferred provider)
        if not self.vault.get("gemini"):
            msg = (
                "No Google Gemini API key is configured yet. Open **AI Provider** settings to add your "
                "Google AI Studio API key, or ask me local Windows commands like \"open notepad\", "
                "\"open YouTube\", \"check battery\", or \"set volume to 50%\"."
            )
            assistant_msg = self.db.add_message(conv_id, "assistant", msg, {"provider": "system", "needs_key": True})
            await self.broadcast({"type": "message", "conversation_id": conv_id, "message": assistant_msg})
            await self.set_state("error", "Gemini key required")
            return {"ok": False, "error": "missing_api_key", "reply": msg, "message": assistant_msg}

        history = self.db.recent_messages(conv_id, limit=self.settings.data.max_context_messages)
        # Exclude the user message we just saved because stream_chat appends user_text
        if history and history[-1].get("role") == "user":
            history = history[:-1]

        sys_prompt = build_system_prompt(self.settings.data)
        stream_id = secrets.token_hex(6)
        await self.broadcast({"type": "stream_start", "conversation_id": conv_id, "stream_id": stream_id, "model": self.settings.data.gemini_model})

        final_text = ""
        actions_run: list[dict[str, Any]] = []
        latency_ms = 0.0

        try:
            async def _tool_handler(name: str, args: dict[str, Any]) -> dict[str, Any]:
                await self.set_state("executing", f"Running {name.replace('_', ' ')}...")
                res = await self.automation.execute_tool(name, args)
                actions_run.append(res)
                await self.broadcast({"type": "action_result", "conversation_id": conv_id, "result": res})
                await self.set_state("processing", "Summarizing verified result...")
                return res

            async for ev in self.gemini.stream_chat(
                model=self.settings.data.gemini_model,
                system_prompt=sys_prompt,
                history=history,
                user_text=raw,
                temperature=self.settings.data.gemini_temperature,
                max_tokens=self.settings.data.gemini_max_tokens,
                enable_tools=self.settings.data.gemini_enable_tools,
                tool_handler=_tool_handler,
                cancel_event=cancel_event,
            ):
                etype = ev.get("type")
                if etype == "delta":
                    final_text += ev["text"]
                    await self.broadcast({
                        "type": "stream_delta",
                        "conversation_id": conv_id,
                        "stream_id": stream_id,
                        "delta": ev["text"],
                    })
                elif etype == "cancelled":
                    await self.broadcast({"type": "stream_end", "conversation_id": conv_id, "stream_id": stream_id, "cancelled": True})
                    await self.set_state("idle", "Interrupted")
                    return {"ok": False, "cancelled": True}
                elif etype == "done":
                    latency_ms = ev.get("latency_ms", 0.0)
                    if ev.get("text"):
                        final_text = ev["text"]

            if not final_text:
                final_text = "Done." if actions_run else "I didn't receive a text reply from Gemini."

            assistant_msg = self.db.add_message(
                conv_id,
                "assistant",
                final_text,
                {
                    "provider": "gemini",
                    "model": self.settings.data.gemini_model,
                    "latency_ms": latency_ms,
                    "actions": actions_run,
                },
            )
            await self.broadcast({
                "type": "stream_end",
                "conversation_id": conv_id,
                "stream_id": stream_id,
                "message": assistant_msg,
                "latency_ms": latency_ms,
            })
            await self.set_state("success", f"Replied ({latency_ms:.0f} ms)")

            if speak_reply and self.settings.data.tts_enabled and not cancel_event.is_set():
                await self._speak_and_broadcast(final_text)
            else:
                await asyncio.sleep(0.5)
                if not cancel_event.is_set():
                    await self.set_state("idle", "Ready")
            return {"ok": True, "reply": final_text, "message": assistant_msg, "latency_ms": latency_ms}

        except GeminiError as exc:
            err_msg = self.vault.redact_text(str(exc))
            self.db.log_audit("gemini", "stream_chat", "error", err_msg)
            assistant_msg = self.db.add_message(conv_id, "assistant", f"Error: {err_msg}", {"error": True})
            await self.broadcast({
                "type": "stream_end",
                "conversation_id": conv_id,
                "stream_id": stream_id,
                "error": err_msg,
                "message": assistant_msg,
            })
            await self.set_state("error", "AI request failed")
            return {"ok": False, "error": err_msg, "message": assistant_msg}
        except asyncio.CancelledError:
            await self.broadcast({"type": "stream_end", "conversation_id": conv_id, "stream_id": stream_id, "cancelled": True})
            await self.set_state("idle", "Stopped")
            return {"ok": False, "cancelled": True}

    def _schedule_speaking_watchdog(self, text: str) -> None:
        if self._speaking_timer and not self._speaking_timer.done():
            self._speaking_timer.cancel()
        est_s = max(4.0, min(45.0, len(text) / 10.0 + 3.0))

        async def _watchdog() -> None:
            try:
                await asyncio.sleep(est_s)
                if self.voice.is_speaking:
                    self.voice.mark_speaking_end()
                if self.state == "speaking":
                    await self.set_state("idle", "Ready")
            except asyncio.CancelledError:
                pass

        self._speaking_timer = asyncio.create_task(_watchdog())

    async def _speak_and_broadcast(self, text: str) -> None:
        await self.set_state("speaking", "Speaking...")
        self.voice.is_speaking = True
        audio = await self.voice.synthesize_to_base64(text)
        if audio.get("ok"):
            await self.broadcast({"type": "tts_audio", "text": text, **audio})
            self._schedule_speaking_watchdog(text)
        else:
            self.voice.mark_speaking_end()
            await self.set_state("idle", "Ready")

    def diagnostics_snapshot(self) -> dict[str, Any]:
        sys_snap = get_system_snapshot()
        caps = probe_capabilities()
        return {
            "app": {
                "name": __app_name__,
                "full_name": __full_name__,
                "version": __version__,
                "maintainer": __maintainer__,
                "github": __github_user__,
                "repo_url": __repo_url__,
                "upstream_url": __upstream_url__,
                "uptime_s": round(time.time() - self.started_at, 1),
                "data_dir": str(self.data_dir),
                "state": self.state,
                "vault_backend": self.vault.backend_name,
                "connected_clients": len(self.clients),
            },
            "system": sys_snap,
            "capabilities": caps,
            "vault": self.vault.status(),
            "permissions": self.permissions.list_all(),
            "plugins_active": sum(1 for p in self.plugins.list_plugins() if p["status"] == "active"),
            "audit_recent": self.db.list_audit(20),
        }


def _check_auth(request: Request, token: str) -> bool:
    hdr = request.headers.get("x-iris-token", "")
    if hdr and hmac.compare_digest(hdr, token):
        return True
    cookie = request.cookies.get("iris_session", "")
    if cookie and hmac.compare_digest(cookie, token):
        return True
    return False


def _is_local_host(host_header: str) -> bool:
    host = host_header.split(":", 1)[0].strip().lower()
    return host in ("127.0.0.1", "localhost", "[::1]", "")


def create_app(runtime: IrisRuntime) -> Starlette:
    """Create the Starlette ASGI app wired to `runtime`."""

    async def index(request: Request) -> Response:
        if not _is_local_host(request.headers.get("host", "")):
            return Response("Forbidden host", status_code=403)
        html_path = UI_DIR / "index.html"
        html = html_path.read_text(encoding="utf-8")
        # Inject runtime token strictly for same-origin loopback session bootstrap
        resp = HTMLResponse(html)
        resp.set_cookie(
            "iris_session",
            runtime.session_token,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return resp

    def unauthorized() -> JSONResponse:
        return JSONResponse({"ok": False, "error": "Unauthorized session"}, status_code=401)

    async def api_bootstrap(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({
            "app": {
                "name": __app_name__,
                "full_name": __full_name__,
                "version": __version__,
                "maintainer": __maintainer__,
                "github": __github_user__,
                "repo_url": __repo_url__,
                "upstream_url": __upstream_url__,
                "startup_greeting": __startup_greeting__,
                "data_dir": str(runtime.data_dir),
                "vault_backend": runtime.vault.backend_name,
            },
            "state": runtime.state,
            "status_text": runtime.status_text,
            "voice_status": runtime.voice.get_status(),
            "settings": runtime.settings.data.to_dict(),
            "models": GEMINI_MODELS,
            "personalities": {k: {"name": v["name"]} for k, v in PERSONALITIES.items()},
            "voices": DEFAULT_TTS_VOICES,
            "vault": runtime.vault.status(),
            "conversations": runtime.db.list_conversations(),
            "reminders": runtime.db.list_reminders(),
            "notes": runtime.db.list_notes(),
            "notifications": runtime.db.list_notifications(),
            "permissions": runtime.permissions.list_all(),
            "plugins": runtime.plugins.list_plugins(),
            "startup_enabled": get_windows_startup_enabled(),
        })

    async def api_settings_update(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Invalid JSON object"}, status_code=400)
        old_wake = runtime.settings.data.wake_word_enabled
        updated = runtime.settings.update(body)
        if "start_with_windows" in body and runtime.startup_command:
            set_windows_startup_enabled(updated.start_with_windows, runtime.startup_command)
        if updated.wake_word_enabled != old_wake:
            runtime.permissions.set("background_wake_word", updated.wake_word_enabled)
            st = runtime.voice.set_wake_word_enabled(updated.wake_word_enabled and not updated.mic_muted)
            runtime.permissions.mic_active = bool(st["mic_running"])
        if updated.mic_muted:
            runtime.voice.stop_mic_monitor()
            runtime.permissions.mic_active = False
        elif not updated.mic_muted and updated.wake_word_enabled and not runtime.voice.mic_running:
            st = runtime.voice.set_wake_word_enabled(True)
            runtime.permissions.mic_active = bool(st["mic_running"])
        runtime.db.log_audit("settings", "update", "ok", ", ".join(sorted(body.keys())[:10]))
        await runtime.broadcast({"type": "settings_updated", "settings": updated.to_dict()})
        await runtime.broadcast({"type": "voice_status", **runtime.voice.get_status()})
        return JSONResponse({"ok": True, "settings": updated.to_dict(), "voice_status": runtime.voice.get_status()})

    # ------------------------------------------------------------ vault & AI
    async def api_vault_set(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        provider = str(body.get("provider", "gemini")).strip().lower()
        api_key = str(body.get("api_key", "")).strip()
        try:
            runtime.vault.set(provider, api_key)
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        runtime.db.log_audit("vault", f"key_saved.{provider}", "ok", "Stored encrypted via " + runtime.vault.backend_name)
        return JSONResponse({"ok": True, "vault": runtime.vault.status()})

    async def api_vault_delete(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        provider = request.path_params["provider"]
        runtime.vault.delete(provider)
        runtime.db.log_audit("vault", f"key_deleted.{provider}", "ok", "")
        return JSONResponse({"ok": True, "vault": runtime.vault.status()})

    async def api_gemini_validate(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = {}
        try:
            body = await request.json()
        except Exception:
            pass
        candidate_key = str(body.get("api_key", "")).strip() or None
        result = await runtime.gemini.validate_key(candidate_key)
        runtime.db.log_audit("gemini", "validate_key", "ok" if result.get("ok") else "error", result.get("message") or result.get("error", ""))
        return JSONResponse(result)

    # --------------------------------------------------------- conversations
    async def api_conversations_list(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        q = request.query_params.get("q", "")
        return JSONResponse({"ok": True, "conversations": runtime.db.list_conversations(q)})

    async def api_conversations_create(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = {}
        try:
            body = await request.json()
        except Exception:
            pass
        conv = runtime.db.create_conversation(str(body.get("title", "New Conversation")))
        return JSONResponse({"ok": True, "conversation": conv})

    async def api_conversation_get(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        conv = runtime.db.get_conversation(request.path_params["conv_id"])
        if not conv:
            return JSONResponse({"ok": False, "error": "Conversation not found"}, status_code=404)
        return JSONResponse({"ok": True, "conversation": conv})

    async def api_conversation_patch(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        ok = runtime.db.rename_conversation(request.path_params["conv_id"], str(body.get("title", "")))
        return JSONResponse({"ok": ok})

    async def api_conversation_delete(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        ok = runtime.db.delete_conversation(request.path_params["conv_id"])
        return JSONResponse({"ok": ok})

    async def api_chat_send(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        conv_id = str(body.get("conversation_id", "")).strip()
        text = str(body.get("text", "")).strip()
        speak = bool(body.get("speak", True))
        source = str(body.get("source", "text"))
        if not text:
            return JSONResponse({"ok": False, "error": "Message text is required"}, status_code=400)
        if not conv_id:
            conv_id = runtime.db.create_conversation(text[:48])["id"]
        result = await runtime.handle_user_message(conv_id, text, speak_reply=speak, source=source)
        return JSONResponse({**result, "conversation_id": conv_id})

    # ----------------------------------------------------------------- voice
    async def api_audio_devices(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse(await asyncio.to_thread(list_audio_devices))

    async def api_tts_speak(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        text = str(body.get("text", "")).strip()
        voice = str(body.get("voice", "")).strip() or None
        runtime.voice.reset_tts_cancel()
        audio = await runtime.voice.synthesize_to_base64(text, voice)
        return JSONResponse(audio)

    async def api_tts_stop(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        runtime.voice.stop_speaking()
        await runtime.broadcast({"type": "tts_stop"})
        await runtime.set_state("idle", "Ready")
        return JSONResponse({"ok": True})

    async def api_mic_toggle(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        active = bool(body.get("active", False))
        if active and runtime.permissions.is_granted("microphone") and not runtime.settings.data.mic_muted:
            started = runtime.voice.start_command_listen(timeout_s=12.0)
            runtime.permissions.mic_active = started
            return JSONResponse({"ok": started, "mic_active": started, "voice_status": runtime.voice.get_status()})
        runtime.voice.stop_command_listen()
        runtime.permissions.mic_active = runtime.voice.mic_running
        await runtime.set_state("idle", "Ready")
        return JSONResponse({"ok": True, "mic_active": runtime.voice.mic_running, "voice_status": runtime.voice.get_status()})

    async def api_voice_status(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, **runtime.voice.get_status()})

    async def api_voice_listen(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        action = str(body.get("action", "start")).strip().lower()
        if action == "start":
            if not runtime.permissions.is_granted("microphone"):
                return JSONResponse({"ok": False, "error": "Microphone permission is disabled in Privacy settings."}, status_code=403)
            if runtime.settings.data.mic_muted:
                return JSONResponse({"ok": False, "error": "Microphone is muted."}, status_code=400)
            # Interrupt speaking immediately if user starts listening
            runtime.voice.stop_speaking()
            await runtime.broadcast({"type": "tts_stop"})
            ok = runtime.voice.start_command_listen(timeout_s=12.0)
            runtime.permissions.mic_active = ok
            return JSONResponse({"ok": ok, "voice_status": runtime.voice.get_status()})
        if action == "stop":
            runtime.voice.stop_command_listen()
            runtime.permissions.mic_active = runtime.voice.mic_running
            return JSONResponse({"ok": True, "voice_status": runtime.voice.get_status()})
        if action in ("wake_on", "wake_off"):
            en = action == "wake_on"
            runtime.settings.update({"wake_word_enabled": en})
            runtime.permissions.set("background_wake_word", en)
            st = runtime.voice.set_wake_word_enabled(en and not runtime.settings.data.mic_muted)
            runtime.permissions.mic_active = bool(st["mic_running"])
            await runtime.broadcast({"type": "settings_updated", "settings": runtime.settings.data.to_dict()})
            return JSONResponse({"ok": True, "voice_status": st})
        return JSONResponse({"ok": False, "error": f"Unknown action '{action}'"}, status_code=400)

    async def api_voice_models(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, "models": runtime.voice.stt.model_status()})

    async def api_voice_model_download(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        key = str(body.get("key", "")).strip().lower()
        res = await asyncio.to_thread(runtime.voice.stt.download_model, key)
        await runtime.broadcast({"type": "voice_status", **runtime.voice.get_status()})
        return JSONResponse({**res, "models": runtime.voice.stt.model_status()})

    # ------------------------------------------------------------ automation
    async def api_apps_list(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, "apps": await asyncio.to_thread(list_installed_apps, 100)})

    async def api_automation_run(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        action = str(body.get("action", "")).strip()
        args = dict(body.get("args") or {})
        await runtime.set_state("executing", f"Running {action}...")
        res = await runtime.automation.execute_tool(action, args)
        await runtime.broadcast({"type": "action_result", "result": res})
        await runtime.set_state("success" if res.get("ok") else "error", "Verified" if res.get("ok") else "Failed")
        return JSONResponse(res)

    async def api_automation_log(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, "results": runtime.automation.last_results})

    async def api_capabilities(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        force = request.query_params.get("refresh") == "1"
        return JSONResponse({"ok": True, "capabilities": await asyncio.to_thread(probe_capabilities, force)})

    # --------------------------------------------------------- confirmations
    async def api_confirm_resolve(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        cid = str(body.get("id", ""))
        approved = bool(body.get("approved", False))
        ok = runtime.permissions.resolve_confirmation(cid, approved)
        return JSONResponse({"ok": ok})

    # ------------------------------------------------------------- emergency
    async def api_emergency_stop(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse(await runtime.emergency_stop())

    # --------------------------------------------------------------- plugins
    async def api_plugins_list(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, "plugins": runtime.plugins.list_plugins(), "plugins_dir": str(runtime.plugins.plugins_dir)})

    async def api_plugin_update(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        pid = request.path_params["plugin_id"]
        body = await request.json()
        try:
            if "approved" in body:
                p = runtime.plugins.set_approval(pid, bool(body["approved"]))
            if "enabled" in body:
                p = runtime.plugins.set_enabled(pid, bool(body["enabled"]))
            if "config" in body and isinstance(body["config"], dict):
                p = runtime.plugins.update_config(pid, body["config"])
            return JSONResponse({"ok": True, "plugin": p, "plugins": runtime.plugins.list_plugins()})
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    # ----------------------------------------------------------- permissions
    async def api_permissions_get(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, **runtime.permissions.list_all()})

    async def api_permission_set(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        body = await request.json()
        try:
            data = runtime.permissions.set(str(body.get("name", "")), bool(body.get("granted", False)))
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        if body.get("name") == "microphone" and not body.get("granted"):
            runtime.voice.stop_mic_monitor()
            runtime.permissions.mic_active = False
        if body.get("name") == "screen_awareness":
            runtime.settings.update({"screen_awareness_enabled": bool(body.get("granted"))})
        await runtime.broadcast({"type": "permissions_updated", **data})
        return JSONResponse({"ok": True, **data})

    async def api_permissions_revoke_all(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        runtime.voice.stop_mic_monitor()
        runtime.settings.update({"screen_awareness_enabled": False, "wake_word_enabled": False, "allow_input_automation": False})
        data = runtime.permissions.revoke_all()
        await runtime.broadcast({"type": "permissions_updated", **data})
        return JSONResponse({"ok": True, **data})

    # ----------------------------------------------------- reminders & notes
    async def api_reminders(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        if request.method == "GET":
            return JSONResponse({"ok": True, "reminders": runtime.db.list_reminders()})
        body = await request.json()
        title = str(body.get("title", "")).strip()
        if not title:
            return JSONResponse({"ok": False, "error": "Title is required"}, status_code=400)
        due_at = body.get("due_at")
        if due_at is not None:
            due_at = float(due_at)
        elif body.get("minutes_from_now"):
            due_at = time.time() + float(body["minutes_from_now"]) * 60.0
        item = runtime.db.add_reminder(title, due_at=due_at, kind=str(body.get("kind", "reminder")), notes=str(body.get("notes", "")))
        return JSONResponse({"ok": True, "reminder": item})

    async def api_reminder_item(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        rid = request.path_params["rid"]
        if request.method == "DELETE":
            return JSONResponse({"ok": runtime.db.delete_reminder(rid)})
        body = await request.json()
        ok = runtime.db.update_reminder(rid, completed=body.get("completed"))
        return JSONResponse({"ok": ok})

    async def api_notes(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        if request.method == "GET":
            return JSONResponse({"ok": True, "notes": runtime.db.list_notes()})
        body = await request.json()
        title = str(body.get("title", "")).strip()
        if not title:
            return JSONResponse({"ok": False, "error": "Title is required"}, status_code=400)
        item = runtime.db.add_note(title, str(body.get("content", "")), "todo" if body.get("kind") == "todo" else "note")
        return JSONResponse({"ok": True, "note": item})

    async def api_note_item(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        nid = request.path_params["nid"]
        if request.method == "DELETE":
            return JSONResponse({"ok": runtime.db.delete_note(nid)})
        body = await request.json()
        ok = runtime.db.update_note(nid, title=body.get("title"), content=body.get("content"), completed=body.get("completed"))
        return JSONResponse({"ok": ok})

    # --------------------------------------------------------- notifications
    async def api_notifications(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        if request.method == "DELETE":
            runtime.db.clear_notifications()
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": True, "notifications": runtime.db.list_notifications()})

    async def api_notifications_read(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        runtime.db.mark_notifications_read()
        return JSONResponse({"ok": True})

    async def api_notifications_test(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        entry = await runtime.notify("IRIS Notification Test", "Desktop notifications are working properly.", level="success", toast=True)
        return JSONResponse({"ok": True, "notification": entry})

    # ----------------------------------------------------------- diagnostics
    async def api_diagnostics(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, **(await asyncio.to_thread(runtime.diagnostics_snapshot))})

    async def api_audit(request: Request) -> Response:
        if not _check_auth(request, runtime.session_token):
            return unauthorized()
        return JSONResponse({"ok": True, "audit": runtime.db.list_audit(100)})

    # ------------------------------------------------------------- websocket
    async def ws_endpoint(websocket: WebSocket) -> None:
        cookie = websocket.cookies.get("iris_session", "")
        query_tok = websocket.query_params.get("token", "")
        if not (
            (cookie and hmac.compare_digest(cookie, runtime.session_token))
            or (query_tok and hmac.compare_digest(query_tok, runtime.session_token))
        ):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        runtime.clients.add(websocket)
        await websocket.send_text(json.dumps({
            "type": "state",
            "state": runtime.state,
            "status_text": runtime.status_text,
            "timestamp": time.time(),
        }))
        await websocket.send_text(json.dumps({"type": "voice_status", **runtime.voice.get_status()}))
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                mtype = msg.get("type")
                if mtype == "ping":
                    await websocket.send_text(json.dumps({"type": "pong", "ts": time.time()}))
                elif mtype == "tts_finished":
                    runtime.voice.mark_speaking_end()
                    if runtime.state == "speaking":
                        await runtime.set_state("idle", "Ready")
                elif mtype == "client_state":
                    st = str(msg.get("state", "idle"))
                    if st in ("idle", "listening"):
                        await runtime.set_state(st, str(msg.get("status_text", "")))
                elif mtype == "stop":
                    await runtime.emergency_stop()
        except WebSocketDisconnect:
            pass
        finally:
            runtime.clients.discard(websocket)

    async def favicon(_request: Request) -> Response:
        ico = ASSETS_DIR / "iris.ico"
        if ico.exists():
            return FileResponse(ico, media_type="image/x-icon")
        return Response(status_code=204)

    async def logo_svg(_request: Request) -> Response:
        svg = ASSETS_DIR / "iris-logo.svg"
        if svg.exists():
            return FileResponse(svg, media_type="image/svg+xml")
        return Response(status_code=404)

    async def splash_png(_request: Request) -> Response:
        png = ASSETS_DIR / "iris-splash.png"
        if png.exists():
            return FileResponse(png, media_type="image/png")
        return Response(status_code=404)

    @asynccontextmanager
    async def lifespan(_app):
        await runtime.start_background_tasks()
        try:
            yield
        finally:
            await runtime.shutdown()

    routes = [
        Route("/", index),
        Route("/favicon.ico", favicon),
        Route("/assets/iris-logo.svg", logo_svg),
        Route("/assets/iris-splash.png", splash_png),
        Route("/api/bootstrap", api_bootstrap, methods=["GET"]),
        Route("/api/settings", api_settings_update, methods=["PATCH", "POST"]),
        Route("/api/vault", api_vault_set, methods=["POST"]),
        Route("/api/vault/{provider}", api_vault_delete, methods=["DELETE"]),
        Route("/api/gemini/validate", api_gemini_validate, methods=["POST"]),
        Route("/api/conversations", api_conversations_list, methods=["GET"]),
        Route("/api/conversations", api_conversations_create, methods=["POST"]),
        Route("/api/conversations/{conv_id}", api_conversation_get, methods=["GET"]),
        Route("/api/conversations/{conv_id}", api_conversation_patch, methods=["PATCH"]),
        Route("/api/conversations/{conv_id}", api_conversation_delete, methods=["DELETE"]),
        Route("/api/chat", api_chat_send, methods=["POST"]),
        Route("/api/audio/devices", api_audio_devices, methods=["GET"]),
        Route("/api/voice/status", api_voice_status, methods=["GET"]),
        Route("/api/voice/listen", api_voice_listen, methods=["POST"]),
        Route("/api/voice/models", api_voice_models, methods=["GET"]),
        Route("/api/voice/models/download", api_voice_model_download, methods=["POST"]),
        Route("/api/tts/speak", api_tts_speak, methods=["POST"]),
        Route("/api/tts/stop", api_tts_stop, methods=["POST"]),
        Route("/api/mic", api_mic_toggle, methods=["POST"]),
        Route("/api/apps", api_apps_list, methods=["GET"]),
        Route("/api/automation/run", api_automation_run, methods=["POST"]),
        Route("/api/automation/log", api_automation_log, methods=["GET"]),
        Route("/api/capabilities", api_capabilities, methods=["GET"]),
        Route("/api/confirm", api_confirm_resolve, methods=["POST"]),
        Route("/api/stop", api_emergency_stop, methods=["POST"]),
        Route("/api/plugins", api_plugins_list, methods=["GET"]),
        Route("/api/plugins/{plugin_id}", api_plugin_update, methods=["PATCH", "POST"]),
        Route("/api/permissions", api_permissions_get, methods=["GET"]),
        Route("/api/permissions", api_permission_set, methods=["POST", "PATCH"]),
        Route("/api/permissions/revoke-all", api_permissions_revoke_all, methods=["POST"]),
        Route("/api/reminders", api_reminders, methods=["GET", "POST"]),
        Route("/api/reminders/{rid}", api_reminder_item, methods=["PATCH", "DELETE"]),
        Route("/api/notes", api_notes, methods=["GET", "POST"]),
        Route("/api/notes/{nid}", api_note_item, methods=["PATCH", "DELETE"]),
        Route("/api/notifications", api_notifications, methods=["GET", "DELETE"]),
        Route("/api/notifications/read", api_notifications_read, methods=["POST"]),
        Route("/api/notifications/test", api_notifications_test, methods=["POST"]),
        Route("/api/diagnostics", api_diagnostics, methods=["GET"]),
        Route("/api/audit", api_audit, methods=["GET"]),
        WebSocketRoute("/ws", ws_endpoint),
        Mount("/static", StaticFiles(directory=str(UI_DIR)), name="static"),
    ]

    return Starlette(
        debug=False,
        routes=routes,
        lifespan=lifespan,
    )
