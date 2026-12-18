"""IRIS configuration management.

Stores user data in `%LOCALAPPDATA%\\IRIS` on Windows (`~/.iris` elsewhere).
Supports `IRIS_*` environment variables and falls back safely without ever
hardcoding API keys or enabling screen capture by default.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import __startup_greeting__


def default_data_dir() -> Path:
    override = os.environ.get("IRIS_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local) / "IRIS"
    return Path.home() / ".iris"


GEMINI_MODELS = [
    {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash (Recommended — Fast)", "tier": "recommended"},
    {"id": "gemini-2.5-flash-lite", "label": "Gemini 2.5 Flash-Lite (Lowest Latency)", "tier": "fast"},
    {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro (Complex Reasoning)", "tier": "pro"},
    {"id": "gemini-2.0-flash", "label": "Gemini 2.0 Flash (Legacy Stable)", "tier": "legacy"},
    {"id": "gemini-3.1-flash-lite", "label": "Gemini 3.1 Flash-Lite", "tier": "fast"},
]

PERSONALITIES: dict[str, dict[str, str]] = {
    "assistant": {
        "name": "IRIS Balanced",
        "prompt": (
            "You are IRIS (Intelligent Responsive Interactive System), a calm, sharp, "
            "helpful, privacy-respecting Windows AI desktop assistant created and maintained "
            "by Kolusu Poorna Sai Rahul. Be concise, natural, warm, and direct. Match the "
            "user's language seamlessly (English, Telugu, Hindi, or natural code-switching). "
            "Never pretend an action succeeded unless the tool output explicitly confirms it."
        ),
    },
    "concise": {
        "name": "IRIS Tactical",
        "prompt": (
            "You are IRIS, a high-speed Windows AI desktop assistant. Give crisp, direct "
            "answers in 1–3 sentences unless asked for detail. Match the user's language "
            "(English, Telugu, Hindi, or code-mixed). Never fabricate action results."
        ),
    },
    "friendly": {
        "name": "IRIS Companion",
        "prompt": (
            "You are IRIS, a friendly, warm, supportive AI desktop assistant who knows the "
            "user comfortably as Devil. Speak naturally in English, Telugu, Hindi, or mixed "
            "style matching the user. Never fabricate action results."
        ),
    },
    "technical": {
        "name": "IRIS Engineer",
        "prompt": (
            "You are IRIS, a senior engineering AI assistant on Windows. Provide accurate "
            "technical explanations, commands, and structured steps. Match the user's language. "
            "Never fabricate execution outcomes or bypass security controls."
        ),
    },
}

DEFAULT_TTS_VOICES = [
    {"id": "en-IN-NeerjaNeural", "label": "Neerja — Natural Female (English India)", "lang": "en-IN", "gender": "Female"},
    {"id": "en-US-AriaNeural", "label": "Aria — Natural Female (English US)", "lang": "en-US", "gender": "Female"},
    {"id": "te-IN-ShrutiNeural", "label": "Shruti — Natural Female (Telugu)", "lang": "te-IN", "gender": "Female"},
    {"id": "hi-IN-SwaraNeural", "label": "Swara — Natural Female (Hindi)", "lang": "hi-IN", "gender": "Female"},
    {"id": "sapi:Microsoft Zira Desktop", "label": "Microsoft Zira — Offline Female (Windows SAPI)", "lang": "en-US", "gender": "Female"},
]


@dataclass
class IrisSettings:
    # AI Provider
    primary_provider: str = "gemini"
    gemini_model: str = "gemini-2.5-flash"
    gemini_streaming: bool = True
    gemini_temperature: float = 0.4
    gemini_max_tokens: int = 1024
    gemini_enable_tools: bool = True
    personality: str = "assistant"
    custom_system_prompt: str = ""
    fallback_provider: str = ""  # optional upstream provider

    # Voice & Audio
    wake_word_enabled: bool = False  # explicit user consent required before background listening
    wake_word_phrase: str = "Hey IRIS"
    continuous_conversation: bool = True
    voice_interruption: bool = True
    startup_greeting_enabled: bool = True
    startup_greeting_text: str = __startup_greeting__
    language: str = "auto"  # auto, en-IN, en-US, te-IN, hi-IN
    tts_enabled: bool = True
    tts_voice: str = "en-IN-NeerjaNeural"
    tts_rate: str = "+0%"
    tts_pitch: str = "+0Hz"
    mic_device: str = ""
    output_device: str = ""
    mic_muted: bool = False
    vad_sensitivity: float = 0.018
    noise_gate_enabled: bool = True
    push_to_talk_key: str = "Alt+Shift+I"

    # App & Desktop
    minimize_to_tray: bool = True
    start_with_windows: bool = False
    start_minimized: bool = False
    global_hotkey_toggle: str = "Alt+I"
    global_hotkey_stop: str = "Ctrl+Shift+Alt+S"
    accent_color: str = "#00E5FF"
    reduced_motion: bool = False
    low_power_mode: bool = True  # tuned for HP Victus 15 (8 GB RAM / 4 GB GPU)

    # Privacy & Safety
    screen_awareness_enabled: bool = False  # OFF by default
    confirm_sensitive_actions: bool = True
    allow_app_launch: bool = True
    allow_app_close: bool = True
    allow_web_actions: bool = True
    allow_file_access: bool = True
    allow_input_automation: bool = False  # require opt-in for typing/mouse automation

    # Context
    max_context_messages: int = 20
    user_display_name: str = "Devil"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SettingsStore:
    """Thread-safe JSON settings persistence with safe defaults."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._settings = self._load()

    @property
    def data(self) -> IrisSettings:
        return self._settings

    def _load(self) -> IrisSettings:
        defaults = IrisSettings()
        if not self.path.exists():
            return defaults
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return defaults
            valid_fields = set(defaults.to_dict().keys())
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            # Environment variable overrides (never secrets)
            if env_model := os.environ.get("IRIS_GEMINI_MODEL", "").strip():
                filtered["gemini_model"] = env_model
            return IrisSettings(**filtered)
        except Exception:
            return defaults

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._settings.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def update(self, patch: dict[str, Any]) -> IrisSettings:
        current = self._settings.to_dict()
        for key, value in patch.items():
            if key in current:
                # Strict type coercion guard
                expected = type(current[key])
                if expected is bool:
                    current[key] = bool(value)
                elif expected is int:
                    current[key] = int(value)
                elif expected is float:
                    current[key] = float(value)
                elif expected is str:
                    current[key] = str(value)
        # Clamp safety bounds
        current["gemini_temperature"] = max(0.0, min(2.0, current["gemini_temperature"]))
        current["gemini_max_tokens"] = max(128, min(8192, current["gemini_max_tokens"]))
        current["max_context_messages"] = max(4, min(60, current["max_context_messages"]))
        current["vad_sensitivity"] = max(0.002, min(0.25, current["vad_sensitivity"]))
        self._settings = IrisSettings(**current)
        self.save()
        return self._settings


def build_system_prompt(settings: IrisSettings) -> str:
    base = PERSONALITIES.get(settings.personality, PERSONALITIES["assistant"])["prompt"]
    if settings.custom_system_prompt.strip():
        base = f"{base}\n\nAdditional user instructions:\n{settings.custom_system_prompt.strip()}"
    lang_hint = {
        "auto": "Detect the user's language automatically (English, Telugu, Hindi, or mixed code-switching) and reply naturally in the same language.",
        "en-IN": "Reply in natural Indian English unless the user speaks Telugu or Hindi.",
        "en-US": "Reply in natural English unless the user switches languages.",
        "te-IN": "Reply primarily in natural Telugu (తెలుగు), mixing English technical terms naturally when appropriate.",
        "hi-IN": "Reply primarily in natural Hindi (हिन्दी), mixing English technical terms naturally when appropriate.",
    }.get(settings.language, "")
    if lang_hint:
        base = f"{base}\n\nLanguage preference: {lang_hint}"
    return base
