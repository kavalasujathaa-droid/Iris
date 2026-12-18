"""Native Python multilingual voice subsystem for IRIS.

Replaces browser Web Speech API completely (no Edge/WebView2 'network' error):
- Native `sounddevice` 16 kHz mono PCM16 microphone capture with auto-recovery
- Adaptive noise-gate VAD & real 24-bin waveform streaming (~15 Hz)
- Lightweight offline Vosk streaming wake-word detection ("Hey IRIS")
- Multilingual STT: Google Gemini multimodal audio (EN / TE / HI / code-switching)
  with automatic offline Vosk fallback (en-in, hi, te)
- Natural female neural TTS (`edge-tts`: Neerja, Aria, Shruti, Swara) with
  offline Windows SAPI5 (`Microsoft Zira Desktop`) fallback & instant interruption
"""

from __future__ import annotations

import asyncio
import base64
import collections
import json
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
from .stt import OfflineSTTManager, extract_wake_command, pcm16_to_wav_bytes

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SAMPLE_RATE = 16000
BLOCK_FRAMES = 1024  # 64 ms @ 16 kHz

# Wake-word fuzzy patterns (English, Telugu, Hindi)
WAKE_PATTERNS = [
    re.compile(r"\b(?:hey|hi|ok|okay|yo|hello|a)\s+(?:iris|irish|eyris|airis|ires|i\s*ris|high\s*risk|high\s*res|hi\s*res|eye\s*ris|i\s*res)\b", re.I),
    re.compile(r"(?:హే|హాయ్|ఓకే)\s*ఐరిస్"),
    re.compile(r"(?:हे|हाय|ओके)\s*आयरिस"),
]

_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def detect_language(text: str, preferred: str = "auto") -> str:
    if preferred and preferred != "auto":
        return preferred
    if _TELUGU_RE.search(text):
        return "te-IN"
    if _DEVANAGARI_RE.search(text):
        return "hi-IN"
    return "en-IN"


def select_voice_for_language(text: str, settings_voice: str, preferred_lang: str = "auto") -> str:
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
    text = (transcript or "").strip()
    if not text:
        return False, ""
    for pat in WAKE_PATTERNS:
        m = pat.search(text)
        if m:
            trailing = text[m.end():].strip(" ,.!?:;")
            return True, trailing
    return False, text


def list_audio_devices() -> dict[str, Any]:
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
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


