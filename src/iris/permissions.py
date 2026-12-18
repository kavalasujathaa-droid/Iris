"""Privacy, permission governance, and sensitive-action confirmation queue."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .db import IrisDatabase


PERMISSION_DEFINITIONS: dict[str, dict[str, Any]] = {
    "microphone": {
        "label": "Microphone Access",
        "description": "Allow voice commands, push-to-talk, and real-time waveform visualization.",
        "default": True,
        "risk": "medium",
    },
    "background_wake_word": {
        "label": "Background Wake Word ('Hey IRIS')",
        "description": "Keep listening locally for 'Hey IRIS' even when minimized to the system tray.",
        "default": False,
        "risk": "medium",
    },
    "screen_awareness": {
        "label": "Screen Awareness & Capture",
        "description": "Optional screen frame analysis. Disabled by default; never captures without explicit opt-in.",
        "default": False,
        "risk": "high",
    },
    "app_launch": {
        "label": "Launch Windows Applications",
        "description": "Open installed apps such as Chrome, Notepad, VS Code, Calculator, and WhatsApp.",
        "default": True,
        "risk": "low",
    },
    "app_close": {
        "label": "Close Windows Applications",
        "description": "Request graceful close of running apps (confirmation required for sensitive apps).",
        "default": True,
        "risk": "medium",
    },
    "web_access": {
        "label": "Open Websites & Web Search",
        "description": "Launch websites, YouTube, WhatsApp Web, and search queries in your default browser.",
        "default": True,
        "risk": "low",
    },
    "file_access": {
        "label": "File & Folder Access",
        "description": "Search and open files inside safe user folders (Desktop, Documents, Downloads, Pictures).",
        "default": True,
        "risk": "medium",
    },
    "input_automation": {
        "label": "Mouse & Keyboard Automation",
        "description": "Allow typing requested text and automated UI input through the safety gate.",
        "default": False,
        "risk": "high",
    },
    "notifications": {
        "label": "Windows Notifications",
        "description": "Display desktop toast notifications for reminders, alarms, and completed tasks.",
        "default": True,
        "risk": "low",
    },
}


@dataclass
class PendingConfirmation:
    id: str
    action: str
    summary: str
    risk: str
    created_at: float
    future: asyncio.Future[bool]


class PermissionManager:
    """Centralized permission checks and confirmation workflow."""

    def __init__(self, db: IrisDatabase, broadcast: Callable[[dict[str, Any]], Awaitable[None]] | None = None):
        self.db = db
        self._broadcast = broadcast
        self._pending: dict[str, PendingConfirmation] = {}
        self.mic_active: bool = False
        self.screen_capture_active: bool = False
        self._ensure_defaults()

    def _ensure_defaults(self) -> None:
        existing = self.db.get_permissions()
        for name, meta in PERMISSION_DEFINITIONS.items():
            if name not in existing:
                self.db.set_permission(name, bool(meta["default"]))

    def is_granted(self, name: str) -> bool:
        stored = self.db.get_permissions()
        if name in stored:
            return bool(stored[name])
        meta = PERMISSION_DEFINITIONS.get(name)
        return bool(meta["default"]) if meta else False

    def set(self, name: str, granted: bool) -> dict[str, Any]:
        if name not in PERMISSION_DEFINITIONS:
            raise ValueError(f"Unknown permission: {name}")
        self.db.set_permission(name, bool(granted))
        self.db.log_audit("privacy", f"permission.{name}", "granted" if granted else "revoked", "")
        return self.list_all()

    def revoke_all(self) -> dict[str, Any]:
        for name in PERMISSION_DEFINITIONS:
            self.db.set_permission(name, False)
        self.mic_active = False
        self.screen_capture_active = False
        self.cancel_all_confirmations()
        self.db.log_audit("privacy", "revoke_all", "revoked", "All permissions revoked by user")
        return self.list_all()

    def list_all(self) -> dict[str, Any]:
        stored = self.db.get_permissions()
        items = []
        for name, meta in PERMISSION_DEFINITIONS.items():
            items.append({
                "name": name,
                "label": meta["label"],
                "description": meta["description"],
                "risk": meta["risk"],
                "default": meta["default"],
                "granted": bool(stored.get(name, meta["default"])),
            })
        return {
            "permissions": items,
            "indicators": {
                "mic_active": self.mic_active,
                "screen_capture_active": self.screen_capture_active,
                "pending_confirmations": len(self._pending),
            },
        }

    async def request_confirmation(self, action: str, summary: str, risk: str = "high", timeout_s: float = 45.0) -> bool:
        """Ask the user in the UI to approve a sensitive action; auto-denies on timeout."""
        cid = uuid.uuid4().hex[:10]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        item = PendingConfirmation(id=cid, action=action, summary=summary, risk=risk, created_at=time.time(), future=fut)
        self._pending[cid] = item
        self.db.log_audit("security", action, "awaiting_confirm", summary)
        if self._broadcast:
            await self._broadcast({
                "type": "confirmation_request",
                "id": cid,
                "action": action,
                "summary": summary,
                "risk": risk,
                "timeout_s": timeout_s,
            })
        try:
            approved = await asyncio.wait_for(fut, timeout=timeout_s)
            self.db.log_audit("security", action, "approved" if approved else "denied", summary)
            return bool(approved)
        except asyncio.TimeoutError:
            self.db.log_audit("security", action, "timeout_denied", summary)
            return False
        finally:
            self._pending.pop(cid, None)

    def resolve_confirmation(self, cid: str, approved: bool) -> bool:
        item = self._pending.get(cid)
        if not item or item.future.done():
            return False
        item.future.set_result(bool(approved))
        return True

    def cancel_all_confirmations(self) -> None:
        for item in list(self._pending.values()):
            if not item.future.done():
                item.future.set_result(False)
        self._pending.clear()
