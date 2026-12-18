# Changelog

All notable changes to **IRIS (Intelligent Responsive Interactive System)** are documented here.

## [1.0.0] — 2026-12-19

### Added (IRIS Custom Contributions)
- **Complete IRIS identity & assets:** Original geometric optical-core SVG logo, multi-size Windows `iris.ico`, PNG icons, and splash screen (no avatar, no lip movement).
- **15-screen futuristic desktop UI** (obsidian/navy/cyan/electric-blue palette) served via lightweight native Windows WebView2 (`pywebview`), zero Electron overhead.
- **Animated Canvas 2D IRIS core** reacting to real backend states (`idle`, `listening`, `processing`, `speaking`, `executing`, `success`, `error`) and live microphone RMS levels, auto-pausing when hidden for HP Victus 15 efficiency.
- **Google Gemini AI primary provider:** Encrypted Windows DPAPI credential vault, live key validation (`GET /v1beta/models`), dynamic model selection, SSE streaming, verified tool/function calling, 429 rate-limit backoff, connectivity diagnostics.
- **Multilingual voice subsystem:** Wake word `"Hey IRIS"` (English, Telugu `హే ఐరిస్`, Hindi `हे आयरिस`), script-based auto language detection, natural female neural TTS (`en-IN-NeerjaNeural`, `en-US-AriaNeural`, `te-IN-ShrutiNeural`, `hi-IN-SwaraNeural`) with offline Windows SAPI5 (`Microsoft Zira Desktop`) fallback, voice interruption, local VAD waveform monitor, startup greeting `"Hello Devil, how are you?"`.
- **Verified Windows desktop automation:** App discovery & launch with PID verification (never fakes success), graceful app closing with sensitive-process confirmation, websites/YouTube/WhatsApp/web search, file search, volume, WMI display brightness, media controls, real CPU/RAM/GPU/battery/storage/network telemetry, honest unsupported capability reporting for vendor-locked fan/RGB controls.
- **Plugin management:** Manifest validation, explicit trust/approval gate before execution, built-in plugins + upstream Freefall MCP Bridge card.
- **Privacy & security:** Screen awareness disabled by default, background wake-word requires explicit consent, sensitive-action confirmation modal, global Emergency Stop (`Ctrl+Shift+Alt+S`), one-click Revoke All, redacted security audit log, HttpOnly SameSite=Strict loopback auth.
- **Native Windows integration:** Single-instance mutex, `pywin32` system tray controls, minimize-to-tray, global hotkeys (`Alt+I`, `Alt+Shift+I`, `Ctrl+Shift+Alt+S`), configurable Windows startup (`HKCU\...\Run`), native Windows Toast notifications.
- **Reminders, alarms, notes & to-do lists** backed by local SQLite WAL storage with background reminder trigger loop.
- **Testing:** Custom unit and integration test suite (`tests/test_iris.py`) covering vault DPAPI, DB, voice, permissions, confirmations, plugins, automation, Gemini, and FastAPI/Starlette HTTP + WebSocket auth.

### Preserved (Upstream Freefall v0.3.0)
- Original MIT license, copyright notices, and git commit history (`upstream` remote + `upstream-baseline-v0.3.0` tag).
- Freefall Rust Windows client (`clients/windows/`), protocol (`protocol/`), safety gate (`clients/brain/gate/`), MCP server (`src/freefall/mcp/`), and optional AI provider adapters.