def _compute_rms_and_bins(pcm16_bytes: bytes, num_bins: int = 24) -> tuple[float, list[float]]:
    count = len(pcm16_bytes) // 2
    if count < 2:
        return 0.0, [0.0] * num_bins
    samples = struct.unpack(f"<{count}h", pcm16_bytes[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    rms = math.sqrt(mean_sq) / 32768.0
    step = max(1, count // num_bins)
    bins: list[float] = []
    for i in range(num_bins):
        seg = samples[i * step : (i + 1) * step]
        if not seg:
            bins.append(0.0)
        else:
            peak = max(abs(x) for x in seg) / 32768.0
            bins.append(round(min(1.0, peak * 5.0), 3))
    return rms, bins


class VoiceEngine:
    """Unified native Python microphone, offline wake-word, multilingual STT, and female TTS."""

    def __init__(
        self,
        settings: SettingsStore,
        on_event: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        data_dir: Path | None = None,
        gemini_client: Any | None = None,
        on_command: Callable[[str, str], Awaitable[None]] | None = None,
    ):
        self.settings = settings
        self.on_event = on_event
        self.gemini_client = gemini_client
        self.on_command = on_command
        self.stt = OfflineSTTManager(data_dir or Path.home() / ".iris")

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop_flag = threading.Event()
        self._audio_queue: collections.deque[bytes] = collections.deque(maxlen=400)
        self._queue_cond = threading.Condition()

        # Runtime state exposed via get_status()
        self.mic_running = False
        self.wake_word_active = False
        self.capture_mode: str = "idle"  # idle | wake_standby | capture_command
        self.current_device: str = ""
        self.last_error: str = ""
        self.recovering: bool = False
        self.is_speaking: bool = False
        self.speaking_until: float = 0.0
        self.last_level: float = 0.0
        self._last_wake_ts: float = 0.0

        # Command capture state
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=10)  # ~0.64 s
        self._utterance_buf = bytearray()
        self._speech_started = False
        self._speech_start_ts = 0.0
        self._last_speech_ts = 0.0
        self._capture_deadline = 0.0

        # TTS cancellation
        self._stop_tts_event = asyncio.Event()
        self._active_tts_proc: subprocess.Popen | None = None

    @property
    def is_listening(self) -> bool:
        return self.mic_running and self.capture_mode == "capture_command"

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def attach_handlers(self, *, gemini_client: Any = None, on_command: Callable[[str, str], Awaitable[None]] | None = None) -> None:
        if gemini_client is not None:
            self.gemini_client = gemini_client
        if on_command is not None:
            self.on_command = on_command

    def _emit_sync(self, payload: dict[str, Any]) -> None:
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.on_event(payload), self._loop)

    def _emit_status_sync(self) -> None:
        self._emit_sync({"type": "voice_status", **self.get_status()})

    def get_status(self) -> dict[str, Any]:
        wake_key = self.stt.preferred_wake_key()
        has_gemini = bool(self.gemini_client and self.gemini_client.vault.get("gemini"))
        stt_backend = "gemini+vosk" if (has_gemini and wake_key) else ("gemini" if has_gemini else (f"vosk:{wake_key}" if wake_key else "none"))
        return {
            "mic_running": self.mic_running,
            "wake_word_active": self.wake_word_active and self.mic_running and not self.settings.data.mic_muted,
            "wake_engine": f"vosk-offline:{wake_key}" if (self.stt.available and wake_key) else "unavailable",
            "stt_backend": stt_backend,
            "model_ready": wake_key is not None,
            "models": self.stt.model_status(),
            "muted": bool(self.settings.data.mic_muted),
            "device": self.current_device,
            "mode": self.capture_mode,
            "recovering": self.recovering,
            "speaking": self.is_speaking,
            "error": self.last_error,
        }

    # ------------------------------------------------------------ Start / Stop
    def start_service(self, *, wake_mode: bool = False, capture_now: bool = False) -> bool:
        """Ensure the single native Python mic worker is running."""
        if self.settings.data.mic_muted:
            self.last_error = "Microphone is muted."
            self._emit_status_sync()
            return False
        if wake_mode:
            self.wake_word_active = True
        if capture_now:
            self._enter_command_capture(timeout_s=12.0)
        elif self.wake_word_active and self.capture_mode == "idle":
            self.capture_mode = "wake_standby"

        if self._thread and self._thread.is_alive():
            self._emit_status_sync()
            return True

        self._stop_flag.clear()
        self._thread = threading.Thread(target=self._run_audio_worker, name="iris-native-voice", daemon=True)
        self._thread.start()
        return True

    def start_mic_monitor(self) -> bool:
        """Compatibility alias for server callers."""
        return self.start_service(wake_mode=bool(self.settings.data.wake_word_enabled), capture_now=False)

    def start_command_listen(self, timeout_s: float = 12.0) -> bool:
        """Start listening immediately for one spoken command (Push-to-Talk)."""
        if self.settings.data.mic_muted:
            self.last_error = "Microphone is muted."
            self._emit_status_sync()
            return False
        self._enter_command_capture(timeout_s=timeout_s)
        return self.start_service(wake_mode=bool(self.settings.data.wake_word_enabled), capture_now=False)

    def stop_command_listen(self) -> None:
        if self.capture_mode == "capture_command":
            if self._speech_started and len(self._utterance_buf) > SAMPLE_RATE // 2:
                pcm = bytes(self._utterance_buf)
                self._reset_capture_buf()
                self._schedule_transcription(pcm, source="voice")
            else:
                self._reset_capture_buf()
                self.capture_mode = "wake_standby" if self.wake_word_active else "idle"
                self._emit_status_sync()
        if not self.wake_word_active:
            self.stop_mic_monitor()

    def set_wake_word_enabled(self, enabled: bool) -> dict[str, Any]:
        self.wake_word_active = bool(enabled)
        if enabled and not self.settings.data.mic_muted:
            if self.capture_mode == "idle":
                self.capture_mode = "wake_standby"
            self.start_service(wake_mode=True, capture_now=False)
        else:
            if self.capture_mode == "wake_standby":
                self.capture_mode = "idle"
            if self.capture_mode == "idle":
                self.stop_mic_monitor()
        self._emit_status_sync()
        return self.get_status()

    def stop_mic_monitor(self) -> None:
        self._stop_flag.set()
        self.capture_mode = "idle"
        self.mic_running = False
        self.last_level = 0.0
        with self._queue_cond:
            self._queue_cond.notify_all()
        self._emit_status_sync()

    def _enter_command_capture(self, timeout_s: float = 12.0) -> None:
        self.capture_mode = "capture_command"
        self._utterance_buf = bytearray()
        for pre in list(self._preroll):
            self._utterance_buf.extend(pre)
        self._speech_started = False
        self._speech_start_ts = 0.0
        self._last_speech_ts = time.monotonic()
        self._capture_deadline = time.monotonic() + timeout_s
        self._emit_sync({"type": "state", "state": "listening", "status_text": "Listening for command..."})
        self._emit_status_sync()

    def _reset_capture_buf(self) -> None:
        self._utterance_buf = bytearray()
        self._speech_started = False
        self._speech_start_ts = 0.0

    # ------------------------------------------------------------ Main Worker
    def _run_audio_worker(self) -> None:
        backoff = 1.0
        while not self._stop_flag.is_set():
            if self.settings.data.mic_muted:
                break
            try:
                import sounddevice as sd

                dev_idx = None
                cfg_dev = self.settings.data.mic_device.strip()
                if cfg_dev.isdigit():
                    dev_idx = int(cfg_dev)
                dev_info = sd.query_devices(dev_idx, kind="input")
                self.current_device = str(dev_info.get("name", "Default Microphone"))

                # Open mic stream immediately so waveform & VAD respond without waiting for model load
                wake_rec = None
                noise_floor = 0.004
                last_emit = 0.0
                model_load_attempted = False

                with self._queue_cond:
                    self._audio_queue.clear()

                def callback(indata, frames, time_info, status):
                    if self._stop_flag.is_set():
                        return
                    raw = bytes(indata)
                    with self._queue_cond:
                        self._audio_queue.append(raw)
                        self._queue_cond.notify()

                with sd.RawInputStream(
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=BLOCK_FRAMES,
                    device=dev_idx,
                    callback=callback,
                ):
                    self.mic_running = True
                    self.recovering = False
                    self.last_error = ""
                    backoff = 1.0
                    if self.wake_word_active and self.capture_mode == "idle":
                        self.capture_mode = "wake_standby"
                    self._emit_status_sync()

                    while not self._stop_flag.is_set() and not self.settings.data.mic_muted:
                        with self._queue_cond:
                            if not self._audio_queue:
                                self._queue_cond.wait(timeout=0.15)
                            chunks = list(self._audio_queue)
                            self._audio_queue.clear()

                        # Lazy-load offline Vosk recognizer after mic stream is already live
                        if self.wake_word_active and wake_rec is None and not model_load_attempted and self.stt.available:
                            model_load_attempted = True
                            wake_rec = self.stt.create_stream_recognizer(sample_rate=SAMPLE_RATE, grammar=False)
                            self._emit_status_sync()

                        for chunk in chunks:
                            self._preroll.append(chunk)
                            rms, bins = _compute_rms_and_bins(chunk, 24)
                            if self.settings.data.noise_gate_enabled:
                                noise_floor = noise_floor * 0.96 + min(rms, max(0.01, noise_floor * 2.5)) * 0.04
                                effective = max(0.0, rms - noise_floor * 0.75)
                            else:
                                effective = rms
                            level = min(1.0, effective * 12.0)
                            self.last_level = level
                            speech = effective >= self.settings.data.vad_sensitivity

                            now = time.monotonic()
                            if now - last_emit >= 0.065:
                                last_emit = now
                                self._emit_sync({
                                    "type": "audio_level",
                                    "level": round(level, 3),
                                    "bins": bins,
                                    "speech": speech,
                                    "muted": bool(self.settings.data.mic_muted),
                                    "mode": self.capture_mode,
                                })

                            self._process_chunk(chunk, speech, now, wake_rec)

                        # Check command capture timeout even during silence
                        if self.capture_mode == "capture_command" and time.monotonic() >= self._capture_deadline:
                            self._finalize_command_capture(force=True)

            except Exception as exc:
                self.mic_running = False
                self.recovering = True
                self.last_error = f"Microphone recovery in {backoff:.0f}s: {str(exc)[:140]}"
                self._emit_status_sync()
                # Wait with backoff, waking early if stop is requested
                if self._stop_flag.wait(timeout=backoff):
                    break
                backoff = min(15.0, backoff * 2.0)

        self.mic_running = False
        self.recovering = False
        self._emit_status_sync()

    def _process_chunk(self, chunk: bytes, speech: bool, now: float, wake_rec: Any | None) -> None:
        # Echo suppression while IRIS TTS is actively playing (+ tail)
        if self.is_speaking or now < self.speaking_until:
            return

        if self.capture_mode == "capture_command":
            self._utterance_buf.extend(chunk)
            if speech:
                if not self._speech_started:
                    self._speech_started = True
                    self._speech_start_ts = now
                self._last_speech_ts = now
            else:
                if self._speech_started and (now - self._last_speech_ts >= 0.95):
                    self._finalize_command_capture(force=False)
                elif now >= self._capture_deadline:
                    self._finalize_command_capture(force=True)
            # Hard cap 12s of audio
            if len(self._utterance_buf) >= SAMPLE_RATE * 2 * 12:
                self._finalize_command_capture(force=True)
            return

        # Wake-word fuzzy patterns check
        if self.capture_mode == "wake_standby" and wake_rec is not None:
            # Cooldown so one phrase cannot double-trigger
            if now - self._last_wake_ts < 2.0:
                return
            accepted = wake_rec.AcceptWaveform(chunk)
            try:
                if accepted:
                    res = json.loads(wake_rec.Result())
                    text = str(res.get("text", "")).strip()
                    if text:
                        matched, trailing = extract_wake_command(text)
                        if matched:
                            self._on_wake_triggered(trailing, wake_rec)
                else:
                    # Only inspect partials when there's recent speech energy
                    part = json.loads(wake_rec.PartialResult())
                    ptext = str(part.get("partial", "")).strip()
                    if ptext:
                        matched, trailing = extract_wake_command(ptext)
                        if matched and not trailing:
                            # Wait slightly on trailing command; trigger capture immediately
                            self._on_wake_triggered("", wake_rec)
            except Exception:
                pass

    def _on_wake_triggered(self, trailing: str, wake_rec: Any | None) -> None:
        self._last_wake_ts = time.monotonic()
        if wake_rec is not None:
            try:
                wake_rec.Reset()
            except Exception:
                pass
        self._emit_sync({
            "type": "wake_detected",
            "phrase": self.settings.data.wake_word_phrase,
            "trailing": trailing,
        })
        if trailing and len(trailing.split()) >= 2:
            # Spoken in one breath: e.g. "Hey IRIS check battery status"
            self.capture_mode = "wake_standby" if self.wake_word_active else "idle"
            self._emit_sync({"type": "transcript", "text": trailing, "engine": "vosk-offline", "final": True})
            self._schedule_command(trailing, source="voice")
        else:
            # Spoken wake phrase alone: prompt user and open command capture window
            self._enter_command_capture(timeout_s=9.0)

    def _finalize_command_capture(self, *, force: bool) -> None:
        pcm = bytes(self._utterance_buf)
        had_speech = self._speech_started
        self._reset_capture_buf()
        self.capture_mode = "wake_standby" if self.wake_word_active else "idle"
        self._emit_status_sync()

        # Require at least ~0.35s of captured audio when speech was detected
        if (had_speech or force) and len(pcm) >= SAMPLE_RATE // 3 and had_speech:
            self._schedule_transcription(pcm, source="voice")
        else:
            self._emit_sync({"type": "state", "state": "idle", "status_text": "Ready"})

    def _schedule_transcription(self, pcm: bytes, *, source: str = "voice") -> None:
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.process_audio_utterance(pcm, source=source), self._loop)

    def _schedule_command(self, text: str, *, source: str = "voice") -> None:
        if self._loop and not self._loop.is_closed() and self.on_command is not None:
            asyncio.run_coroutine_threadsafe(self.on_command(text, source), self._loop)

    # ------------------------------------------------- Multilingual STT Engine
    async def transcribe_pcm16(self, pcm: bytes, *, language: str | None = None) -> dict[str, Any]:
        """Transcribe raw 16 kHz mono PCM16 using Gemini Audio (EN/TE/HI) with Vosk offline fallback."""
        lang = language or self.settings.data.language or "auto"
        wav_bytes = pcm16_to_wav_bytes(pcm, SAMPLE_RATE)

        # 1) Primary: Google Gemini multimodal audio (accurate English, Telugu, Hindi, code-switching)
        if self.gemini_client and self.gemini_client.vault.get("gemini"):
            gem_res = await self.gemini_client.transcribe_audio(
                wav_bytes,
                model=self.settings.data.gemini_model,
                language=lang,
            )
            if gem_res.get("ok") and gem_res.get("text"):
                return gem_res

        # 2) Offline fallback: Vosk (zero internet required, zero browser Web Speech error!)
        return await asyncio.to_thread(
            self.stt.transcribe_pcm16,
            pcm,
            sample_rate=SAMPLE_RATE,
            language=lang,
        )

    async def process_audio_utterance(self, pcm: bytes, *, source: str = "voice") -> dict[str, Any]:
        """Transcribe an utterance and dispatch to the IRIS command pipeline."""
        await self.on_event({"type": "state", "state": "processing", "status_text": "Transcribing speech..."})
        res = await self.transcribe_pcm16(pcm)
        text = str(res.get("text", "")).strip()
        if not res.get("ok") or not text:
            err = res.get("error") or "Did not catch that clearly."
            await self.on_event({"type": "voice_notice", "message": err})
            await self.on_event({"type": "state", "state": "idle", "status_text": "Ready"})
            return {"ok": False, "error": err}

        # Strip optional wake word prefix if included
        matched, trailing = extract_wake_command(text)
        clean = trailing if (matched and trailing) else text
        await self.on_event({
            "type": "transcript",
            "text": clean,
            "raw_text": text,
            "engine": res.get("engine", "native"),
            "final": True,
        })
        if self.on_command is not None:
            await self.on_command(clean, source)
        return {"ok": True, "text": clean, "engine": res.get("engine")}

    def feed_pcm_for_test(self, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> dict[str, Any]:
        """Directly process a complete PCM16 buffer through offline wake-word & STT (for testing)."""
        res = self.stt.transcribe_pcm16(pcm, sample_rate=sample_rate, language=self.settings.data.language)
        matched, trailing = extract_wake_command(res.get("text", ""))
        return {**res, "wake_matched": matched, "trailing": trailing}

    # ------------------------------------------------- Natural Female TTS
    async def synthesize_to_base64(self, text: str, voice_override: str | None = None) -> dict[str, Any]:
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
                pass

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

    def mark_speaking_end(self) -> None:
        self.is_speaking = False
        self.speaking_until = time.monotonic() + 0.35

    def stop_speaking(self) -> None:
        self._stop_tts_event.set()
        self.is_speaking = False
        self.speaking_until = 0.0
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
        s = re.sub(r"```[\s\S]*?```", " ", text)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        s = re.sub(r"https?://\S+", "link", s)
        s = re.sub(r"[*_#~>|]", " ", s)
        s = " ".join(s.split())
        return s[:1200]
