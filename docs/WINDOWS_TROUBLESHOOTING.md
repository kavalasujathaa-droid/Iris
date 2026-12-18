# Windows Troubleshooting Guide

## WebView2 Desktop Window
IRIS uses the native Microsoft Edge WebView2 runtime pre-installed on Windows 11 (and most Windows 10 systems). If the window does not open, install the Evergreen WebView2 Runtime from Microsoft; IRIS will automatically fall back to opening your default browser at `http://127.0.0.1:<port>/`.

## Google Gemini API Key
- Add your key from Google AI Studio inside **AI Providers**.
- Keys are encrypted per Windows user via **DPAPI** (`%LOCALAPPDATA%\IRIS\vault.dat`) and are never logged.
- If validation returns `401`/`403`, verify the key and ensure the Generative Language API is allowed.
- If validation returns `429`, wait briefly and retry or check your quota in Google AI Studio.

## Microphone & Wake Word ("Hey IRIS")
- Verify **Windows Settings → Privacy & security → Microphone → Let desktop apps access your microphone** is enabled.
- Wake word listening is **OFF by default** for privacy. Enable it in the top bar or **Voice & Audio** settings.
- In offline environments, TTS automatically falls back to Windows SAPI5 (`Microsoft Zira Desktop` female voice).

## Brightness, Fan Speed & Keyboard Lighting (HP Victus 15)
- **Display Brightness:** Supported on internal laptop panels via WMI (`WmiMonitorBrightnessMethods`). External monitors often reject WMI brightness and IRIS will report this honestly.
- **Fan Speed & Keyboard RGB:** Not exposed through standard documented Windows APIs on HP Victus 15. IRIS intentionally reports these as unsupported instead of bypassing firmware security or faking success. Use OMEN Gaming Hub for hardware thermal/lighting controls.

## Smart App Control / Unsigned Executable
Release binaries built locally (`IRIS.exe`) are unsigned (no commercial Authenticode certificate). Windows Defender SmartScreen may display a prompt on first launch; click **More info → Run anyway** only if you verified the published SHA-256 checksum.

## Performance Tips (8 GB RAM / 4 GB GPU)
- Keep **HP Victus 15 Low-Power Mode** enabled in **Settings**.
- IRIS pauses Canvas animations automatically when minimized to the system tray.
- No local LLMs or Ollama downloads are required.
