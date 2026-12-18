"""Offline Vosk wake-word & STT engine + model manager for IRIS.

Runs 100% locally with zero dependency on browser Web Speech API (eliminating
WebView2/Edge 'Recognition error: network' permanently).
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import threading
import wave
import zipfile
from pathlib import Path
from typing import Any

import httpx

MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "en-in": {
        "name": "vosk-model-small-en-in-0.4",
        "label": "English (India) — Offline Wake Word & STT",
        "url": "https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip",
        "size_mb": 35.8,
        "lang": "en-IN",
    },
    "en-us": {
        "name": "vosk-model-small-en-us-0.15",
        "label": "English (US) — Offline Wake Word & STT",
        "url": "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip",
        "size_mb": 39.3,
        "lang": "en-US",
    },
    "hi": {
        "name": "vosk-model-small-hi-0.22",
        "label": "Hindi (हिन्दी) — Offline STT",
        "url": "https://alphacephei.com/vosk/models/vosk-model-small-hi-0.22.zip",
        "size_mb": 42.4,
        "lang": "hi-IN",
    },
    "te": {
        "name": "vosk-model-small-te-0.42",
        "label": "Telugu (తెలుగు) — Offline STT",
        "url": "https://alphacephei.com/vosk/models/vosk-model-small-te-0.42.zip",
        "size_mb": 57.7,
        "lang": "te-IN",
    },
}

# Wake phrases checked against offline Vosk partial & final transcriptions.
# Phonetic variants cover natural Indian English pronunciations of "IRIS".
WAKE_REGEX = re.compile(
    r"\b(?:hey|hi|ok|okay|hello|a)\s+(?:iris|irish|eyris|airis|ires|i\s*ris|high\s*risk|high\s*res|hi\s*res|eye\s*ris|i\s*res)\b",
    re.I,
)
# Also match standalone "hey iris" variants without strict trailing boundary
WAKE_WORDS_GRAMMAR = [
    "hey iris",
    "hi iris",
    "okay iris",
    "ok iris",
    "hello iris",
    "hey irish",
    "iris",
    "[unk]",
]


def pcm16_to_wav_bytes(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw mono PCM16 bytes in a standard WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _model_search_roots(user_data_dir: Path | None = None) -> list[Path]:
    roots: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        roots.append(Path(sys._MEIPASS) / "assets" / "iris" / "models")
    if user_data_dir is not None:
        roots.append(Path(user_data_dir) / "models")
    roots.append(Path(__file__).resolve().parents[2] / "assets" / "iris" / "models")
    env_local = os.environ.get("LOCALAPPDATA", "").strip()
    if env_local:
        roots.append(Path(env_local) / "IRIS" / "models")
    else:
        roots.append(Path.home() / ".iris" / "models")
    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[Path] = []
    for r in roots:
        key = str(r.resolve()) if r.exists() else str(r)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def _is_valid_vosk_dir(path: Path) -> bool:
    return path.is_dir() and ((path / "am").is_dir() or (path / "conf").is_dir())


class OfflineSTTManager:
    """Loads, caches, and downloads lightweight offline Vosk models."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.download_dir = self.data_dir / "models"
        self._lock = threading.RLock()
        self._models: dict[str, Any] = {}
        self._vosk_available = self._check_vosk()

    @staticmethod
    def _check_vosk() -> bool:
        try:
            import vosk

            vosk.SetLogLevel(-1)
            return True
        except Exception:
            return False

    @property
    def available(self) -> bool:
        return self._vosk_available

    def find_model_path(self, key: str) -> Path | None:
        meta = MODEL_CATALOG.get(key)
        if not meta:
            return None
        folder = meta["name"]
        for root in _model_search_roots(self.data_dir):
            cand = root / folder
            if _is_valid_vosk_dir(cand):
                return cand
        return None

    def model_status(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for key, meta in MODEL_CATALOG.items():
            p = self.find_model_path(key)
            out.append({
                "key": key,
                "label": meta["label"],
                "lang": meta["lang"],
                "size_mb": meta["size_mb"],
                "installed": p is not None,
                "path": str(p) if p else "",
                "loaded": key in self._models,
            })
        return out

    def preferred_wake_key(self) -> str | None:
        for k in ("en-in", "en-us"):
            if self.find_model_path(k) is not None:
                return k
        return None

    def key_for_language(self, language: str) -> str | None:
        low = (language or "auto").lower()
        if low.startswith("te") and self.find_model_path("te"):
            return "te"
        if low.startswith("hi") and self.find_model_path("hi"):
            return "hi"
        if low.startswith("en-us") and self.find_model_path("en-us"):
            return "en-us"
        return self.preferred_wake_key()

    def load_model(self, key: str) -> Any | None:
        if not self._vosk_available:
            return None
        with self._lock:
            if key in self._models:
                return self._models[key]
            path = self.find_model_path(key)
            if path is None:
                return None
            import vosk

            vosk.SetLogLevel(-1)
            model = vosk.Model(str(path))
            self._models[key] = model
            return model

    def download_model(self, key: str) -> dict[str, Any]:
        if key not in MODEL_CATALOG:
            return {"ok": False, "error": f"Unknown model '{key}'"}
        existing = self.find_model_path(key)
        if existing:
            return {"ok": True, "key": key, "path": str(existing), "already_installed": True}
        meta = MODEL_CATALOG[key]
        self.download_dir.mkdir(parents=True, exist_ok=True)
        zip_path = self.download_dir / f"{meta['name']}.zip"
        try:
            with httpx.stream("GET", meta["url"], follow_redirects=True, timeout=180.0) as resp:
                resp.raise_for_status()
                with zip_path.open("wb") as fh:
                    for chunk in resp.iter_bytes(131072):
                        fh.write(chunk)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(self.download_dir)
            zip_path.unlink(missing_ok=True)
            path = self.find_model_path(key)
            if path is None:
                return {"ok": False, "error": "Model extracted, but expected folder layout was not found."}
            return {"ok": True, "key": key, "path": str(path), "installed": True}
        except Exception as exc:
            zip_path.unlink(missing_ok=True)
            return {"ok": False, "error": str(exc)[:240]}

    def create_stream_recognizer(self, sample_rate: int = 16000, *, key: str | None = None, grammar: bool = False) -> Any | None:
        chosen = key or self.preferred_wake_key()
        if not chosen:
            return None
        model = self.load_model(chosen)
        if model is None:
            return None
        import vosk

        if grammar:
            rec = vosk.KaldiRecognizer(model, sample_rate, json.dumps(WAKE_WORDS_GRAMMAR))
        else:
            rec = vosk.KaldiRecognizer(model, sample_rate)
        rec.SetWords(False)
        return rec

    def transcribe_pcm16(self, pcm: bytes, *, sample_rate: int = 16000, language: str = "auto") -> dict[str, Any]:
        """Run offline Vosk STT on a complete mono PCM16 utterance."""
        if not pcm:
            return {"ok": False, "text": "", "engine": "vosk-offline", "error": "Empty audio buffer"}
        key = self.key_for_language(language)
        if not key:
            return {"ok": False, "text": "", "engine": "vosk-offline", "error": "No offline Vosk model installed"}
        rec = self.create_stream_recognizer(sample_rate=sample_rate, key=key, grammar=False)
        if rec is None:
            return {"ok": False, "text": "", "engine": "vosk-offline", "error": "Vosk model failed to load"}
        chunk_size = 4000
        for i in range(0, len(pcm), chunk_size):
            rec.AcceptWaveform(pcm[i : i + chunk_size])
        try:
            final = json.loads(rec.FinalResult())
            text = str(final.get("text", "")).strip()
            return {"ok": bool(text), "text": text, "engine": f"vosk-offline:{key}", "lang": MODEL_CATALOG[key]["lang"]}
        except Exception as exc:
            return {"ok": False, "text": "", "engine": "vosk-offline", "error": str(exc)[:180]}


def extract_wake_command(text: str) -> tuple[bool, str]:
    """Return (matched, trailing_command) for offline wake-word transcription."""
    clean = " ".join((text or "").strip().split())
    if not clean:
        return False, ""
    m = WAKE_REGEX.search(clean)
    if m:
        trailing = clean[m.end():].strip(" ,.!?:;")
        return True, trailing
    # Handle clipped leading "hey" (common in real mic audio) e.g. "iris open youtube" / "irish check battery"
    m_lead = re.match(r"^(?:iris|irish|eyris|airis|ires)\b\s*(.*)$", clean, re.I)
    if m_lead:
        return True, m_lead.group(1).strip(" ,.!?:;")
    return False, clean
