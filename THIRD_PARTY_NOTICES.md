# Third-Party Notices

IRIS (Intelligent Responsive Interactive System) is built on top of open-source software. All upstream copyright notices and license terms are preserved.

## Upstream Foundation

- **Project:** Freefall (`https://github.com/walidboulanouar/freefall`)
- **License:** MIT License
- **Copyright:** Copyright (c) 2026 Freefall contributors
- **Attribution:** The computer-use protocol (`protocol/`), safety gate (`src/freefall/safety/`, `clients/brain/gate/`), Windows UI Automation / Graphics Capture client (`clients/windows/`), MCP server bridge (`src/freefall/mcp/`), and multi-provider adapters originate from Freefall v0.3.0.

## Key Runtime Dependencies

- **Starlette / Uvicorn** (BSD-3-Clause) — local loopback ASGI web & WebSocket server
- **HTTPX** (BSD-3-Clause) — async HTTP client for Google Gemini AI Studio API
- **MCP SDK (`mcp`)** (MIT) — Model Context Protocol integration
- **Pydantic** (MIT) — schema validation
- **Pillow** (HPND/MIT-CMU) — image/icon processing
- **MSS** (MIT) — optional screen capture backend (disabled by default)
- **sounddevice** (MIT) — real microphone & audio device enumeration and local VAD
- **edge-tts** (LGPL-3.0) — online natural multilingual female neural TTS
- **pywebview** (BSD-3-Clause) — native Windows WebView2 desktop window host
- **pywin32** (PSF) — native Windows system tray and Win32 integration
- **windows-rs (`windows`)** (MIT / Apache-2.0) — Microsoft Rust Windows API projection
- **serde / serde_json / tungstenite / regex / fancy-regex / getrandom** (MIT / Apache-2.0)

Please see `LICENSE` for the project MIT License.
