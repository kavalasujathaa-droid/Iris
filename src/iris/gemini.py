"""First-class Google Gemini AI provider for IRIS.

Uses Google AI Studio REST API directly over `httpx` (already pinned):
- Live API key validation (`GET /v1beta/models`)
- Available model discovery
- Streaming SSE chat responses (`streamGenerateContent?alt=sse`)
- Function/tool calling support for verified Windows automation
- Exponential backoff for HTTP 429 rate limits and transient errors
- Strict redaction so API keys never leak into error text or logs
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from .config import GEMINI_MODELS
from .vault import CredentialVault

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

# Function declarations exposed to Gemini when tools are enabled.
IRIS_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "open_application",
        "description": "Open an installed Windows application by name (e.g., chrome, notepad, calculator, vscode, spotify, explorer, whatsapp, settings, task manager).",
        "parameters": {
            "type": "OBJECT",
            "properties": {"app_name": {"type": "STRING", "description": "Name of the Windows application to open"}},
            "required": ["app_name"],
        },
    },
    {
        "name": "close_application",
        "description": "Safely close a running Windows application by name. Requires confirmation for sensitive apps.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"app_name": {"type": "STRING", "description": "Process or application name to close"}},
            "required": ["app_name"],
        },
    },
    {
        "name": "open_website",
        "description": "Open a URL, YouTube, WhatsApp Web, or perform a web search in the default browser.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target": {"type": "STRING", "description": "URL or site name like youtube, whatsapp, github"},
                "query": {"type": "STRING", "description": "Optional search query (e.g. YouTube or Google search)"},
            },
            "required": ["target"],
        },
    },
    {
        "name": "search_files",
        "description": "Search for files inside safe user directories (Desktop, Documents, Downloads, Pictures).",
        "parameters": {
            "type": "OBJECT",
            "properties": {"query": {"type": "STRING", "description": "Filename or keyword to search for"}},
            "required": ["query"],
        },
    },
    {
        "name": "set_volume",
        "description": "Adjust or mute Windows system volume.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "One of: up, down, mute, set"},
                "level": {"type": "INTEGER", "description": "Target volume percentage 0-100 when action is set"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "set_brightness",
        "description": "Set laptop display brightness percentage (0-100) via WMI if supported by hardware.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"level": {"type": "INTEGER", "description": "Brightness percentage 0-100"}},
            "required": ["level"],
        },
    },
    {
        "name": "media_control",
        "description": "Control media playback (play_pause, next, previous, stop).",
        "parameters": {
            "type": "OBJECT",
            "properties": {"action": {"type": "STRING", "description": "play_pause, next, previous, or stop"}},
            "required": ["action"],
        },
    },
    {
        "name": "get_system_status",
        "description": "Get real-time CPU, RAM, GPU, battery, storage, or network status of this Windows laptop.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"metric": {"type": "STRING", "description": "all, cpu, ram, gpu, battery, storage, or network"}},
        },
    },
    {
        "name": "create_reminder",
        "description": "Create a reminder or alarm for the user.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING", "description": "Reminder description"},
                "minutes_from_now": {"type": "NUMBER", "description": "Minutes until reminder triggers"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "create_note",
        "description": "Save a quick note or to-do item for the user.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING", "description": "Note or to-do title"},
                "content": {"type": "STRING", "description": "Optional note details"},
                "kind": {"type": "STRING", "description": "note or todo"},
            },
            "required": ["title"],
        },
    },
]


class GeminiError(RuntimeError):
    """Sanitized Gemini API error safe to display to users."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class GeminiClient:
    """Async Google Gemini client with key validation, streaming, and tools."""

    def __init__(self, vault: CredentialVault, base_url: str = GEMINI_BASE_URL):
        self.vault = vault
        self.base_url = base_url.rstrip("/")

    def _api_key(self, override: str | None = None) -> str:
        key = (override or self.vault.get("gemini") or "").strip()
        if not key:
            raise GeminiError("No Google Gemini API key configured. Add your key in AI Provider settings.")
        return key

    def _sanitize(self, text: str) -> str:
        return self.vault.redact_text(text)[:400]

    async def validate_key(self, api_key: str | None = None) -> dict[str, Any]:
        """Validate Gemini API key and return live connectivity diagnostics + models."""
        start = time.perf_counter()
        try:
            key = self._api_key(api_key)
        except GeminiError as exc:
            return {"ok": False, "error": str(exc), "latency_ms": 0, "models": []}

        url = f"{self.base_url}/models"
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(url, headers={"x-goog-api-key": key})
            latency = round((time.perf_counter() - start) * 1000, 1)
            if resp.status_code == 200:
                data = resp.json()
                models: list[dict[str, str]] = []
                for item in data.get("models", []):
                    methods = item.get("supportedGenerationMethods") or []
                    if "generateContent" in methods:
                        mid = str(item.get("name", "")).removeprefix("models/")
                        if "gemini" in mid and "embedding" not in mid and "imagen" not in mid:
                            models.append({
                                "id": mid,
                                "label": str(item.get("displayName") or mid),
                            })
                # Keep recommended models first
                preferred_ids = [m["id"] for m in GEMINI_MODELS]
                models.sort(key=lambda m: (preferred_ids.index(m["id"]) if m["id"] in preferred_ids else 999, m["id"]))
                return {
                    "ok": True,
                    "status_code": 200,
                    "latency_ms": latency,
                    "model_count": len(models),
                    "models": models[:30],
                    "message": f"Connected to Google Gemini API ({latency} ms, {len(models)} models available).",
                }
            if resp.status_code in (400, 401, 403):
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "latency_ms": latency,
                    "models": [],
                    "error": "API key rejected by Google AI Studio. Please double-check the key and API restrictions.",
                }
            if resp.status_code == 429:
                return {
                    "ok": False,
                    "status_code": 429,
                    "latency_ms": latency,
                    "models": [],
                    "error": "Rate limit or quota exceeded (HTTP 429). Retry shortly or check AI Studio quota.",
                }
            return {
                "ok": False,
                "status_code": resp.status_code,
                "latency_ms": latency,
                "models": [],
                "error": f"HTTP {resp.status_code}: {self._sanitize(resp.text)}",
            }
        except httpx.TimeoutException:
            return {"ok": False, "error": "Timed out connecting to Google Gemini API.", "latency_ms": round((time.perf_counter() - start) * 1000, 1), "models": []}
        except httpx.HTTPError as exc:
            return {"ok": False, "error": f"Network error: {self._sanitize(str(exc))}", "latency_ms": round((time.perf_counter() - start) * 1000, 1), "models": []}

    def _build_contents(self, history: list[dict[str, str]], user_text: str | None = None) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        for msg in history:
            role = "model" if msg.get("role") == "assistant" else "user"
            text = str(msg.get("content", "")).strip()
            if text:
                contents.append({"role": role, "parts": [{"text": text}]})
        if user_text and user_text.strip():
            contents.append({"role": "user", "parts": [{"text": user_text.strip()}]})
        return contents

    async def stream_chat(
        self,
        *,
        model: str,
        system_prompt: str,
        history: list[dict[str, str]],
        user_text: str,
        temperature: float = 0.4,
        max_tokens: int = 1024,
        enable_tools: bool = True,
        tool_handler: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield normalized streaming events:
        - {"type": "delta", "text": "..."}
        - {"type": "tool_call", "name": "...", "args": {...}}
        - {"type": "tool_result", "name": "...", "result": {...}}
        - {"type": "done", "text": "...", "model": "...", "latency_ms": ...}
        """
        key = self._api_key()
        clean_model = model.removeprefix("models/").strip() or "gemini-2.5-flash"
        contents = self._build_contents(history, user_text)
        start = time.perf_counter()
        full_text = ""

        for _round in range(3):  # allow up to 2 tool-call roundtrips
            if cancel_event and cancel_event.is_set():
                yield {"type": "cancelled"}
                return

            payload: dict[str, Any] = {
                "contents": contents,
                "generationConfig": {
                    "temperature": temperature,
                    "maxOutputTokens": max_tokens,
                },
            }
            if system_prompt:
                payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
            if enable_tools and tool_handler is not None:
                payload["tools"] = [{"functionDeclarations": IRIS_TOOL_DECLARATIONS}]

            url = f"{self.base_url}/models/{clean_model}:streamGenerateContent?alt=sse"
            headers = {"x-goog-api-key": key, "content-type": "application/json"}

            tool_calls: list[dict[str, Any]] = []
            round_text = ""

            for attempt in range(3):
                if cancel_event and cancel_event.is_set():
                    yield {"type": "cancelled"}
                    return
                try:
                    async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0)) as client:
                        async with client.stream("POST", url, headers=headers, json=payload) as resp:
                            if resp.status_code == 429 and attempt < 2:
                                retry_after = min(5.0, float(resp.headers.get("retry-after", 1.5 * (attempt + 1))))
                                await asyncio.sleep(retry_after)
                                continue
                            if resp.status_code >= 400:
                                raw = (await resp.aread()).decode("utf-8", errors="replace")
                                msg = self._extract_error_message(resp.status_code, raw)
                                raise GeminiError(msg, resp.status_code)

                            async for line in resp.aiter_lines():
                                if cancel_event and cancel_event.is_set():
                                    yield {"type": "cancelled"}
                                    return
                                if not line.startswith("data:"):
                                    continue
                                raw_json = line[5:].strip()
                                if not raw_json or raw_json == "[DONE]":
                                    continue
                                try:
                                    chunk = json.loads(raw_json)
                                except ValueError:
                                    continue
                                for cand in chunk.get("candidates") or []:
                                    parts = (cand.get("content") or {}).get("parts") or []
                                    for part in parts:
                                        if "text" in part and part["text"]:
                                            delta = str(part["text"])
                                            round_text += delta
                                            full_text += delta
                                            yield {"type": "delta", "text": delta}
                                        elif "functionCall" in part:
                                            fc = part["functionCall"]
                                            tool_calls.append({
                                                "name": str(fc.get("name", "")),
                                                "args": dict(fc.get("args") or {}),
                                            })
                    break  # stream completed
                except GeminiError:
                    raise
                except (httpx.TimeoutException, httpx.ConnectError) as exc:
                    if attempt < 2:
                        await asyncio.sleep(0.8 * (attempt + 1))
                        continue
                    raise GeminiError(f"Connection issue with Gemini API: {self._sanitize(str(exc))}") from None
                except httpx.HTTPError as exc:
                    raise GeminiError(f"Gemini request failed: {self._sanitize(str(exc))}") from None

            if not tool_calls or tool_handler is None:
                break

            # Append model function calls to conversation context
            model_parts: list[dict[str, Any]] = []
            if round_text:
                model_parts.append({"text": round_text})
            for tc in tool_calls:
                model_parts.append({"functionCall": {"name": tc["name"], "args": tc["args"]}})
            contents.append({"role": "model", "parts": model_parts})

            # Execute tools via verified IRIS pipeline
            fn_parts: list[dict[str, Any]] = []
            for tc in tool_calls:
                yield {"type": "tool_call", "name": tc["name"], "args": tc["args"]}
                try:
                    result = await tool_handler(tc["name"], tc["args"])
                except Exception as exc:
                    result = {"ok": False, "error": self._sanitize(str(exc))}
                yield {"type": "tool_result", "name": tc["name"], "result": result}
                fn_parts.append({
                    "functionResponse": {
                        "name": tc["name"],
                        "response": {"result": result},
                    }
                })
            contents.append({"role": "user", "parts": fn_parts})

        latency = round((time.perf_counter() - start) * 1000, 1)
        yield {"type": "done", "text": full_text.strip(), "model": clean_model, "latency_ms": latency}

    async def transcribe_audio(
        self,
        wav_bytes: bytes,
        *,
        model: str = "gemini-2.5-flash",
        language: str = "auto",
    ) -> dict[str, Any]:
        """Transcribe spoken audio (English, Telugu, Hindi, code-switching) via Gemini."""
        if not wav_bytes:
            return {"ok": False, "text": "", "error": "Empty audio"}
        try:
            key = self._api_key()
        except GeminiError as exc:
            return {"ok": False, "text": "", "error": str(exc)}

        clean_model = model.removeprefix("models/").strip() or "gemini-2.5-flash"
        lang_hint = {
            "te-IN": "The speaker may speak Telugu (తెలుగు) or Telugu mixed with English. Write Telugu in Telugu script and English words naturally.",
            "hi-IN": "The speaker may speak Hindi (हिन्दी) or Hindi mixed with English. Write Hindi in Devanagari script and English words naturally.",
            "en-IN": "The speaker speaks Indian English (possibly mixing Telugu or Hindi words).",
            "en-US": "The speaker speaks English.",
        }.get(language, "Detect the language automatically among English, Telugu (తెలుగు), Hindi (हिन्दी), or mixed code-switching. Use the native script for Telugu/Hindi and Latin for English words.")

        prompt = (
            "Transcribe the user's speech exactly as spoken. Return ONLY the plain transcript "
            "with no quotes, no preamble, no notes. If there is only silence or noise, return empty text. "
            + lang_hint
        )
        payload = {
            "contents": [{
                "role": "user",
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": "audio/wav",
                            "data": base64.b64encode(wav_bytes).decode("ascii"),
                        }
                    },
                    {"text": prompt},
                ],
            }],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
        }
        url = f"{self.base_url}/models/{clean_model}:generateContent"
        headers = {"x-goog-api-key": key, "content-type": "application/json"}
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=18.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
            latency = round((time.perf_counter() - start) * 1000, 1)
            if resp.status_code >= 400:
                return {"ok": False, "text": "", "error": self._extract_error_message(resp.status_code, resp.text), "latency_ms": latency}
            data = resp.json()
            text_parts: list[str] = []
            for cand in data.get("candidates") or []:
                for part in (cand.get("content") or {}).get("parts") or []:
                    if part.get("text"):
                        text_parts.append(str(part["text"]))
            transcript = " ".join(" ".join(text_parts).split()).strip().strip('"')
            return {"ok": bool(transcript), "text": transcript, "engine": f"gemini:{clean_model}", "latency_ms": latency}
        except Exception as exc:
            return {"ok": False, "text": "", "error": self._sanitize(str(exc))}

    def _extract_error_message(self, status_code: int, raw: str) -> str:
        try:
            data = json.loads(raw)
            msg = data.get("error", {}).get("message") or raw
        except ValueError:
            msg = raw
        msg = self._sanitize(str(msg))
        if status_code == 400:
            return f"Gemini rejected the request (HTTP 400): {msg}"
        if status_code in (401, 403):
            return f"Gemini API key unauthorized or restricted (HTTP {status_code}). Check your key in AI Provider settings."
        if status_code == 404:
            return f"Selected Gemini model was not found (HTTP 404). Try gemini-2.5-flash or click Validate Key to refresh models."
        if status_code == 429:
            return "Gemini API rate limit or quota exceeded (HTTP 429). Please wait a moment and try again."
        return f"Gemini API error (HTTP {status_code}): {msg}"
