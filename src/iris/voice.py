"""Advanced multilingual voice subsystem for IRIS.

Supports:
- Real microphone & speaker device enumeration via `sounddevice`
- Local RMS voice activity detection (VAD) & live waveform levels
- Wake-word matching ("Hey IRIS") in English, Telugu, and Hindi
- Automatic script-based language detection (English / Telugu / Hindi)
- Natural female TTS via `edge-tts` (Neerja, Aria, Shruti, Swara) with
  automatic offline fallback to Windows SAPI5 (`Microsoft Zira Desktop`)
- Instant speech interruption when the user speaks or presses Stop
"""

from __future__ import annotations

import asyncio
import base64
import math
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from .config import DEFAULT_TTS_VOICES, SettingsStore

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Wake-word fuzzy patterns (English, Telugu, Hindi)
WAKE_PATTERNS = [
    re.compile(r"\b(?:hey|hi|ok|okay|yo|hello|a)\s+(?:iris|irish|eyris|airis|ires|i\s*ris)\b", re.I),
    re.compile(r"(?:హే|హాయ్|ఓకే)\s*ఐరిస్"),
    re.compile(r"(?:हे|हाय|ओके)\s*आयरिस"),
]

# Unicode script ranges for fast offline language detection
_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def detect_language(text: str, preferred: str = "auto") -> str:
    """Detect language code (`en-IN`, `te-IN`, `hi-IN`) from text."""
    if preferred and preferred != "auto":
        return preferred
    if _TELUGU_RE.search(text):
        return "te-IN"
    if _DEVANAGARI_RE.search(text):
        return "hi-IN"
    return "en-IN"


def select_voice_for_language(text: str, settings_voice: str, preferred_lang: str = "auto") -> str:
    """Pick the best natural female voice matching the reply language."""
    if settings_voice.startswith("sapi:"):
        return settings_voice
    lang = detect_language(text, preferred_lang)
    if lang.startswith("te"):
        return "te-IN-ShrutiNeural"
    if lang.startswith("hi"):
        return "hi-IN-SwaraNeural"
    if settings_voice in {v["id"] for v in DEFAULT_TTS_VOICES}:
        return settings_voice
    return "en-IN-NeerjaNeural"


def match_wake_word(transcript: str) -> tuple[bool, str]:
    """Check if transcript contains 'Hey IRIS' and return (matched, trailing_command)."""
    text = transcript.strip()
    if not text:
        return False, ""
    for pat in WAKE_PATTERNS:
        m = pat.search(text)
        if m:
            trailing = text[m.end():].strip(" ,.!?:;")
            return True, trailing
    return False, text


def list_audio_devices() -> dict[str, Any]:
    """List real audio input/output devices from `sounddevice`."""
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    default_in = None
    default_out = None
    try:
        import sounddevice as sd

        devs = sd.query_devices()
        def_pair = sd.default.device
        default_in = def_pair[0] if isinstance(def_pair, (list, tuple)) else None
        default_out = def_pair[1] if isinstance(def_pair, (list, tuple)) else None
        for idx, d in enumerate(devs):
            entry = {
                "index": idx,
                "name": str(d.get("name", f"Device {idx}")),
                "channels_in": int(d.get("max_input_channels", 0)),
                "channels_out": int(d.get("max_output_channels", 0)),
                "default_rate": int(d.get("default_samplerate", 44100)),
            }
            if entry["channels_in"] > 0:
                inputs.append({**entry, "is_default": idx == default_in})
            if entry["channels_out"] > 0:
                outputs.append({**entry, "is_default": idx == default_out})
        return {"ok": True, "inputs": inputs, "outputs": outputs, "voices": DEFAULT_TTS_VOICES}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200], "inputs": [], "outputs": [], "voices": DEFAULT_TTS_VOICES}


