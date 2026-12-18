"""IRIS Plugin System with explicit trust/approval gating & MCP bridge.

Never executes unknown/untrusted plugins automatically. Plugins discovered in
`%LOCALAPPDATA%\\IRIS\\plugins\\<id>\\iris-plugin.json` are validated and shown
as `pending_approval` until the user explicitly approves them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .db import IrisDatabase

_SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")

BUILTIN_PLUGINS: list[dict[str, Any]] = [
    {
        "id": "iris-system-monitor",
        "name": "System Monitor & Diagnostics",
        "version": "1.0.0",
        "author": "Kolusu Poorna Sai Rahul",
        "description": "Real-time CPU, RAM, GPU, storage, battery, network, and laptop capability telemetry.",
        "kind": "builtin",
        "permissions": ["system_telemetry"],
        "default_enabled": True,
    },
    {
        "id": "iris-windows-automation",
        "name": "Windows Desktop Automation",
        "version": "1.0.0",
        "author": "Kolusu Poorna Sai Rahul",
        "description": "Verified app launching/closing, websites, YouTube, WhatsApp, file search, volume, brightness, and media controls.",
        "kind": "builtin",
        "permissions": ["app_launch", "app_close", "web_access", "file_access"],
        "default_enabled": True,
    },
    {
        "id": "iris-reminders-notes",
        "name": "Reminders, Alarms & Notes",
        "version": "1.0.0",
        "author": "Kolusu Poorna Sai Rahul",
        "description": "Local SQLite reminders, alarms, to-do lists, and notes with native Windows toast notifications.",
        "kind": "builtin",
        "permissions": ["notifications"],
        "default_enabled": True,
    },
    {
        "id": "freefall-mcp-bridge",
        "name": "Freefall MCP Computer-Use Bridge",
        "version": "0.3.0",
        "author": "Freefall contributors (upstream MIT)",
        "description": "Exposes upstream MCP tools (observe, run_task, task_status, act, point, decide, stop) over stdio or authenticated HTTP.",
        "kind": "mcp",
        "permissions": ["screen_awareness", "input_automation"],
        "default_enabled": False,
    },
]


class PluginManager:
    """Discover, validate, approve, and manage IRIS & MCP plugins."""

    def __init__(self, plugins_dir: Path, db: IrisDatabase):
        self.plugins_dir = Path(plugins_dir)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.db = db
        self._init_builtins()

    def _init_builtins(self) -> None:
        for p in BUILTIN_PLUGINS:
            state = self.db.get_plugin_state(p["id"])
            if state is None:
                self.db.set_plugin_state(
                    p["id"],
                    enabled=bool(p["default_enabled"]),
                    approved=True,
                    config={},
                )

    def _discover_external(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        if not self.plugins_dir.is_dir():
            return found
        for manifest_path in sorted(self.plugins_dir.glob("*/iris-plugin.json")):
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Manifest root must be an object")
                pid = str(data.get("id", "")).strip()
                if not _SAFE_ID.fullmatch(pid):
                    raise ValueError(f"Invalid plugin id '{pid}'")
                name = str(data.get("name", pid)).strip()
                version = str(data.get("version", "0.1.0")).strip()
                perms = data.get("permissions", [])
                if not isinstance(perms, list) or not all(isinstance(x, str) for x in perms):
                    raise ValueError("permissions must be a list of strings")
                found.append({
                    "id": pid,
                    "name": name,
                    "version": version,
                    "author": str(data.get("author", "Third-party")).strip(),
                    "description": str(data.get("description", "")).strip(),
                    "kind": str(data.get("kind", "external")).strip(),
                    "permissions": perms,
                    "entrypoint": str(data.get("entrypoint", "")).strip(),
                    "manifest_path": str(manifest_path),
                    "valid": True,
                    "error": "",
                })
            except Exception as exc:
                found.append({
                    "id": manifest_path.parent.name,
                    "name": manifest_path.parent.name,
                    "version": "?",
                    "author": "Unknown",
                    "description": "",
                    "kind": "external",
                    "permissions": [],
                    "manifest_path": str(manifest_path),
                    "valid": False,
                    "error": str(exc),
                })
        return found

    def list_plugins(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for p in BUILTIN_PLUGINS:
            state = self.db.get_plugin_state(p["id"]) or {"enabled": p["default_enabled"], "approved": True, "config": {}}
            status = "active" if (state["enabled"] and state["approved"]) else "disabled"
            result.append({**p, **state, "valid": True, "error": "", "status": status})

        for ext in self._discover_external():
            state = self.db.get_plugin_state(ext["id"]) or {"enabled": False, "approved": False, "config": {}}
            if not ext["valid"]:
                status = "invalid"
            elif not state["approved"]:
                status = "pending_approval"
            elif state["enabled"]:
                status = "active"
            else:
                status = "disabled"
            result.append({**ext, **state, "status": status})
        return result

    def set_approval(self, plugin_id: str, approved: bool) -> dict[str, Any]:
        plugins = {p["id"]: p for p in self.list_plugins()}
        if plugin_id not in plugins:
            raise ValueError(f"Plugin '{plugin_id}' not found")
        if not plugins[plugin_id]["valid"]:
            raise ValueError(f"Cannot approve invalid plugin: {plugins[plugin_id]['error']}")
        cur = self.db.get_plugin_state(plugin_id) or {"enabled": False, "config": {}}
        enabled = bool(cur["enabled"]) if approved else False
        self.db.set_plugin_state(plugin_id, enabled=enabled, approved=bool(approved), config=cur["config"])
        self.db.log_audit("plugins", f"plugin.{'approve' if approved else 'revoke'}", "ok", plugin_id)
        return next(p for p in self.list_plugins() if p["id"] == plugin_id)

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        plugins = {p["id"]: p for p in self.list_plugins()}
        if plugin_id not in plugins:
            raise ValueError(f"Plugin '{plugin_id}' not found")
        target = plugins[plugin_id]
        if enabled and not target["approved"]:
            raise ValueError("Plugin must be explicitly approved before it can be enabled.")
        if enabled and not target["valid"]:
            raise ValueError(f"Plugin manifest is invalid: {target['error']}")
        self.db.set_plugin_state(plugin_id, enabled=bool(enabled), approved=bool(target["approved"]), config=target.get("config", {}))
        self.db.log_audit("plugins", f"plugin.{'enable' if enabled else 'disable'}", "ok", plugin_id)
        return next(p for p in self.list_plugins() if p["id"] == plugin_id)

    def update_config(self, plugin_id: str, config: dict[str, Any]) -> dict[str, Any]:
        cur = self.db.get_plugin_state(plugin_id)
        if cur is None:
            raise ValueError(f"Plugin '{plugin_id}' not found")
        self.db.set_plugin_state(plugin_id, enabled=cur["enabled"], approved=cur["approved"], config=config)
        return next(p for p in self.list_plugins() if p["id"] == plugin_id)
