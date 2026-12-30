import io
import json
import sys
import uuid
import zipfile as zf_mod
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from fastapi.testclient import TestClient

import main
from main import (
    AIError,
    AskClaudeError,
    _decrypt_key,
    _encrypt_key,
    _get_active_ai_provider,
    _get_active_model_name,
    _get_claude_api_key,
    _get_fernet,
    _get_gemini_api_key,
    _hash_pw,
    _is_ai_enabled,
    _read_ai_settings,
    _write_ai_settings,
    app,
    ask_ai,
    ask_claude,
    ask_gemini,
    test_ai_connection as check_ai_conn,
)


@pytest.fixture(autouse=True)
def isolate_data(tmp_path, monkeypatch):
    """Isolate filesystem state for each test to a clean temporary directory."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "PICKUPS_F", data_dir / "pickups.json")
    monkeypatch.setattr(main, "CUSTOMERS_F", data_dir / "customers.json")
    monkeypatch.setattr(main, "PROFILE_F", data_dir / "profile.json")
    monkeypatch.setattr(main, "EXPENSES_F", data_dir / "expenses.json")
    monkeypatch.setattr(main, "SHIFTS_F", data_dir / "shifts.json")
    monkeypatch.setattr(main, "DEBRIEFS_F", data_dir / "debriefs.json")
    monkeypatch.setattr(main, "AI_SETTINGS_F", data_dir / "ai_settings.json")
    monkeypatch.setattr(main, "_GCS_BUCKET", None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setattr(main, "_ANTHROPIC_KEY", "")
    monkeypatch.setattr(main, "_GEMINI_KEY", "")
    yield


@pytest.fixture
def client():
    return TestClient(app)


def _create_user(client, username="driver1", password="password123", role="driver"):
    users = main._read_users()
    uid = str(uuid.uuid4())
    users.append({
        "id": uid,
        "username": username,
        "password_hash": _hash_pw(password),
        "role": role,
        "active": True,
        "created_at": "2026-01-01T00:00:00",
    })
    main._write_users(users)
    return uid


def _login(client, username="driver1", password="password123"):
    resp = client.post("/login", data={"username": username, "password": password}, follow_redirects=False)
    assert resp.status_code == 303
    return resp


# ════════════════════════════════════════════════════════════════
# 1. Fernet Encryption & Decryption Tests
# ════════════════════════════════════════════════════════════════

def test_fernet_encryption_roundtrip():
    raw_key = "AIzaSyTestApiKey-1234567890"
    encrypted = _encrypt_key(raw_key)
    assert encrypted != raw_key
    assert len(encrypted) > 20
    decrypted = _decrypt_key(encrypted)
    assert decrypted == raw_key


def test_fernet_empty_and_whitespace():
    assert _encrypt_key("") == ""
    assert _encrypt_key("   ") == ""
    assert _decrypt_key("") == ""
    assert _decrypt_key("   ") == ""


def test_fernet_corrupted_ciphertext():
    assert _decrypt_key("not-a-valid-fernet-token") == ""
    assert _decrypt_key("gAAAAABlZ...") == ""


def test_fernet_custom_env_key(monkeypatch):
    from cryptography.fernet import Fernet
    custom_key = Fernet.generate_key().decode()
    monkeypatch.setenv("AI_FERNET_KEY", custom_key)
    enc = _encrypt_key("secret-val")
    dec = _decrypt_key(enc)
    assert dec == "secret-val"


# ════════════════════════════════════════════════════════════════
# 2. AI Settings & Provider Management Tests
# ════════════════════════════════════════════════════════════════

def test_ai_settings_default():
    settings = _read_ai_settings()
    assert settings["provider"] == "disabled"
    assert settings["claude_api_key_encrypted"] == ""
    assert settings["gemini_api_key_encrypted"] == ""
    assert _get_active_ai_provider() == "disabled"
    assert _is_ai_enabled() is False


def test_ai_settings_save_and_read():
    claude_enc = _encrypt_key("sk-ant-test-key")
    gemini_enc = _encrypt_key("AIzaSy-test-key")
    _write_ai_settings({
        "provider": "gemini",
        "claude_api_key_encrypted": claude_enc,
        "gemini_api_key_encrypted": gemini_enc,
    })

    assert _get_active_ai_provider() == "gemini"
    assert _get_gemini_api_key() == "AIzaSy-test-key"
    assert _get_claude_api_key() == "sk-ant-test-key"
    assert _is_ai_enabled() is True


def test_ai_settings_provider_switching():
    gemini_enc = _encrypt_key("gemini-test-key")
    claude_enc = _encrypt_key("claude-test-key")
    _write_ai_settings({
        "provider": "gemini",
        "gemini_api_key_encrypted": gemini_enc,
        "claude_api_key_encrypted": claude_enc,
    })
    assert _get_active_ai_provider() == "gemini"
    assert _is_ai_enabled() is True

    # Switch to Claude
    _write_ai_settings({
        "provider": "claude",
        "gemini_api_key_encrypted": gemini_enc,
        "claude_api_key_encrypted": claude_enc,
    })
    assert _get_active_ai_provider() == "claude"
    assert _is_ai_enabled() is True

    # Switch to Disabled
    _write_ai_settings({
        "provider": "disabled",
        "gemini_api_key_encrypted": gemini_enc,
        "claude_api_key_encrypted": claude_enc,
    })
    assert _get_active_ai_provider() == "disabled"
    assert _is_ai_enabled() is False


def test_ai_model_names():
    # Gemini models
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("k")})
    assert _get_active_model_name("quick_entry") == "gemini-3.5-flash-lite"
    assert _get_active_model_name("ask") == "gemini-3.8-flash"
    assert _get_active_model_name("debrief") == "gemini-3.8-flash"

    # Claude models
    _write_ai_settings({"provider": "claude", "claude_api_key_encrypted": _encrypt_key("k")})
    assert _get_active_model_name("quick_entry") == "claude-opus-5"
    assert _get_active_model_name("ask") == "claude-sonnet-4-6"
    assert _get_active_model_name("debrief") == "claude-sonnet-4-6"


def test_ai_settings_excluded_from_backups(client):
    admin_id = _create_user(client, "admin1", role="admin")
    driver_id = _create_user(client, "driver1", role="driver")
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("secret")})

    # Test fleet backup
    _login(client, "admin1")
    resp = client.get("/api/admin/backup/all")
    assert resp.status_code == 200
    with zf_mod.ZipFile(io.BytesIO(resp.content)) as zf:
        namelist = zf.namelist()
        assert not any("ai_settings" in name for name in namelist)

    # Test driver backup
    _login(client, "driver1")
    resp = client.get("/api/backup/all")
    assert resp.status_code == 200
    with zf_mod.ZipFile(io.BytesIO(resp.content)) as zf:
        namelist = zf.namelist()
        assert not any("ai_settings" in name for name in namelist)


# ════════════════════════════════════════════════════════════════
# 3. Admin AI Settings & Test Connection Endpoints
# ════════════════════════════════════════════════════════════════

def test_admin_ai_endpoints_require_admin(client):
    # Unauthenticated
    resp = client.post("/admin/ai-settings", data={"provider": "gemini"})
    assert resp.status_code == 401

    resp = client.post("/api/admin/ai/test", json={"provider": "gemini"})
    assert resp.status_code == 401

    # As driver
    _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    resp = client.post("/admin/ai-settings", data={"provider": "gemini"})
    assert resp.status_code == 403

    resp = client.post("/api/admin/ai/test", json={"provider": "gemini"})
    assert resp.status_code == 403


def test_admin_dashboard_renders_ai_panel(client):
    _create_user(client, "admin1", role="admin")
    _write_ai_settings({
        "provider": "gemini",
        "gemini_api_key_encrypted": _encrypt_key("AIzaSy1234567890"),
    })
    _login(client, "admin1")
    resp = client.get("/admin")
    assert resp.status_code == 200
    text = resp.text
    assert "AI Engine &amp; Provider Settings" in text
    assert "Active: <strong>Gemini</strong>" in text
    assert "Configured (stored: ••••••••7890)" in text


def test_admin_save_ai_settings_and_clear_keys(client):
    _create_user(client, "admin1", role="admin")
    _login(client, "admin1")

    # Save Gemini key and select provider
    resp = client.post("/admin/ai-settings", data={
        "provider": "gemini",
        "gemini_api_key": "AIzaSyNewKey9999",
        "claude_api_key": "sk-ant-newkey1111",
        "action": "save",
    }, follow_redirects=False)
    assert resp.status_code == 303
    assert _get_active_ai_provider() == "gemini"
    assert _get_gemini_api_key() == "AIzaSyNewKey9999"
    assert _get_claude_api_key() == "sk-ant-newkey1111"

    # Clear Gemini key
    resp = client.post("/admin/ai-settings", data={"action": "clear_gemini"}, follow_redirects=False)
    assert resp.status_code == 303
    assert _get_gemini_api_key() == ""
    assert _get_claude_api_key() == "sk-ant-newkey1111"

    # Clear Claude key
    resp = client.post("/admin/ai-settings", data={"action": "clear_claude"}, follow_redirects=False)
    assert resp.status_code == 303
    assert _get_claude_api_key() == ""


def test_test_ai_connection_missing_key():
    res = check_ai_conn("gemini")
    assert res["ok"] is False
    assert "No Gemini API key" in res["error"]

    res = check_ai_conn("claude")
    assert res["ok"] is False
    assert "No Claude API key" in res["error"]


def test_test_ai_connection_gemini_mocked():
    with patch("google.genai.Client") as mock_client_cls:
        mock_instance = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "Hello there!"
        mock_instance.models.generate_content.return_value = mock_resp
        mock_client_cls.return_value = mock_instance

        res = check_ai_conn("gemini", api_key="AIzaSyMocked")
        assert res["ok"] is True
        assert "Connection verified successfully with gemini-3.5-flash-lite" in res["message"]


def test_test_ai_connection_claude_mocked():
    with patch("anthropic.Anthropic") as mock_client_cls:
        mock_instance = MagicMock()
        mock_resp = MagicMock()
        mock_block = MagicMock()
        mock_block.type = "text"
        mock_block.text = "Hello!"
        mock_resp.content = [mock_block]
        mock_instance.messages.create.return_value = mock_resp
        mock_client_cls.return_value = mock_instance

        res = check_ai_conn("claude", api_key="sk-ant-mocked")
        assert res["ok"] is True
        assert "Connection verified successfully with Claude" in res["message"]


def test_api_admin_ai_test_route(client):
    _create_user(client, "admin1", role="admin")
    _login(client, "admin1")

    with patch("main.test_ai_connection") as mock_test:
        mock_test.return_value = {"ok": True, "message": "All good"}
        resp = client.post("/api/admin/ai/test", json={"provider": "gemini", "api_key": "testkey"})
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "message": "All good"}
        mock_test.assert_called_once_with("gemini", api_key="testkey")


# ════════════════════════════════════════════════════════════════
# 4. ask_ai & Application Integration Tests
# ════════════════════════════════════════════════════════════════

def test_ask_ai_when_disabled():
    _write_ai_settings({"provider": "disabled"})
    with pytest.raises(AIError) as exc_info:
        ask_ai("system prompt", "user query")
    assert "disabled" in str(exc_info.value).lower()


def test_ask_ai_routes_to_gemini():
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("gem-key")})
    with patch("main.ask_gemini") as mock_gem:
        mock_gem.return_value = "Gemini answer"

        # Quick Entry uses flash-lite
        res = ask_ai("Sys", "Note", task="quick_entry")
        assert res == "Gemini answer"
        mock_gem.assert_called_with(system="Sys", user_content="Note", max_tokens=1500,
                                    model="gemini-3.5-flash-lite", output_schema=None)

        # General / Ask uses flash
        res2 = ask_ai("Sys", "Question", task="ask")
        assert res2 == "Gemini answer"
        mock_gem.assert_called_with(system="Sys", user_content="Question", max_tokens=1500,
                                    model="gemini-3.8-flash", output_schema=None)


def test_ask_ai_routes_to_claude():
    _write_ai_settings({"provider": "claude", "claude_api_key_encrypted": _encrypt_key("ant-key")})
    with patch("main.ask_claude") as mock_claude:
        mock_claude.return_value = "Claude answer"

        res = ask_ai("Sys", "Note", task="quick_entry")
        assert res == "Claude answer"
        mock_claude.assert_called_with(system="Sys", user_content="Note", max_tokens=1500,
                                       model="claude-opus-5", output_schema=None, effort=None)

        res2 = ask_ai("Sys", "Question", task="ask")
        assert res2 == "Claude answer"
        mock_claude.assert_called_with(system="Sys", user_content="Question", max_tokens=1500,
                                       model="claude-sonnet-4-6", output_schema=None, effort=None)


def test_quick_entry_parse_pickup_gemini(client):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("gem-key")})

    fake_parsed = {
        "pickup_date": "2026-12-07",
        "pickup_time": "14:30",
        "street_address": "123 Main St",
        "city": "Austin",
        "customer_name": "Alice",
        "phone_number": "555-1234",
        "destination_address": "Airport",
        "meter_total": "45.00",
        "payment_method": "Credit",
        "tip": "10.00",
        "tip_payment_method": "Credit",
        "tip2": "",
        "tip2_payment_method": "",
    }

    with patch("main.ask_ai") as mock_ask:
        mock_ask.return_value = json.dumps(fake_parsed)
        resp = client.post("/api/parse-pickup", json={"text": "Pick up Alice at 123 Main St to Airport 45 credit 10 tip"})
        assert resp.status_code == 200
        data = resp.json()
        assert "fields" in data
        assert data["fields"]["street_address"] == "123 Main St"
        assert data["fields"]["meter_total"] == "45.00"
        assert mock_ask.call_args[1]["task"] == "quick_entry"


def test_ask_api_gemini(client):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("gem-key")})

    with patch("main.ask_ai") as mock_ask:
        mock_ask.return_value = "You completed 5 trips totaling $150."
        resp = client.post("/api/ask", json={"question": "How did I do today?"})
        assert resp.status_code == 200
        assert resp.json() == {"answer": "You completed 5 trips totaling $150."}
        assert mock_ask.call_args[1]["task"] == "ask"


def test_ask_api_disabled(client):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    _write_ai_settings({"provider": "disabled"})

    resp = client.post("/api/ask", json={"question": "How did I do today?"})
    assert resp.status_code == 503


def test_debrief_api_gemini(client):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("gem-key")})

    # Add a pickup so debrief has data
    today = date.today().isoformat()
    main._write(main.PICKUPS_F, [{
        "id": "p1",
        "pickup_date": today,
        "pickup_time": "10:00",
        "street_address": "Downtown",
        "destination_address": "Airport",
        "meter_total": 50.0,
        "payment_method": "Cash",
        "tip": 10.0,
        "calculated_total": 60.0,
    }], did)

    with patch("main.ask_ai") as mock_ask:
        mock_ask.return_value = "Great shift today with $60 gross."
        resp = client.get("/api/debrief?period=day")
        assert resp.status_code == 200
        data = resp.json()
        assert data["debrief"] == "Great shift today with $60 gross."
        assert data["model"] == "gemini-3.8-flash"
        assert data["cached"] is False

        # Second call should be cached with model gemini-3.8-flash
        resp2 = client.get("/api/debrief?period=day")
        assert resp2.status_code == 200
        assert resp2.json()["cached"] is True
        assert resp2.json()["model"] == "gemini-3.8-flash"


# ════════════════════════════════════════════════════════════════
# 5. VM Wakeup Splash & Waiting GIF Tests
# ════════════════════════════════════════════════════════════════

def test_health_endpoint_unauthenticated(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert "no-store" in resp.headers.get("cache-control", "")


def test_cigar_duck_gif_served(client):
    resp = client.get("/static/img/CigarDuck.gif")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/gif")
    assert resp.content[:6] == b"GIF89a"
    assert len(resp.content) == (BASE_DIR / "CigarDuck.gif").stat().st_size


def test_service_worker_route_and_contents(client):
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"]
    assert "no-cache" in resp.headers.get("cache-control", "")
    assert resp.headers.get("service-worker-allowed") == "/"
    assert "/static/img/CigarDuck.gif" in resp.text
    assert "/api/health" in resp.text
    assert "SPLASH_HTML" in resp.text


def test_wakeup_script_loaded_on_auth_and_app_pages(client):
    # Static JS asset served
    js_resp = client.get("/static/js/wakeup.js")
    assert js_resp.status_code == 200
    assert "/static/img/CigarDuck.gif" in js_resp.text
    assert "/sw.js" in js_resp.text

    # Included on /login and /register
    login_resp = client.get("/login")
    assert login_resp.status_code == 200
    assert "/static/js/wakeup.js" in login_resp.text

    reg_resp = client.get("/register")
    assert reg_resp.status_code == 200
    assert "/static/js/wakeup.js" in reg_resp.text

    # Root still redirects to /login when unauthenticated (ship.sh smoke check)
    root_resp = client.get("/", follow_redirects=False)
    assert root_resp.status_code == 303

    # Included on authenticated driver page
    _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    app_resp = client.get("/")
    assert app_resp.status_code == 200
    assert "/static/js/wakeup.js" in app_resp.text

