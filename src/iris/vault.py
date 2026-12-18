"""Secure credential vault for IRIS.

On Windows, secrets are encrypted per-user with DPAPI (`CryptProtectData` /
`CryptUnprotectData` via `crypt32.dll`) so API keys never sit in plaintext on
disk and cannot be decrypted by other Windows accounts or machines.

Keys are never returned in full over APIs, never written to logs, and always
registered with `freefall.redact` when loaded.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import sys
from pathlib import Path
from typing import Dict

try:
    from freefall.redact import redact, remember_env
except Exception:  # pragma: no cover - fallback if engine unavailable
    def redact(text: str) -> str:
        return text

    def remember_env(name: str) -> None:
        return None


_KEY_ENV_MAP: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _bytes_to_blob(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _blob_to_bytes(blob: _DATA_BLOB) -> bytes:
    if not blob.cbData or not blob.pbData:
        return b""
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob.pbData)


def dpapi_encrypt(plaintext: bytes) -> bytes:
    """Encrypt bytes using Windows DPAPI (current user scope)."""
    if sys.platform != "win32":
        return plaintext
    crypt32 = ctypes.windll.crypt32
    in_blob, _buf = _bytes_to_blob(plaintext)
    out_blob = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "IRIS Credential Vault",
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"DPAPI CryptProtectData failed (error {ctypes.GetLastError()})")
    return _blob_to_bytes(out_blob)


def dpapi_decrypt(ciphertext: bytes) -> bytes:
    """Decrypt bytes using Windows DPAPI (current user scope)."""
    if sys.platform != "win32":
        return ciphertext
    crypt32 = ctypes.windll.crypt32
    in_blob, _buf = _bytes_to_blob(ciphertext)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"DPAPI CryptUnprotectData failed (error {ctypes.GetLastError()})")
    return _blob_to_bytes(out_blob)


def mask_secret(value: str | None) -> str:
    """Return a non-sensitive masked preview of a secret."""
    if not value:
        return ""
    s = value.strip()
    if len(s) <= 8:
        return "•" * len(s)
    return f"{s[:4]}{'•' * 8}{s[-4:]}"


class CredentialVault:
    """Encrypted key-value store backed by Windows DPAPI."""

    def __init__(self, vault_path: Path):
        self.path = Path(vault_path)
        self._cache: dict[str, str] | None = None
        for env_name in _KEY_ENV_MAP.values():
            remember_env(env_name)

    @property
    def backend_name(self) -> str:
        return "Windows DPAPI (user-bound encryption)" if sys.platform == "win32" else "local owner-only file"

    def _load(self) -> dict[str, str]:
        if self._cache is not None:
            return self._cache
        if not self.path.exists():
            self._cache = {}
            return self._cache
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                self._cache = {}
                return self._cache
            if raw.get("scheme") == "dpapi-v1" and isinstance(raw.get("data"), str):
                blob = base64.b64decode(raw["data"])
                decrypted = dpapi_decrypt(blob).decode("utf-8")
                data = json.loads(decrypted)
                self._cache = {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}
                return self._cache
            if raw.get("scheme") == "plain-nonwin-v1" and sys.platform != "win32":
                data = raw.get("data", {})
                self._cache = {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}
                return self._cache
        except Exception:
            # Never print vault contents or raw exceptions containing secrets.
            self._cache = {}
            return self._cache
        self._cache = {}
        return self._cache

    def _save(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, separators=(",", ":")).encode("utf-8")
        if sys.platform == "win32":
            encrypted = dpapi_encrypt(payload)
            envelope = {"scheme": "dpapi-v1", "data": base64.b64encode(encrypted).decode("ascii")}
        else:
            envelope = {"scheme": "plain-nonwin-v1", "data": data}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(envelope), encoding="utf-8")
        if sys.platform != "win32":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        tmp.replace(self.path)
        self._cache = dict(data)

    def get(self, provider: str) -> str | None:
        """Look up a secret from the vault, falling back to environment variables."""
        name = provider.strip().lower()
        store = self._load()
        if store.get(name):
            return store[name]
        env_var = _KEY_ENV_MAP.get(name)
        if env_var:
            val = os.environ.get(env_var, "").strip()
            if val:
                return val
        if name == "gemini":
            for alt in ("IRIS_GEMINI_API_KEY", "GOOGLE_API_KEY"):
                val = os.environ.get(alt, "").strip()
                if val:
                    return val
        return None

    def set(self, provider: str, secret: str) -> None:
        name = provider.strip().lower()
        cleaned = secret.strip()
        if not cleaned:
            raise ValueError("API key cannot be empty")
        if len(cleaned) < 8 or any(c.isspace() for c in cleaned):
            raise ValueError("API key format looks invalid")
        store = dict(self._load())
        store[name] = cleaned
        self._save(store)
        env_var = _KEY_ENV_MAP.get(name)
        if env_var:
            remember_env(env_var)

    def delete(self, provider: str) -> bool:
        name = provider.strip().lower()
        store = dict(self._load())
        existed = name in store
        store.pop(name, None)
        self._save(store)
        return existed

    def status(self) -> Dict[str, dict]:
        """Safe, redacted status of all supported provider keys."""
        store = self._load()
        out: Dict[str, dict] = {}
        for name, env_var in _KEY_ENV_MAP.items():
            vault_val = store.get(name)
            env_val = os.environ.get(env_var, "").strip()
            if not env_val and name == "gemini":
                env_val = os.environ.get("IRIS_GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
            active = vault_val or env_val
            source = "vault" if vault_val else ("env" if env_val else "none")
            out[name] = {
                "configured": bool(active),
                "source": source,
                "preview": mask_secret(active),
                "env_var": env_var,
            }
        return out

    def redact_text(self, text: str) -> str:
        """Scrub both regex token shapes and exact stored vault secrets."""
        out = redact(str(text))
        for secret in self._load().values():
            if len(secret) >= 8 and secret in out:
                out = out.replace(secret, "[redacted]")
        return out
