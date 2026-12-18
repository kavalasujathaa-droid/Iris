"""Comprehensive unit and integration tests for IRIS custom subsystems."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from iris.automation import AutomationEngine
from iris.config import IrisSettings, SettingsStore, build_system_prompt
from iris.db import IrisDatabase
from iris.gemini import GeminiClient
from iris.permissions import PermissionManager
from iris.plugins import PluginManager
from iris.server import IrisRuntime, create_app
from iris.system_info import get_system_snapshot, probe_capabilities
from iris.vault import CredentialVault, dpapi_decrypt, dpapi_encrypt, mask_secret
from iris.voice import detect_language, match_wake_word, select_voice_for_language, VoiceEngine


# ---------------------------------------------------------------------- Vault
def test_vault_dpapi_roundtrip_and_redaction(tmp_path: Path):
    secret = "AIzaSyTESTFAKEKEY_DO_NOT_USE_1234567890"
    if sys.platform == "win32":
        enc = dpapi_encrypt(secret.encode("utf-8"))
        assert enc != secret.encode("utf-8")
        assert dpapi_decrypt(enc).decode("utf-8") == secret

    vault = CredentialVault(tmp_path / "vault.dat")
    vault.set("gemini", secret)
    # Never plaintext on Windows disk
    raw_file = (tmp_path / "vault.dat").read_text(encoding="utf-8")
    if sys.platform == "win32":
        assert secret not in raw_file
        assert "dpapi-v1" in raw_file

    assert vault.get("gemini") == secret
    status = vault.status()
    assert status["gemini"]["configured"] is True
    assert status["gemini"]["source"] == "vault"
    assert secret not in status["gemini"]["preview"]
    assert secret not in vault.redact_text(f"error with key {secret}")
    assert vault.delete("gemini") is True
    assert vault.get("gemini") is None or vault.status()["gemini"]["source"] == "env"


def test_vault_rejects_bad_keys(tmp_path: Path):
    vault = CredentialVault(tmp_path / "vault.dat")
    with pytest.raises(ValueError):
        vault.set("gemini", "")
    with pytest.raises(ValueError):
        vault.set("gemini", "short")
    with pytest.raises(ValueError):
        vault.set("gemini", "has spaces inside key")
    assert mask_secret("1234567890abcdef").startswith("1234")
    assert mask_secret("1234567890abcdef").endswith("cdef")


# --------------------------------------------------------------------- Config
def test_settings_safe_defaults(tmp_path: Path):
    store = SettingsStore(tmp_path / "settings.json")
    assert store.data.primary_provider == "gemini"
    assert store.data.screen_awareness_enabled is False
    assert store.data.wake_word_enabled is False
    assert store.data.startup_greeting_text == "Hello Devil, how are you?"
    updated = store.update({"gemini_temperature": 9.9, "gemini_max_tokens": 50})
    assert updated.gemini_temperature == 2.0
    assert updated.gemini_max_tokens == 128
    prompt = build_system_prompt(updated)
    assert "IRIS" in prompt


# ------------------------------------------------------------------- Database
def test_database_crud(tmp_path: Path):
    db = IrisDatabase(tmp_path / "iris.sqlite")
    try:
        conv = db.create_conversation("Test")
        db.add_message(conv["id"], "user", "Hello IRIS test")
        db.add_message(conv["id"], "assistant", "Hello Devil!")
        loaded = db.get_conversation(conv["id"])
        assert loaded is not None and len(loaded["messages"]) == 2
        assert db.list_conversations("Hello")[0]["id"] == conv["id"]
        assert db.rename_conversation(conv["id"], "Renamed") is True
        assert db.get_conversation(conv["id"])["title"] == "Renamed"

        rem = db.add_reminder("Drink water", due_at=time.time() - 5)
        assert len(db.due_reminders()) == 1
        db.update_reminder(rem["id"], triggered=True, completed=True)
        assert len(db.due_reminders()) == 0

        note = db.add_note("Buy GPU pad", "HP Victus", kind="todo")
        assert db.list_notes("todo")[0]["id"] == note["id"]
        db.update_note(note["id"], completed=True)
        assert db.list_notes("todo")[0]["completed"] is True

        db.add_notification("Test", "Body")
        assert len(db.list_notifications()) == 1
        db.mark_notifications_read()
        assert db.list_notifications()[0]["read"] is True
        db.clear_notifications()
        assert len(db.list_notifications()) == 0

        db.log_audit("test", "run", "ok", "detail")
        assert db.list_audit()[0]["action"] == "run"
        assert db.delete_conversation(conv["id"]) is True
    finally:
        db.close()


# ---------------------------------------------------------------------- Voice
def test_voice_multilingual_wake_and_tts_selection():
    from iris.stt import extract_wake_command, pcm16_to_wav_bytes

    assert match_wake_word("Hey IRIS open YouTube") == (True, "open YouTube")
    assert match_wake_word("hey iris") == (True, "")
    assert match_wake_word("హే ఐరిస్ యూట్యూబ్ తెరువు") == (True, "యూట్యూబ్ తెరువు")
    assert match_wake_word("हे आयरिस समय बताओ") == (True, "समय बताओ")
    assert match_wake_word("just a normal sentence")[0] is False

    # Real offline Vosk phonetic/clipped edge cases
    assert extract_wake_command("hey iris") == (True, "")
    assert extract_wake_command("irish check battery stats") == (True, "check battery stats")
    assert extract_wake_command("iris open youtube") == (True, "open youtube")
    assert extract_wake_command("random talking here")[0] is False
    wav = pcm16_to_wav_bytes(b"\x00\x00" * 160, 16000)
    assert wav[:4] == b"RIFF" and b"WAVE" in wav[:16]

    assert detect_language("Hello how are you") == "en-IN"
    assert detect_language("నమస్కారం ఎలా ఉన్నారు") == "te-IN"
    assert detect_language("नमस्ते कैसे हो") == "hi-IN"
    assert select_voice_for_language("నమస్కారం", "en-IN-NeerjaNeural") == "te-IN-ShrutiNeural"
    assert select_voice_for_language("नमस्ते", "en-IN-NeerjaNeural") == "hi-IN-SwaraNeural"
    assert select_voice_for_language("Hello", "sapi:Microsoft Zira Desktop") == "sapi:Microsoft Zira Desktop"
    assert VoiceEngine._strip_for_speech("Check `code` **bold** https://example.com") == "Check code bold link"


def test_voice_asr_normalization_and_api(tmp_path: Path):
    runtime = IrisRuntime(data_dir=tmp_path / "data", session_token="voice-tok-123456")
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        assert client.get("/api/voice/status").status_code == 401
        client.get("/")
        vs = client.get("/api/voice/status")
        assert vs.status_code == 200
        assert "wake_engine" in vs.json() and "models" in vs.json()
        models = client.get("/api/voice/models")
        assert models.status_code == 200
        assert any(m["key"] == "en-in" for m in models.json()["models"])

    # Verify spoken ASR tokens ("check c p u usage", "check battery stats") execute cleanly
    db = IrisDatabase(tmp_path / "asr.sqlite")
    try:
        auto = AutomationEngine(db, PermissionManager(db))
        r_cpu = asyncio.run(auto.quick_intent_match("check c p u usage"))
        assert r_cpu is not None and r_cpu["ok"] is True
        r_bat = asyncio.run(auto.quick_intent_match("check battery stats"))
        assert r_bat is not None and r_bat["ok"] is True
    finally:
        db.close()


# ---------------------------------------------------------------- Permissions
def test_permissions_privacy_defaults_and_revoke(tmp_path: Path):
    db = IrisDatabase(tmp_path / "iris.sqlite")
    try:
        pm = PermissionManager(db)
        assert pm.is_granted("screen_awareness") is False
        assert pm.is_granted("background_wake_word") is False
        assert pm.is_granted("input_automation") is False
        assert pm.is_granted("app_launch") is True
        pm.set("screen_awareness", True)
        assert pm.is_granted("screen_awareness") is True
        pm.revoke_all()
        assert pm.is_granted("screen_awareness") is False
        assert pm.is_granted("app_launch") is False
    finally:
        db.close()


def test_confirmation_queue_approve_and_timeout(tmp_path: Path):
    db = IrisDatabase(tmp_path / "iris.sqlite")
    try:
        seen = []

        async def bcast(ev):
            seen.append(ev)

        pm = PermissionManager(db, broadcast=bcast)

        async def run_flow():
            task = asyncio.create_task(pm.request_confirmation("close_application", "Close explorer?", timeout_s=5.0))
            await asyncio.sleep(0.05)
            cid = seen[0]["id"]
            assert pm.resolve_confirmation(cid, True) is True
            assert await task is True
            assert await pm.request_confirmation("delete", "Timeout test", timeout_s=0.05) is False

        asyncio.run(run_flow())
    finally:
        db.close()


# -------------------------------------------------------------------- Plugins
def test_plugins_trust_gate(tmp_path: Path):
    db = IrisDatabase(tmp_path / "iris.sqlite")
    pdir = tmp_path / "plugins"
    pdir.mkdir()
    # Valid external plugin
    good = pdir / "demo-plugin"
    good.mkdir()
    (good / "iris-plugin.json").write_text(json.dumps({
        "id": "demo-plugin",
        "name": "Demo Plugin",
        "version": "1.0.0",
        "permissions": ["web_access"],
    }), encoding="utf-8")
    # Invalid external plugin
    bad = pdir / "broken-plugin"
    bad.mkdir()
    (bad / "iris-plugin.json").write_text("{bad json", encoding="utf-8")

    try:
        mgr = PluginManager(pdir, db)
        plist = {p["id"]: p for p in mgr.list_plugins()}
        assert plist["demo-plugin"]["status"] == "pending_approval"
        assert plist["broken-plugin"]["status"] == "invalid"
        assert plist["freefall-mcp-bridge"]["enabled"] is False

        with pytest.raises(ValueError):
            mgr.set_enabled("demo-plugin", True)
        mgr.set_approval("demo-plugin", True)
        mgr.set_enabled("demo-plugin", True)
        assert {p["id"]: p for p in mgr.list_plugins()}["demo-plugin"]["status"] == "active"
    finally:
        db.close()


# ----------------------------------------------------------------- Automation
def test_capabilities_and_no_fake_success(tmp_path: Path):
    caps = probe_capabilities(force=True)
    assert caps["fan_speed_control"]["supported"] is False
    assert caps["keyboard_rgb_control"]["supported"] is False
    assert caps["screen_capture"]["default_enabled"] is False

    snap = get_system_snapshot()
    assert snap["cpu_cores"] >= 1
    assert snap["memory"]["total_gb"] > 0

    db = IrisDatabase(tmp_path / "iris.sqlite")
    try:
        pm = PermissionManager(db)
        auto = AutomationEngine(db, pm)
        res = asyncio.run(auto.open_app("definitely_not_a_real_windows_app_xyz123"))
        assert res["ok"] is False
        assert res["verified"] is False
        fan_res = asyncio.run(auto.execute_tool("fan_speed_control", {}))
        assert fan_res["ok"] is False
    finally:
        db.close()


# --------------------------------------------------------------------- Gemini
def test_gemini_missing_key_handled_cleanly(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("IRIS_GEMINI_API_KEY", raising=False)
    vault = CredentialVault(tmp_path / "vault.dat")
    client = GeminiClient(vault)
    res = asyncio.run(client.validate_key())
    assert res["ok"] is False
    assert "No Google Gemini API key" in res["error"]


# ------------------------------------------------------------- Server & API
def test_server_auth_and_end_to_end_api(tmp_path: Path):
    runtime = IrisRuntime(data_dir=tmp_path / "data", session_token="test-token-123456")
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        # Unauthenticated API call blocked
        assert client.get("/api/bootstrap").status_code == 401

        # Loading / sets HttpOnly session cookie
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "I R I S" in r_idx.text

        # Bootstrap works with session cookie
        boot = client.get("/api/bootstrap")
        assert boot.status_code == 200
        data = boot.json()
        assert data["app"]["name"] == "IRIS"
        assert data["settings"]["screen_awareness_enabled"] is False

        # Save & delete vault key (redacted)
        s = client.post("/api/vault", json={"provider": "gemini", "api_key": "AIzaSyFAKEKEY_TESTING_999999"})
        assert s.status_code == 200
        assert "AIzaSyFAKEKEY_TESTING_999999" not in s.text
        assert s.json()["vault"]["gemini"]["configured"] is True

        # Conversations + local verified command
        chat = client.post("/api/chat", json={"text": "check battery status", "speak": False})
        assert chat.status_code == 200
        assert chat.json()["ok"] is True

        # Reminders & Notes
        rem = client.post("/api/reminders", json={"title": "Stand up", "minutes_from_now": 30})
        assert rem.status_code == 200
        note = client.post("/api/notes", json={"title": "IRIS note", "kind": "todo"})
        assert note.status_code == 200

        # Emergency stop
        stop = client.post("/api/stop")
        assert stop.status_code == 200 and stop.json()["state"] == "idle"

        # Diagnostics
        diag = client.get("/api/diagnostics")
        assert diag.status_code == 200
        assert diag.json()["capabilities"]["fan_speed_control"]["supported"] is False

        # Delete vault key
        d = client.delete("/api/vault/gemini")
        assert d.status_code == 200
        assert d.json()["vault"]["gemini"]["source"] != "vault"

        # WebSocket rejects missing auth, connects with valid token & receives state
        with pytest.raises(Exception):
            with client.websocket_connect("/ws"):
                pass
        with client.websocket_connect("/ws?token=test-token-123456") as ws:
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "state"
            vs_msg = json.loads(ws.receive_text())
            assert vs_msg["type"] == "voice_status"
            ws.send_text(json.dumps({"type": "ping"}))
            pong = json.loads(ws.receive_text())
            assert pong["type"] == "pong"
