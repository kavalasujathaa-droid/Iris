<p align="center">
  <img src="assets/iris/iris-logo.svg" alt="IRIS Logo" width="132" />
</p>

<h1 align="center">IRIS — Intelligent Responsive Interactive System</h1>

<p align="center">
  <strong>A futuristic, lightweight, privacy-first Windows AI Desktop Assistant</strong><br />
  Built with Google Gemini AI, Multilingual Voice (English / Telugu / Hindi), Verified Windows Automation, MCP Plugins, and Native WebView2 UI.
</p>

<p align="center">
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D4?style=flat-square" />
  <img alt="Version" src="https://img.shields.io/badge/Version-1.0.0-00E5FF?style=flat-square" />
  <img alt="License" src="https://img.shields.io/badge/License-MIT-00E676?style=flat-square" />
  <img alt="AI Provider" src="https://img.shields.io/badge/Primary%20AI-Google%20Gemini-2979FF?style=flat-square" />
</p>

---

## Overview

**IRIS** is a customized Windows AI desktop assistant built on top of the open-source [Freefall](https://github.com/walidboulanouar/freefall) agent foundation (`v0.3.0`, MIT License). It is engineered for smooth, low-overhead performance on laptops like the **HP Victus 15 (8 GB RAM, 512 GB SSD, 4 GB GPU)** without Electron bloat or forced local LLM downloads.

**Maintainer:** Kolusu Poorna Sai Rahul ([@kavalasujathaa-droid](https://github.com/kavalasujathaa-droid))  
**Repository:** https://github.com/kavalasujathaa-droid/IRIS

---

## Screenshots

<p align="center">
  <img src="assets/iris/iris-splash.png" alt="IRIS Splash Banner" width="88%" />
</p>

*(Live desktop screenshots captured during build are saved in `assets/iris/screenshots/`.)*

---

## Key Features (Implemented & Verified)

### Futuristic Desktop UI (15 Functional Screens)
- Obsidian black & midnight navy palette with cyan (`#00E5FF`) and electric blue (`#2979FF`) accents.
- Lightweight **native Microsoft Edge WebView2** desktop window (`pywebview`) — no Electron overhead.
- Original animated Canvas 2D **IRIS optical core** reacting directly to real backend states (`idle`, `listening`, `processing`, `speaking`, `executing`, `success`, `error`). No female avatar, no lip movement.
- Automatically pauses animation when minimized or hidden to save CPU/GPU.
- **Screens included:** Startup/Loading, Conversation, Voice Listening, AI Processing Pipeline, AI Speaking & Response, Conversation History, AI Providers, Voice & Audio, Windows Automation, Plugins, Privacy & Permissions, System Diagnostics, Reminders & Notes, Notifications, Application Settings.

### Google Gemini AI (Preferred Provider)
- Secure **Windows DPAPI** encrypted credential vault (`%LOCALAPPDATA%\IRIS\vault.dat`) — keys never touch disk in plaintext and never appear in logs.
- Live API key validation (`GET /v1beta/models`) with latency diagnostics and dynamic model refresh.
- Configurable Gemini model (`gemini-2.5-flash` default, `gemini-2.5-flash-lite`, `gemini-2.5-pro`, `gemini-2.0-flash`, `gemini-3.1-flash-lite`).
- SSE streaming responses with instant cancellation/interruption.
- Verified tool/function calling wired into the Windows automation pipeline.
- Rate-limit (HTTP 429) backoff and sanitized error reporting.
- Preserves optional upstream Freefall providers (`openai`, `anthropic`, `openrouter`, `deepseek`) without requiring Ollama.

### Advanced Multilingual Voice Assistant
- Wake word: **`"Hey IRIS"`** (English, Telugu `హే ఐరిస్`, Hindi `हे आयरिस`) — **OFF by default** until user enables consent.
- Natural **female neural TTS** via `edge-tts`:
  - `en-IN-NeerjaNeural` (English — India)
  - `en-US-AriaNeural` (English — US)
  - `te-IN-ShrutiNeural` (Telugu)
  - `hi-IN-SwaraNeural` (Hindi)
  - Automatic offline fallback to Windows SAPI5 (`Microsoft Zira Desktop` female voice).
- Automatic Unicode script-based language detection and multilingual code-switching support.
- Instant voice interruption during AI replies.
- Startup greeting: **`"Hello Devil, how are you?"`**
- Real microphone & speaker device enumeration (`sounddevice`) and local RMS VAD waveform monitor.

### Verified Windows Desktop Automation
Every command flows through:
```text
User Command → Intent / Gemini Tool → Capability & Safety Validation → Execution → Verification → Natural Response
```
- **Never fakes success:** Launching apps verifies a running process/PID before reporting success.
- App launch & graceful close (sensitive processes require UI confirmation modal).
- Open websites, YouTube (home & search), WhatsApp (desktop app with Web fallback), Google web search.
- Bounded file search (`Desktop`, `Documents`, `Downloads`, `Pictures`, `Music`, `Videos`).
- System volume, mute, media playback controls, and WMI display brightness (with verification).
- Live hardware telemetry: CPU, RAM, GPU (`nvidia-smi` when present), Storage, Battery, Network.
- **Honest hardware capability matrix:** Vendor-locked controls like HP Victus fan speed and keyboard RGB backlight are explicitly reported as unsupported via standard documented Windows APIs.

### Plugin System & MCP Bridge
- Manifest validation (`iris-plugin.json`) for external plugins under `%LOCALAPPDATA%\IRIS\plugins\`.
- Explicit user trust/approval gate — **unknown plugins never execute automatically**.
- Built-in plugins plus upstream **Freefall MCP Computer-Use Bridge** (`iris mcp`).

### Privacy, Security & Native Windows Controls
- **Screen awareness disabled by default.**
- Live `MIC` and `SCR` status indicators in the sidebar.
- Global **Emergency Stop** button & hotkey (`Ctrl+Shift+Alt+S`) cancelling active AI streams, TTS, and queued confirmations.
- One-click **Revoke All Permissions** and redacted audit log.
- Single-instance Windows mutex, native Win32 system tray icon, minimize-to-tray, global hotkeys (`Alt+I`, `Alt+Shift+I`, `Ctrl+Shift+Alt+S`), and optional Windows startup (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`).
- Loopback-only (`127.0.0.1`) server with `HttpOnly; SameSite=Strict` session cookie authentication and strict Host header validation.

---

## Architecture

```mermaid
flowchart LR
    UI["IRIS WebView2 UI\n(15 Screens + Canvas 2D Core)"] <-->|"HTTP + WebSocket\n127.0.0.1 (Session Auth)"| SRV["IRIS Starlette Server\n(src/iris/server.py)"]
    SRV --> GEM["Google Gemini Client\n(SSE + Tools + 429 Backoff)"]
    SRV --> VAULT["DPAPI Credential Vault\n(vault.dat)"]
    SRV --> VOICE["Voice Engine\n(VAD + edge-tts + SAPI5)"]
    SRV --> AUTO["Automation Engine\n(Verified Win32 / WMI)"]
    SRV --> PRIV["Permission & Safety Gate\n(Screen Off by Default)"]
    SRV --> PLUG["Plugin Manager\n(Approval Gate + Freefall MCP)"]
    SRV --> DB["SQLite WAL Store\n(History, Reminders, Audit)"]
    TRAY["Win32 System Tray\n& Global Hotkeys"] --> SRV
```

---

## Installation & Quick Start

### Supported Systems
- **Windows 10 / Windows 11 (x64)**
- **Python 3.11+** (or use the standalone packaged release)
- **Microsoft Edge WebView2 Runtime** (pre-installed on Windows 11)

### Run From Source

```powershell
git clone https://github.com/kavalasujathaa-droid/IRIS.git
cd IRIS
uv venv --python 3.11 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev,voice,desktop]"

# Launch IRIS desktop assistant
.venv\Scripts\iris.exe
```

### CLI Commands

```powershell
iris            # Launch native IRIS desktop app + system tray
iris serve      # Run local backend server only (default port 8787)
iris doctor     # Print JSON diagnostics, telemetry & capabilities
iris mcp        # Start upstream Freefall MCP server bridge
iris version    # Print version and maintainer info
```

### Google Gemini API Configuration
1. Get an API key from [Google AI Studio](https://aistudio.google.com/app/apikey).
2. Open **IRIS → AI Providers**.
3. Paste your key and click **Save Key** (encrypted via Windows DPAPI).
4. Click **Validate** to verify connectivity and refresh available Gemini models.
5. Do **not** commit real API keys or `.env` files to Git.

---

## Voice Command Examples

- `"Hey IRIS, open YouTube"`
- `"Hey IRIS, search YouTube for Telugu songs"`
- `"Open WhatsApp"` / `"Open Notepad"` / `"Open Calculator"`
- `"Check battery status"` / `"Check CPU and RAM usage"`
- `"Set volume to 50%"` / `"Mute volume"` / `"Play pause"`
- `"Set brightness to 70%"`
- `"Find files named resume"`
- `"Remind me to drink water in 30 minutes"`

---

## Testing

```powershell
# Run custom IRIS unit & integration tests + core upstream tests
.venv\Scripts\python.exe -m pytest tests/test_iris.py tests/test_gemini_providers.py tests/test_gemini_thinking_budget.py tests/test_mcp_tool_errors.py tests/test_redact.py tests/test_privacy.py tests/test_windows_policy.py tests/test_windows_input.py -v

# Run Rust Windows client library tests
cargo test --manifest-path clients/Cargo.toml --locked -p freefall-windows --lib
```

---

## Known Limitations
- **Unsigned binaries:** Locally compiled Windows executables (`IRIS.exe`) do not carry a commercial Authenticode signature; Windows SmartScreen may warn on first run.
- **Manufacturer-locked hardware:** HP Victus 15 fan speed and keyboard RGB lighting are not exposed via standard documented Windows APIs and are reported honestly as unsupported.
- **Online vs Offline Voice:** Neural female voices (`edge-tts`) and Web Speech recognition require internet connectivity. Offline TTS falls back automatically to Windows SAPI5 (`Microsoft Zira Desktop`).
- **Background wake word:** Off by default; relies on explicit user consent and microphone permission.

---

## Upstream Attribution & License

IRIS preserves the original **MIT License** and copyright notices.

- **Upstream Foundation:** [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) (`v0.3.0`, Copyright (c) 2026 Freefall contributors).
- **Custom IRIS Architecture & Enhancements:** Copyright (c) 2026 Kolusu Poorna Sai Rahul.
- See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for full details.
- See [docs/PLUGIN_DEVELOPMENT.md](docs/PLUGIN_DEVELOPMENT.md) and [docs/WINDOWS_TROUBLESHOOTING.md](docs/WINDOWS_TROUBLESHOOTING.md) for guides.
