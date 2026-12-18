# IRIS Plugin Development Guide

IRIS plugins extend the assistant cleanly while enforcing explicit user trust and permission approval. **Unknown plugins are never executed automatically.**

## Plugin Directory

Place external plugins under:

```text
%LOCALAPPDATA%\IRIS\plugins\<plugin-id>\
```

## Manifest Format (`iris-plugin.json`)

```json
{
  "id": "my-custom-plugin",
  "name": "My Custom Plugin",
  "version": "1.0.0",
  "author": "Your Name",
  "description": "Briefly describe what this plugin does.",
  "kind": "external",
  "permissions": ["web_access"],
  "entrypoint": "main.py"
}
```

### Rules
- `id` must match `^[a-z0-9][a-z0-9_-]{1,48}$`.
- `permissions` must be an explicit list of requested IRIS permission names (`microphone`, `background_wake_word`, `screen_awareness`, `app_launch`, `app_close`, `web_access`, `file_access`, `input_automation`, `notifications`).
- Invalid JSON manifests are flagged as `invalid` and cannot be approved or enabled.
- Valid newly discovered plugins appear as `pending_approval` in the **Plugins** screen until the user explicitly approves and enables them.

## MCP Bridge

IRIS preserves the upstream Freefall Model Context Protocol (MCP) server:

```powershell
iris mcp
```

It appears in the **Plugins** screen as **Freefall MCP Computer-Use Bridge** (disabled by default until explicitly enabled).