def _compute_rms(pcm16_bytes: bytes) -> float:
    if len(pcm16_bytes) < 2:
        return 0.0
    count = len(pcm16_bytes) // 2
    samples = struct.unpack(f"<{count}h", pcm16_bytes[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    return math.sqrt(mean_sq) / 32768.0


class VoiceEngine:
    """Manages local VAD monitoring and interruptible multilingual female TTS."""

    def __init__(
        self,
        settings: SettingsStore,
        on_event: Callable[[dict[str, Any]], Awaitable[None]],
    ):
        self.settings = settings
        self.on_event = on_event
        self._vad_running = False
        self._vad_thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_tts_proc: subprocess.Popen | None = None
        self._tts_lock = asyncio.Lock()
        self._stop_tts_event = asyncio.Event()
        self.is_speaking = False
        self.is_listening = False
        self.last_level = 0.0

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _emit_sync(self, payload: dict[str, Any]) -> None:
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.on_event(payload), self._loop)

    def start_mic_monitor(self) -> bool:
        """Start lightweight local RMS waveform / VAD monitor (no audio leaves device)."""
        if self._vad_running:
            return True
        if self.settings.data.mic_muted:
            return False
        self._vad_running = True
        self.is_listening = True

        def _worker() -> None:
            try:
                import sounddevice as sd

                dev_idx = None
                cfg_dev = self.settings.data.mic_device.strip()
                if cfg_dev.isdigit():
                    dev_idx = int(cfg_dev)

                last_emit = 0.0
                noise_floor = 0.004

                def callback(indata, frames, time_info, status):
                    nonlocal last_emit, noise_floor
                    if not self._vad_running or self.settings.data.mic_muted:
                        return
                    rms = _compute_rms(bytes(indata))
                    if self.settings.data.noise_gate_enabled:
                        noise_floor = noise_floor * 0.96 + min(rms, noise_floor * 2.5) * 0.04
                        effective = max(0.0, rms - noise_floor * 0.8)
                    else:
                        effective = rms
                    level = min(1.0, effective * 10.0)
                    self.last_level = level
                    speech = effective >= self.settings.data.vad_sensitivity
                    now = time.monotonic()
                    if now - last_emit >= 0.065:  # ~15 Hz to save CPU/GPU on Victus 15
                        last_emit = now
                        self._emit_sync({
                            "type": "audio_level",
                            "level": round(level, 3),
                            "speech": speech,
                            "muted": self.settings.data.mic_muted,
                        })

                with sd.RawInputStream(
                    samplerate=16000,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,
                    device=dev_idx,
                    callback=callback,
                ):
                    while self._vad_running:
                        time.sleep(0.1)
            except Exception as exc:
                self._emit_sync({"type": "voice_notice", "message": f"Microphone monitor unavailable: {str(exc)[:140]}"})
            finally:
                self._vad_running = False
                self.is_listening = False

        self._vad_thread = threading.Thread(target=_worker, name="iris-vad-monitor", daemon=True)
        self._vad_thread.start()
        return True

    def stop_mic_monitor(self) -> None:
        self._vad_running = False
        self.is_listening = False
        self.last_level = 0.0

    async def synthesize_to_base64(self, text: str, voice_override: str | None = None) -> dict[str, Any]:
        """Synthesize natural female speech to base64 MP3 (edge-tts) for instant browser playback."""
        cleaned = self._strip_for_speech(text)
        if not cleaned:
            return {"ok": False, "error": "Nothing to speak"}

        cfg = self.settings.data
        chosen = select_voice_for_language(cleaned, voice_override or cfg.tts_voice, cfg.language)

        if not chosen.startswith("sapi:"):
            try:
                import edge_tts

                comm = edge_tts.Communicate(
                    cleaned,
                    voice=chosen,
                    rate=cfg.tts_rate or "+0%",
                    pitch=cfg.tts_pitch or "+0Hz",
                )
                chunks: list[bytes] = []
                async for part in comm.stream():
                    if self._stop_tts_event.is_set():
                        return {"ok": False, "cancelled": True}
                    if part["type"] == "audio":
                        chunks.append(part["data"])
                if chunks:
                    audio_bytes = b"".join(chunks)
                    return {
                        "ok": True,
                        "engine": "edge-tts",
                        "voice": chosen,
                        "mime": "audio/mpeg",
                        "audio_b64": base64.b64encode(audio_bytes).decode("ascii"),
                    }
            except Exception:
                # Fall through cleanly to offline Windows SAPI5 female voice
                pass

        # Offline Windows SAPI5 fallback (returns WAV base64 for synchronized UI stop/interrupt)
        if sys.platform == "win32":
            return await asyncio.to_thread(self._sapi_to_wav_b64, cleaned)
        return {"ok": False, "error": "No TTS engine available offline on this platform."}

    def _sapi_to_wav_b64(self, text: str) -> dict[str, Any]:
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            escaped_text = text.replace("'", "''")
            escaped_path = str(tmp_path).replace("'", "''")
            ps = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$f = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Gender -eq 'Female' } | Select-Object -First 1; "
                "if ($f) { $s.SelectVoice($f.VoiceInfo.Name) }; "
                f"$s.SetOutputToWaveFile('{escaped_path}'); "
                f"$s.Speak('{escaped_text}'); "
                "$s.Dispose();"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=20,
                creationflags=_NO_WINDOW,
            )
            if res.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 100:
                audio_bytes = tmp_path.read_bytes()
                return {
                    "ok": True,
                    "engine": "windows-sapi",
                    "voice": "Microsoft Zira Desktop (offline)",
                    "mime": "audio/wav",
                    "audio_b64": base64.b64encode(audio_bytes).decode("ascii"),
                }
            return {"ok": False, "error": res.stderr.strip()[:200] or "SAPI synthesis failed"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}
        finally:
            if tmp_path and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def stop_speaking(self) -> None:
        self._stop_tts_event.set()
        self.is_speaking = False
        if self._active_tts_proc and self._active_tts_proc.poll() is None:
            try:
                self._active_tts_proc.terminate()
            except OSError:
                pass
        self._active_tts_proc = None

    def reset_tts_cancel(self) -> None:
        self._stop_tts_event.clear()

    @staticmethod
    def _strip_for_speech(text: str) -> str:
        # Remove markdown fences/symbols so TTS sounds natural
        s = re.sub(r"```[\s\S]*?```", " ", text)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        s = re.sub(r"https?://\S+", "link", s)
        s = re.sub(r"[*_#~>|]", " ", s)
        s = " ".join(s.split())
        return s[:1200]
