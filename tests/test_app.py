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


def _sync_csrf(client):
    tok = client.cookies.get("txl_csrf")
    if tok:
        client.headers["X-CSRF-Token"] = tok
    else:
        client.headers.pop("X-CSRF-Token", None)


def _login(client, username="driver1", password="password123"):
    _sync_csrf(client)
    resp = client.post("/login", data={"username": username, "password": password}, follow_redirects=False)
    assert resp.status_code == 303
    _sync_csrf(client)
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


# ════════════════════════════════════════════════════════════════
# 6. Storage Safety & Atomic Writes (Item #1)
# ════════════════════════════════════════════════════════════════

def test_gcs_not_found_returns_empty_but_transient_error_raises(monkeypatch, client):
    from google.api_core.exceptions import NotFound

    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    monkeypatch.setattr(main, "_GCS_BUCKET", "fake-bucket")

    # 404 NotFound cleanly returns empty list
    mock_blob_nf = MagicMock()
    mock_blob_nf.download_as_text.side_effect = NotFound("missing")
    mock_client = MagicMock()
    mock_client.bucket.return_value.blob.return_value = mock_blob_nf
    with patch("main._gcs_client", return_value=mock_client):
        assert main._read(main.PICKUPS_F, did) == []

    # Transient network/storage error must raise StorageError (HTTP 503), NOT wipe data by returning []
    mock_blob_err = MagicMock()
    mock_blob_err.download_as_text.side_effect = RuntimeError("GCS timeout")
    mock_client_err = MagicMock()
    mock_client_err.bucket.return_value.blob.return_value = mock_blob_err
    with patch("main._gcs_client", return_value=mock_client_err):
        with pytest.raises(main.StorageError):
            main._read(main.PICKUPS_F, did)
        resp = client.post("/api/pickups", json={
            "pickup_date": "2026-12-30", "pickup_time": "10:00",
            "street_address": "123 Main", "destination_address": "Airport",
            "meter_total": "25.00", "payment_method": "Cash",
        })
        assert resp.status_code == 503
        mock_blob_err.upload_from_string.assert_not_called()


def test_gcs_mutate_retries_on_precondition_failed(monkeypatch):
    from google.api_core.exceptions import PreconditionFailed

    monkeypatch.setattr(main, "_GCS_BUCKET", "fake-bucket")
    blob = MagicMock()
    blob.generation = 7
    blob.download_as_text.side_effect = [json.dumps([{"id": "1"}]), json.dumps([{"id": "1"}, {"id": "2"}])]
    blob.upload_from_string.side_effect = [PreconditionFailed("gen mismatch"), None]

    mock_client = MagicMock()
    mock_client.bucket.return_value.blob.return_value = blob

    with patch("main._gcs_client", return_value=mock_client):
        res = main._mutate_json(main.PICKUPS_F, lambda cur: (cur + [{"id": "3"}], "ok"), driver_id="d1")
        assert res == "ok"
        assert blob.upload_from_string.call_count == 2
        final_payload = json.loads(blob.upload_from_string.call_args_list[-1][0][0])
        assert [x["id"] for x in final_payload] == ["1", "2", "3"]


def test_local_atomic_write_leaves_no_temp_files():
    main._write(main.PICKUPS_F, [{"id": "p1"}], "drv1")
    drv_dir = main.DATA_DIR / "drv1"
    assert (drv_dir / "pickups.json").exists()
    assert not list(drv_dir.glob("*.tmp"))
    assert main._read(main.PICKUPS_F, "drv1") == [{"id": "p1"}]


# ════════════════════════════════════════════════════════════════
# 7. Financial Calculations & Driver Earnings Across Pay Modes (Item #2)
# ════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("profile,expected_owed,expected_earnings", [
    # 1 cash ride ($100 meter + $20 cash tip) + 1 credit ride ($100 meter + $10 credit tip), $15 expenses
    ({"pay_mode": "standard"}, 10.0, 115.0),
    ({"pay_mode": "gate", "gate_fee": 80.0}, -20.0, 85.0),
    ({"pay_mode": "commission", "company_pct": 40.0}, 150.0, 135.0),
    ({"pay_mode": "owner"}, 230.0, 215.0),
])
def test_driver_earnings_and_owed_all_pay_modes(client, profile, expected_owed, expected_earnings):
    did = _create_user(client, "driver1", role="driver")
    _create_user(client, "admin1", role="admin")
    main._write(main.PROFILE_F, {"driver_name": "Driver One", **profile}, did)
    main._write(main.PICKUPS_F, [
        {
            "id": "p1", "pickup_date": "2026-12-10", "pickup_time": "09:00",
            "street_address": "A", "destination_address": "B",
            "meter_total": 100.0, "payment_method": "Cash",
            "tip": 20.0, "tip_payment_method": "Cash", "tip2": 0.0,
            "calculated_total": 120.0,
        },
        {
            "id": "p2", "pickup_date": "2026-12-10", "pickup_time": "10:00",
            "street_address": "C", "destination_address": "D",
            "meter_total": 100.0, "payment_method": "Credit",
            "tip": 10.0, "tip_payment_method": "Credit", "tip2": 0.0,
            "calculated_total": 110.0,
        },
    ], did)
    main._write(main.EXPENSES_F, [
        {"id": "e1", "date": "2026-12-10", "category": "Fuel", "amount": 15.0, "notes": ""},
    ], did)

    _login(client, "driver1")
    daily = client.get("/api/daily-totals?date=2026-12-10").json()
    assert daily["owed_driver"] == expected_owed
    assert daily["driver_earnings"] == expected_earnings

    report = client.get("/api/report?from_date=2026-12-10&to_date=2026-12-10").json()
    assert report["days"][0]["totals"]["owed_driver"] == expected_owed
    assert report["days"][0]["totals"]["driver_earnings"] == expected_earnings
    assert report["summary"]["owed_driver"] == expected_owed
    assert report["summary"]["driver_earnings"] == expected_earnings

    _login(client, "admin1")
    fleet = client.get("/api/admin/fleet-report?from_date=2026-12-10&to_date=2026-12-10").json()
    assert fleet["drivers"][0]["owed_driver"] == expected_owed
    assert fleet["drivers"][0]["driver_earnings"] == expected_earnings
    assert fleet["summary"]["driver_earnings"] == expected_earnings


def test_multiday_gate_fee_applied_per_day_worked():
    profile = {"pay_mode": "gate", "gate_fee": 100.0}
    pickups = [
        {"pickup_date": "2026-12-01", "meter_total": 100.0, "payment_method": "Credit",
         "tip": 0.0, "tip_payment_method": "", "calculated_total": 100.0},
        {"pickup_date": "2026-12-02", "meter_total": 100.0, "payment_method": "Credit",
         "tip": 0.0, "tip_payment_method": "", "calculated_total": 100.0},
    ]
    # Day 1: 100/2 - 100 = -50; Day 2: 100/2 - 100 = -50 -> total owed = -100
    t = main.period_totals(pickups, profile, [])
    assert t["owed_driver"] == -100.0
    assert t["driver_earnings"] == -100.0


# ════════════════════════════════════════════════════════════════
# 8. Persistent Password Reset Tokens (Item #4)
# ════════════════════════════════════════════════════════════════

def test_password_reset_token_persisted_and_single_use(client):
    _create_user(client, "admin1", password="adminpassword", role="admin")
    did = _create_user(client, "driver1", password="oldpassword", role="driver")

    _login(client, "admin1", password="adminpassword")
    resp = client.post(f"/admin/driver/{did}/reset", follow_redirects=False)
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert location == "/admin"
    assert "reset_url=" not in location
    assert client.cookies.get("txl_reset_flash")

    # Rendered once on /admin and cleared on subsequent refresh
    admin_page = client.get("/admin")
    assert admin_page.status_code == 200
    assert "/reset-password?token=" in admin_page.text
    admin_refresh = client.get("/admin")
    assert "/reset-password?token=" not in admin_refresh.text

    # Token is persisted to disk (survives container restarts)
    tokens_file = main.DATA_DIR / "reset_tokens.json"
    assert tokens_file.exists()
    stored = json.loads(tokens_file.read_text())
    assert len(stored) == 1
    token = next(iter(stored.keys()))

    # Excluded from fleet backup ZIP
    bkp = client.get("/api/admin/backup/all")
    with zf_mod.ZipFile(io.BytesIO(bkp.content)) as zf:
        assert not any("reset_tokens" in name for name in zf.namelist())

    # Open reset form and submit new password
    client.post("/logout")
    _sync_csrf(client)
    get_resp = client.get(f"/reset-password?token={token}")
    assert get_resp.status_code == 200
    assert 'name="new_password"' in get_resp.text
    csrf_tok = client.cookies.get("txl_csrf")
    assert csrf_tok and f'name="csrf_token" value="{csrf_tok}"' in get_resp.text

    post_resp = client.post("/reset-password", data={
        "csrf_token": csrf_tok, "token": token,
        "new_password": "newpassword123", "new_password2": "newpassword123",
    }, follow_redirects=False)
    assert post_resp.status_code == 303
    assert post_resp.headers["location"] == "/login?reset=1"

    # Token is revoked after use
    reuse_resp = client.get(f"/reset-password?token={token}")
    assert "Invalid or used reset link." in reuse_resp.text

    # New password works for login
    login_resp = _login(client, "driver1", password="newpassword123")
    assert login_resp.status_code == 303


# ════════════════════════════════════════════════════════════════
# 9. Wakeup SW & Client Guard Fixes (Item #6)
# ════════════════════════════════════════════════════════════════

def test_sw_and_wakeup_hardening(client):
    sw = client.get("/sw.js").text
    assert "COLD_START_MS = 1500;" in sw
    assert "!url.pathname.startsWith('/admin/view/')" in sw
    assert "schedulePing" in sw
    assert "inFlight" in sw

    wk = client.get("/static/js/wakeup.js").text
    for path in ("/api/admin/ai/test", "/api/admin/fleet-report", "/api/restore/", "/api/admin/restore/"):
        assert path in wk


# ════════════════════════════════════════════════════════════════
# 10. Local Timezone Debrief & Enriched AI Context (Items #7 & #8)
# ════════════════════════════════════════════════════════════════

def test_debrief_uses_local_date_and_invalidates_cache_on_changes(client):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("gem-key")})
    main._write(main.PROFILE_F, {"driver_name": "Driver One", "pay_mode": "standard"}, did)

    local_day = "2025-07-04"
    main._write(main.PICKUPS_F, [{
        "id": "p1", "pickup_date": local_day, "pickup_time": "18:30",
        "street_address": "1st St", "destination_address": "Airport",
        "meter_total": 80.0, "payment_method": "Cash",
        "tip": 15.0, "tip_payment_method": "Cash", "calculated_total": 95.0,
    }], did)
    main._write(main.SHIFTS_F, [{
        "id": "s1", "date": local_day, "start_time": "14:00", "end_time": "22:00",
        "odometer_start": 1000, "odometer_end": 1150, "miles": 150.0,
    }], did)

    with patch("main.ask_ai", return_value="First debrief") as mock_ask:
        r1 = client.get(f"/api/debrief?period=day&local_date={local_day}")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["start"] == local_day and d1["end"] == local_day
        assert d1["cached"] is False
        prompt_sent = mock_ask.call_args[0][1]
        assert '"total_miles": 150.0' in prompt_sent
        assert '"total_hours": 8.0' in prompt_sent
        assert '"driver_earnings": 55.0' in prompt_sent

        # Same state hits cache
        r2 = client.get(f"/api/debrief?period=day&local_date={local_day}")
        assert r2.json()["cached"] is True

        # Adding an expense invalidates cache
        main._write(main.EXPENSES_F, [{"id": "e1", "date": local_day, "category": "Fuel", "amount": 20.0}], did)
        r3 = client.get(f"/api/debrief?period=day&local_date={local_day}")
        assert r3.json()["cached"] is False
        assert '"expense_total": 20.0' in mock_ask.call_args[0][1]

        # Switching pay_mode invalidates cache
        main._write(main.PROFILE_F, {"driver_name": "Driver One", "pay_mode": "owner"}, did)
        r4 = client.get(f"/api/debrief?period=day&local_date={local_day}")
        assert r4.json()["cached"] is False
        assert '"driver_earnings": 75.0' in mock_ask.call_args[0][1]


def test_ask_api_includes_expenses_shifts_and_chronological_truncation(client):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("gem-key")})
    main._write(main.PROFILE_F, {"driver_name": "Driver One", "pay_mode": "gate", "gate_fee": 50.0}, did)

    # 205 unsorted pickups across 2 days
    pickups = []
    for i in range(205):
        day = "2026-12-01" if i % 2 == 0 else "2026-12-02"
        pickups.append({
            "id": f"p{i}", "pickup_date": day, "pickup_time": f"{(i % 24):02d}:00",
            "meter_total": 10.0, "payment_method": "Credit", "tip": 0.0,
            "tip_payment_method": "", "calculated_total": 10.0,
        })
    main._write(main.PICKUPS_F, pickups, did)
    main._write(main.EXPENSES_F, [{"id": "e1", "date": "2026-12-01", "category": "Fuel", "amount": 25.0}], did)
    main._write(main.SHIFTS_F, [{"id": "s1", "date": "2026-12-01", "start_time": "08:00", "end_time": "16:00", "miles": 120.0}], did)

    with patch("main.ask_ai", return_value="Summary") as mock_ask:
        resp = client.post("/api/ask", json={"question": "How were my expenses and shifts?"})
        assert resp.status_code == 200
        sys_prompt = mock_ask.call_args[0][0]
        assert "showing latest 200 of 205" in sys_prompt
        assert '"expense_total": 25.0' in sys_prompt
        assert '"total_miles": 120.0' in sys_prompt
        assert '"total_hours": 8.0' in sys_prompt
        # Multi-day gate: 205 * 10 / 2 - (2 days * 50) = 1025 - 100 = 925
        assert '"owed_driver": 925.0' in sys_prompt


def test_ask_gemini_timeout_schema_and_max_tokens():
    with patch("google.genai.Client") as mock_client_cls:
        mock_instance = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "Partial answer"
        mock_cand = MagicMock()
        mock_cand.finish_reason = "FinishReason.MAX_TOKENS"
        mock_resp.candidates = [mock_cand]
        mock_instance.models.generate_content.return_value = mock_resp
        mock_client_cls.return_value = mock_instance

        # Free-form MAX_TOKENS appends cutoff notice & configures timeout
        out = ask_gemini("Sys", "Q", api_key="k")
        assert "Response cut off" in out
        assert mock_client_cls.call_args[1]["http_options"].timeout == 60_000

        # Structured output MAX_TOKENS raises AIError and converts non-string schema types
        schema = {
            "type": "object",
            "properties": {"count": {"type": "integer"}, "ok": {"type": "boolean"}},
            "required": ["count"],
        }
        with pytest.raises(AIError, match="truncated"):
            ask_gemini("Sys", "Q", output_schema=schema, api_key="k")
        cfg = mock_instance.models.generate_content.call_args[1]["config"]
        assert cfg.response_schema.properties["count"].type.name == "INTEGER"
        assert cfg.response_schema.properties["ok"].type.name == "BOOLEAN"


# ════════════════════════════════════════════════════════════════
# 11. Input Validation, PDF XML Escaping & Impersonation UI (Item #9)
# ════════════════════════════════════════════════════════════════

def test_input_validation_returns_400_instead_of_500(client):
    _create_user(client, "driver1", role="driver")
    _login(client, "driver1")

    # Malformed JSON
    r = client.post("/api/pickups", content=b"{bad json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400

    # Non-numeric / negative / NaN money fields
    for bad in ("abc", "-10", "NaN", "Infinity"):
        r = client.post("/api/pickups", json={"meter_total": bad})
        assert r.status_code == 400
        r2 = client.post("/api/expenses", json={"date": "2026-12-10", "category": "Fuel", "amount": bad})
        assert r2.status_code == 400

    # Invalid profile fields
    r = client.post("/setup", data={"driver_name": "D", "pay_mode": "invalid"})
    assert r.status_code == 400
    r = client.post("/setup", data={"driver_name": "D", "pay_mode": "commission", "company_pct": "150"})
    assert r.status_code == 400
    r = client.post("/setup", data={"driver_name": "D", "pay_mode": "gate", "gate_fee": "-5"})
    assert r.status_code == 400


def test_pdf_reports_escape_xml_characters_in_driver_name(client):
    did = _create_user(client, "driver1", role="driver")
    _create_user(client, "admin1", role="admin")
    main._write(main.PROFILE_F, {"driver_name": "Tom & Jerry <Cab #1>", "pay_mode": "standard"}, did)
    main._write(main.PICKUPS_F, [{
        "id": "p1", "pickup_date": "2026-12-10", "pickup_time": "10:00",
        "street_address": "A & B St", "destination_address": "Airport <T1>",
        "meter_total": 40.0, "payment_method": "Cash", "tip": 5.0,
        "tip_payment_method": "Cash", "calculated_total": 45.0,
    }], did)

    _login(client, "driver1")
    pdf1 = client.get("/api/report-pdf?from_date=2026-12-10&to_date=2026-12-10")
    assert pdf1.status_code == 200
    assert pdf1.content.startswith(b"%PDF")

    _login(client, "admin1")
    pdf2 = client.get("/api/admin/fleet-report-pdf?from_date=2026-12-10&to_date=2026-12-10")
    assert pdf2.status_code == 200
    assert pdf2.content.startswith(b"%PDF")


def test_username_stripping_and_impersonation_readonly_ui(client):
    # Register & login with whitespace around username
    reg = client.post("/register", data={
        "username": "  spaced_driver  ", "password": "password123", "confirm": "password123",
    }, follow_redirects=False)
    assert reg.status_code == 303
    _sync_csrf(client)
    client.post("/logout")
    _sync_csrf(client)
    login = client.post("/login", data={"username": "spaced_driver ", "password": "password123"}, follow_redirects=False)
    assert login.status_code == 303
    _sync_csrf(client)

    # Impersonation hides writable modal buttons and redirects /setup
    users = main._read_users()
    did = users[0]["id"]
    main._write(main.PROFILE_F, {"driver_name": "Spaced Driver", "pay_mode": "standard"}, did)
    _create_user(client, "admin1", role="admin")
    _login(client, "admin1")
    view_resp = client.post(f"/admin/view/{did}", follow_redirects=False)
    assert view_resp.status_code == 303

    idx = client.get("/")
    assert idx.status_code == 200
    assert "Add Expense" not in idx.text
    assert "Save Shift" not in idx.text

    setup_resp = client.get("/setup", follow_redirects=False)
    assert setup_resp.status_code == 303
    assert setup_resp.headers["location"] == "/"


# ════════════════════════════════════════════════════════════════
# 12. High-Priority Security Hardening Tests (Items #1-#4)
# ════════════════════════════════════════════════════════════════

def test_session_revoked_on_deactivate_delete_and_password_change():
    # Create admin + driver
    admin_client = TestClient(app)
    driver_c1 = TestClient(app)
    driver_c2 = TestClient(app)

    _create_user(admin_client, "admin1", role="admin")
    did = _create_user(admin_client, "driver1", password="oldpassword", role="driver")
    _login(admin_client, "admin1")
    _login(driver_c1, "driver1", password="oldpassword")
    _login(driver_c2, "driver1", password="oldpassword")

    # Both driver sessions work initially
    assert driver_c1.get("/api/pickups").status_code == 200
    assert driver_c2.get("/api/pickups").status_code == 200

    # Changing password in session 1 keeps session 1 alive (refreshed cookie) and revokes session 2
    chg = driver_c1.post("/api/change-password", json={
        "current_password": "oldpassword", "new_password": "newpassword1",
    })
    assert chg.status_code == 200
    _sync_csrf(driver_c1)
    assert driver_c1.get("/api/pickups").status_code == 200
    assert driver_c2.get("/api/pickups").status_code == 401

    # Deactivating driver immediately revokes session 1
    deact = admin_client.post(f"/admin/deactivate/{did}", follow_redirects=False)
    assert deact.status_code == 303
    assert driver_c1.get("/api/pickups").status_code == 401
    assert driver_c1.get("/", follow_redirects=False).status_code == 303

    # Even after reactivating, old pre-deactivation cookie stays invalid (session_version bumped)
    react = admin_client.post(f"/admin/reactivate/{did}", follow_redirects=False)
    assert react.status_code == 303
    assert driver_c1.get("/api/pickups").status_code == 401

    # Re-login works, then password reset revokes the active session
    _login(driver_c1, "driver1", password="newpassword1")
    assert driver_c1.get("/api/pickups").status_code == 200
    rst = admin_client.post(f"/admin/driver/{did}/reset", follow_redirects=False)
    assert rst.status_code == 303
    assert rst.headers["location"] == "/admin"
    stored_tokens = main._read_reset_tokens()
    tok = next(iter(stored_tokens.keys()))
    reset_client = TestClient(app)
    r_post = reset_client.post("/reset-password", data={
        "token": tok, "new_password": "resetpassword2", "new_password2": "resetpassword2",
    }, follow_redirects=False)
    assert r_post.status_code == 303
    assert driver_c1.get("/api/pickups").status_code == 401

    # Deleting user invalidates active session
    _login(driver_c1, "driver1", password="resetpassword2")
    assert driver_c1.get("/api/pickups").status_code == 200
    admin_client.post(f"/admin/deactivate/{did}", follow_redirects=False)
    del_resp = admin_client.post(f"/admin/delete/{did}", follow_redirects=False)
    assert del_resp.status_code == 303
    assert driver_c1.get("/api/pickups").status_code == 401


def test_production_secret_validation_and_fernet_isolation(monkeypatch):
    from cryptography.fernet import Fernet

    # Production refuses missing, default, or short SECRET_KEY
    for bad in ("", "   ", main._INSECURE_DEFAULT_SECRET, "short-secret"):
        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            main._validate_runtime_secrets(secret_key=bad, is_prod=True)

    # Strong key succeeds in production
    main._validate_runtime_secrets(secret_key="a-very-strong-production-secret-key-32bytes", is_prod=True)

    # Invalid AI_FERNET_KEY fails fast instead of silently downgrading
    monkeypatch.setenv("AI_FERNET_KEY", "not-a-valid-fernet-key")
    with pytest.raises(RuntimeError, match="AI_FERNET_KEY"):
        main._validate_runtime_secrets(secret_key="a-very-strong-production-secret-key-32bytes", is_prod=True)
    with pytest.raises(RuntimeError, match="AI_FERNET_KEY"):
        main._get_fernet()

    # Backwards-compatible decryption of legacy SECRET_KEY ciphertext when migrating to AI_FERNET_KEY
    import base64
    import hashlib
    legacy_fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(main._SECRET_KEY.encode("utf-8")).digest()))
    legacy_ct = legacy_fernet.encrypt(b"AIzaLegacyStoredKey").decode("utf-8")
    dedicated_key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("AI_FERNET_KEY", dedicated_key)
    assert _decrypt_key(legacy_ct) == "AIzaLegacyStoredKey"
    new_ct = _encrypt_key("AIzaNewKey")
    assert Fernet(dedicated_key.encode("utf-8")).decrypt(new_ct.encode("utf-8")).decode("utf-8") == "AIzaNewKey"


def test_backup_restore_blocks_path_traversal_and_oversized_uploads(client, monkeypatch, tmp_path):
    _create_user(client, "admin1", role="admin")
    _login(client, "admin1")

    # Path traversal in fleet ZIP restore must be rejected with 400
    for bad_name in ("../pickups.json", "../../escape/pickups.json", "..\\pickups.json", ".hidden/pickups.json"):
        buf = io.BytesIO()
        with zf_mod.ZipFile(buf, "w") as zf:
            zf.writestr(bad_name, "[]")
        resp = client.post("/api/admin/restore/all",
                           files={"file": ("evil.zip", buf.getvalue(), "application/zip")})
        assert resp.status_code == 400, f"Expected 400 for {bad_name}, got {resp.status_code}"

    # Invalid driver_id in users.json is rejected
    buf = io.BytesIO()
    with zf_mod.ZipFile(buf, "w") as zf:
        zf.writestr("users.json", json.dumps([{"id": "../evil", "username": "x"}]))
    resp = client.post("/api/admin/restore/all",
                       files={"file": ("evil_users.zip", buf.getvalue(), "application/zip")})
    assert resp.status_code == 400

    # _local and _blob reject traversal IDs directly
    from fastapi import HTTPException
    for bad_id in ("..", "../outside", "a/b", ".dot", ""):
        if bad_id:
            with pytest.raises(HTTPException) as exc:
                main._local(main.PICKUPS_F, bad_id)
            assert exc.value.status_code == 400
            with pytest.raises(HTTPException) as exc2:
                main._blob("pickups.json", bad_id)
            assert exc2.value.status_code == 400

    # Bounded ZIP uncompressed size (zip bomb protection) -> 413
    monkeypatch.setattr(main, "_MAX_ZIP_UNCOMPRESSED", 200)
    monkeypatch.setattr(main, "_MAX_ZIP_ENTRY_BYTES", 200)
    bomb = io.BytesIO()
    with zf_mod.ZipFile(bomb, "w", zf_mod.ZIP_DEFLATED) as zf:
        zf.writestr("driver123/pickups.json", "[" + ",".join(['{"a":"' + 'x'*50 + '"}']*20) + "]")
    resp = client.post("/api/admin/restore/all",
                       files={"file": ("bomb.zip", bomb.getvalue(), "application/zip")})
    assert resp.status_code == 413

    # Bounded individual JSON upload -> 413
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    monkeypatch.setattr(main, "_MAX_JSON_UPLOAD_BYTES", 100)
    big_json = ("[" + ",".join(['{"x":1}'] * 50) + "]").encode("utf-8")
    resp = client.post("/api/restore/pickups",
                       files={"file": ("big.json", big_json, "application/json")})
    assert resp.status_code == 413


def test_csrf_protection_and_post_only_admin_impersonation():
    # Unauthenticated POST without cookies still returns 401 (ship.sh smoke test compatibility)
    anon = TestClient(app)
    assert anon.post("/api/parse-pickup", json={"text": "x"}).status_code == 401

    # Authenticated session requires valid CSRF token on mutating requests
    c = TestClient(app)
    _create_user(c, "admin1", role="admin")
    did = _create_user(c, "driver1", role="driver")
    _login(c, "admin1")

    # GET /admin/view/{did} is no longer allowed (405)
    assert c.get(f"/admin/view/{did}", follow_redirects=False).status_code == 405

    # Missing CSRF token -> 403
    c.headers.pop("X-CSRF-Token", None)
    assert c.post(f"/admin/view/{did}", follow_redirects=False).status_code == 403
    assert c.post("/api/admin/ai/test", json={"provider": "gemini"}).status_code == 403

    # Wrong CSRF token -> 403
    assert c.post(f"/admin/view/{did}", headers={"X-CSRF-Token": "wrong-token"}, follow_redirects=False).status_code == 403

    # Cross-site Sec-Fetch-Site or Origin -> 403 even with valid CSRF token
    tok = c.cookies.get("txl_csrf")
    assert tok
    assert c.post(
        f"/admin/view/{did}",
        headers={"X-CSRF-Token": tok, "Sec-Fetch-Site": "cross-site"},
        follow_redirects=False,
    ).status_code == 403
    assert c.post(
        f"/admin/view/{did}",
        headers={"X-CSRF-Token": tok, "Origin": "https://evil.example"},
        follow_redirects=False,
    ).status_code == 403

    # Valid HTML form submission with hidden csrf_token field succeeds
    admin_html = c.get("/admin").text
    assert f'name="csrf_token" value="{tok}"' in admin_html
    assert f'action="/admin/view/{did}" method="post"' in admin_html
    ok_resp = c.post(f"/admin/view/{did}", data={"csrf_token": tok}, follow_redirects=False)
    assert ok_resp.status_code == 303


# ════════════════════════════════════════════════════════════════
# 13. Complete CSV / PDF Export & Backup Tests
# ════════════════════════════════════════════════════════════════

def test_csv_export_includes_pickups_expenses_shifts_summary_and_escapes_formulas(client):
    import csv as _csv

    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    main._write(main.PROFILE_F, {"driver_name": "Alex", "pay_mode": "standard"}, did)

    main._write(main.PICKUPS_F, [
        {
            "id": "p1", "pickup_date": "2026-12-10", "pickup_time": "09:15",
            "street_address": "123 Main St", "city": "Austin",
            "customer_name": "=CMD('calc')", "phone_number": "555-0100",
            "destination_address": "Airport", "meter_total": 60.0,
            "payment_method": "Credit", "tip": 10.0, "tip_payment_method": "Credit",
            "tip2": 0.0, "tip2_payment_method": "", "calculated_total": 70.0,
        },
        {
            "id": "p_out", "pickup_date": "2026-12-01", "pickup_time": "08:00",
            "street_address": "Old St", "destination_address": "Old Dest",
            "meter_total": 50.0, "payment_method": "Cash", "tip": 0.0,
            "calculated_total": 50.0,
        },
    ], did)
    main._write(main.EXPENSES_F, [
        {"id": "e1", "date": "2026-12-10", "category": "Fuel", "amount": 25.5, "notes": "+Shell"},
        {"id": "e2", "date": "2026-12-11", "category": "Car Wash", "amount": 15.0, "notes": "Expense-only day"},
        {"id": "e_out", "date": "2026-12-01", "category": "Tolls", "amount": 5.0, "notes": "Outside range"},
    ], did)
    main._write(main.SHIFTS_F, [
        {"id": "s1", "date": "2026-12-10", "start_time": "08:00", "end_time": "16:00",
         "odometer_start": 10000, "odometer_end": 10140, "miles": 140.0, "notes": "@busy"},
        {"id": "s2", "date": "2026-12-12", "start_time": "10:00", "end_time": "12:00",
         "odometer_start": 10140, "odometer_end": 10175, "miles": 35.0, "notes": "Shift-only day"},
    ], did)

    resp = client.get("/api/report/csv?from_date=2026-12-10&to_date=2026-12-12")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]

    rows = list(_csv.reader(io.StringIO(resp.text)))
    assert rows[0][0] == "Date" and rows[0][-1] == "Total"

    # Pickup row present, outside-range pickup excluded, formula neutralized
    pickup_row = rows[1]
    assert pickup_row[0] == "2026-12-10"
    assert pickup_row[4] == "'=CMD('calc')"
    assert "Old St" not in resp.text

    # Expenses section includes both days (including expense-only day) and escapes '+'
    exp_idx = rows.index(["EXPENSES"])
    assert rows[exp_idx + 1] == ["Date", "Category", "Amount", "Notes"]
    assert rows[exp_idx + 2] == ["2026-12-10", "Fuel", "25.5", "'+Shell"]
    assert rows[exp_idx + 3] == ["2026-12-11", "Car Wash", "15.0", "Expense-only day"]
    assert "Outside range" not in resp.text

    # Shifts section includes both shifts (including shift-only day) and computes hours
    sh_idx = rows.index(["SHIFTS"])
    assert rows[sh_idx + 1] == ["Date", "Start Time", "End Time", "Hours", "Odometer Start", "Odometer End", "Miles", "Notes"]
    assert rows[sh_idx + 2] == ["2026-12-10", "08:00", "16:00", "8.0", "10000.0", "10140.0", "140.0", "'@busy"]
    assert rows[sh_idx + 3] == ["2026-12-12", "10:00", "12:00", "2.0", "10140.0", "10175.0", "35.0", "Shift-only day"]

    # Summary section has exact totals (owed = 60/2 + 10 = 40; earnings = 40 - 40.5 = -0.5)
    sum_idx = rows.index(["SUMMARY"])
    summary_map = {r[0]: r[1] for r in rows[sum_idx + 2:]}
    assert summary_map["Pickups"] == "1"
    assert summary_map["Gross Fares"] == "70.0"
    assert summary_map["Total Expenses"] == "40.5"
    assert summary_map["Owed Driver"] == "40.0"
    assert summary_map["Driver Earnings"] == "-0.5"
    assert summary_map["Shift Hours"] == "10.0"
    assert summary_map["Shift Miles"] == "175.0"


def test_report_api_pdfs_and_backups_completeness(client):
    did = _create_user(client, "driver1", role="driver")
    _create_user(client, "admin1", role="admin")
    main._write(main.PROFILE_F, {"driver_name": "Driver One", "pay_mode": "standard"}, did)
    main._write(main.PICKUPS_F, [{
        "id": "p1", "pickup_date": "2026-12-10", "pickup_time": "10:00",
        "street_address": "1st St", "destination_address": "Airport",
        "meter_total": 80.0, "payment_method": "Credit", "tip": 10.0,
        "tip_payment_method": "Credit", "calculated_total": 90.0,
    }], did)
    main._write(main.EXPENSES_F, [
        {"id": "e1", "date": "2026-12-10", "category": "Fuel", "amount": 20.0, "notes": "Chevron"},
        {"id": "e2", "date": "2026-12-11", "category": "Car Wash", "amount": 12.0, "notes": "No rides day"},
    ], did)
    main._write(main.SHIFTS_F, [
        {"id": "s1", "date": "2026-12-10", "start_time": "08:00", "end_time": "14:00", "miles": 110.0, "notes": "Morning"},
        {"id": "s2", "date": "2026-12-12", "start_time": "09:00", "end_time": "11:00", "miles": 30.0, "notes": "Shift only"},
    ], did)
    main._write(main.DEBRIEFS_F, {"day:2026-12-10:2026-12-10": {"text": "Cached"}}, did)

    _login(client, "driver1")

    # /api/report includes pickup day, expense-only day, and shift-only day + shift_summary
    rpt = client.get("/api/report?from_date=2026-12-10&to_date=2026-12-12")
    assert rpt.status_code == 200
    data = rpt.json()
    assert [d["date"] for d in data["days"]] == ["2026-12-10", "2026-12-11", "2026-12-12"]
    assert data["summary"]["expense_total"] == 32.0
    assert data["summary"]["shift_summary"]["total_hours"] == 8.0
    assert data["summary"]["shift_summary"]["total_miles"] == 140.0

    # Driver PDF builds cleanly with summary, shifts, and expense-only/shift-only days
    pdf = client.get("/api/report-pdf?from_date=2026-12-10&to_date=2026-12-12")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")

    # Driver ZIP backup includes all 5 core files and excludes debriefs.json
    bkp = client.get("/api/backup/all")
    assert bkp.status_code == 200
    with zf_mod.ZipFile(io.BytesIO(bkp.content)) as zf:
        names = set(zf.namelist())
        assert names == {"pickups.json", "customers.json", "expenses.json", "shifts.json", "profile.json"}
        assert "debriefs.json" not in names

    # On-screen report & restore refresh JS present
    app_js = client.get("/static/js/app.js").text
    assert "report-shift-bar" in app_js
    assert "type === 'expenses' || type === 'shifts'" in app_js

    # Fleet PDF builds cleanly with Fleet Total row
    _login(client, "admin1")
    fpdf = client.get("/api/admin/fleet-report-pdf?from_date=2026-12-10&to_date=2026-12-12")
    assert fpdf.status_code == 200
    assert fpdf.content.startswith(b"%PDF")


# ════════════════════════════════════════════════════════════════
# 14. Medium-Priority Security Hardening Tests (#6, #7, #8, #10)
# ════════════════════════════════════════════════════════════════

def test_reset_flash_cookie_and_app_base_url(client, monkeypatch):
    _create_user(client, "admin1", role="admin")
    did = _create_user(client, "driver1", role="driver")
    _login(client, "admin1")
    monkeypatch.setenv("APP_BASE_URL", "https://taxilog.example.com/")

    resp = client.post(f"/admin/driver/{did}/reset", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"
    assert "token=" not in resp.headers["location"]

    page = client.get("/admin")
    assert "https://taxilog.example.com/reset-password?token=" in page.text
    # Cleared after single render
    page2 = client.get("/admin")
    assert "https://taxilog.example.com/reset-password?token=" not in page2.text


def test_client_xss_hardening_and_gmaps_json_encoding(client, monkeypatch):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    main._write(main.PROFILE_F, {"driver_name": "Driver", "pay_mode": "standard"}, did)
    monkeypatch.setattr(main, "_GOOGLE_MAPS_KEY", 'abc";alert(1);//')

    idx = client.get("/")
    assert idx.status_code == 200
    assert 'const GMAPS_KEY="abc\\";alert(1);//";' in idx.text

    app_js = client.get("/static/js/app.js").text
    assert ".replace(/'/g,'&#39;')" in app_js
    assert 'data-action="delete-expense"' in app_js
    assert "onclick=\"deleteExpense(" not in app_js
    assert "escapeHtml(p.id)" in app_js


def test_security_headers_and_hsts_gating(client):
    # Plain HTTP local request gets safe headers without HSTS
    r = client.get("/login")
    assert r.status_code == 200
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("referrer-policy") == "no-referrer"
    csp = r.headers.get("content-security-policy", "")
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "script-src" not in csp
    assert "strict-transport-security" not in r.headers

    # HTTPS (via X-Forwarded-Proto) includes HSTS
    r_https = client.get("/login", headers={"X-Forwarded-Proto": "https"})
    assert "max-age=" in r_https.headers.get("strict-transport-security", "")


def test_bcrypt_72_byte_password_guard_keeps_6_char_minimum(client):
    long_pw = "a" * 73
    long_utf8_pw = "é" * 37  # 74 UTF-8 bytes despite 37 chars

    # 6-char password still accepted on register
    ok_reg = client.post("/register", data={
        "username": "sixchar", "password": "abc123", "confirm": "abc123",
    }, follow_redirects=False)
    assert ok_reg.status_code == 303

    # >72 byte password returns clean form error (not 500) on register
    c2 = TestClient(app)
    for pw in (long_pw, long_utf8_pw):
        _sync_csrf(c2)
        r = c2.post("/register", data={"username": "toolong", "password": pw, "confirm": pw})
        assert r.status_code == 200
        assert "72 bytes or fewer" in r.text

    # >72 byte password on login returns clean invalid credentials (not 500)
    _sync_csrf(c2)
    r_login = c2.post("/login", data={"username": "sixchar", "password": long_pw})
    assert r_login.status_code == 200
    assert "Invalid username or password." in r_login.text

    # >72 byte password on /api/change-password returns 400 (not 500)
    _sync_csrf(client)
    r_chg = client.post("/api/change-password", json={"current_password": "abc123", "new_password": long_pw})
    assert r_chg.status_code == 400
    assert "72 bytes" in r_chg.json()["detail"]

    # Direct helper guard
    with pytest.raises(ValueError, match="72 bytes"):
        _hash_pw(long_pw)
    assert main._check_pw(long_pw, _hash_pw("abc123")) is False


# ════════════════════════════════════════════════════════════════
# 15. Effective-Dated Pay History Tests
# ════════════════════════════════════════════════════════════════

def test_pay_history_preserves_past_reports_and_handles_mixed_periods(client):
    did = _create_user(client, "driver1", role="driver")
    _create_user(client, "admin1", role="admin")
    _login(client, "driver1")

    # Start on legacy profile (no pay_history yet) in standard mode
    main._write(main.PROFILE_F, {"driver_name": "Driver One", "pay_mode": "standard"}, did)

    # Record a ride in Dec 2026 (standard): credit meter 100, credit tip 10 -> owed = 50 + 10 = 60, earnings = 60
    # Record a ride in Jan 2027 (will be gate $120): credit meter 100, cash meter 60, credit tip 10 -> owed = 50 + 10 - 120 = -60, earnings = -60 + 60 = 0
    # Record a ride in Feb 2027 (will be commission 40%): credit meter 100, credit tip 10 -> owed = 60 + 10 = 70, earnings = 70
    # Plus an expense-only day on 2027-01-15 of $25
    main._write(main.PICKUPS_F, [
        {
            "id": "p_dec", "pickup_date": "2026-12-20", "pickup_time": "10:00",
            "street_address": "A", "destination_address": "B",
            "meter_total": 100.0, "payment_method": "Credit", "tip": 10.0,
            "tip_payment_method": "Credit", "calculated_total": 110.0,
        },
        {
            "id": "p_jan1", "pickup_date": "2027-01-10", "pickup_time": "10:00",
            "street_address": "A", "destination_address": "B",
            "meter_total": 100.0, "payment_method": "Credit", "tip": 10.0,
            "tip_payment_method": "Credit", "calculated_total": 110.0,
        },
        {
            "id": "p_jan2", "pickup_date": "2027-01-10", "pickup_time": "11:00",
            "street_address": "C", "destination_address": "D",
            "meter_total": 60.0, "payment_method": "Cash", "tip": 0.0,
            "tip_payment_method": "", "calculated_total": 60.0,
        },
        {
            "id": "p_feb", "pickup_date": "2027-02-05", "pickup_time": "10:00",
            "street_address": "E", "destination_address": "F",
            "meter_total": 100.0, "payment_method": "Credit", "tip": 10.0,
            "tip_payment_method": "Credit", "calculated_total": 110.0,
        },
    ], did)
    main._write(main.EXPENSES_F, [
        {"id": "e_jan", "date": "2027-01-15", "category": "Fuel", "amount": 25.0},
    ], did)

    # Switch to Gate $120 effective 2027-01-01 (automatically locks prior standard as 0000-01-01)
    r1 = client.post("/setup", data={
        "driver_name": "Driver One", "pay_mode": "gate", "gate_fee": "120", "effective_date": "2027-01-01",
    }, follow_redirects=False)
    assert r1.status_code == 303

    # Fix a typo on same effective_date (130 -> 120) should not duplicate entry
    client.post("/setup", data={
        "driver_name": "Driver One", "pay_mode": "gate", "gate_fee": "130", "effective_date": "2027-01-01",
    }, follow_redirects=False)
    client.post("/setup", data={
        "driver_name": "Driver One", "pay_mode": "gate", "gate_fee": "120", "effective_date": "2027-01-01",
    }, follow_redirects=False)

    # Switch to Commission 40% effective 2027-02-01
    r2 = client.post("/setup", data={
        "driver_name": "Driver One", "pay_mode": "commission", "company_pct": "40", "effective_date": "2027-02-01",
    }, follow_redirects=False)
    assert r2.status_code == 303

    # Non-pay edit (vehicle update) leaves pay_history intact
    r3 = client.post("/setup", data={
        "driver_name": "Driver One", "vehicle": "Cab #99",
        "pay_mode": "commission", "company_pct": "40", "effective_date": "2027-03-01",
    }, follow_redirects=False)
    assert r3.status_code == 303

    prof = main._read_profile(did)
    assert [h["effective_date"] for h in prof["pay_history"]] == ["0000-01-01", "2027-01-01", "2027-02-01"]
    assert prof["pay_mode"] == "commission" and prof["company_pct"] == 40.0

    # Daily totals reflect the mode active on each specific date (including a 0-pickup date)
    dec_t = client.get("/api/daily-totals?date=2026-12-20").json()
    assert dec_t["pay_mode"] == "standard"
    assert dec_t["owed_driver"] == 60.0 and dec_t["driver_earnings"] == 60.0

    jan_t = client.get("/api/daily-totals?date=2027-01-10").json()
    assert jan_t["pay_mode"] == "gate"
    assert jan_t["owed_driver"] == -60.0 and jan_t["driver_earnings"] == 0.0

    jan_empty = client.get("/api/daily-totals?date=2027-01-12").json()
    assert jan_empty["pay_mode"] == "gate" and jan_empty["owed_driver"] == 0.0

    feb_t = client.get("/api/daily-totals?date=2027-02-05").json()
    assert feb_t["pay_mode"] == "commission"
    assert feb_t["owed_driver"] == 70.0 and feb_t["driver_earnings"] == 70.0

    # Full report across all 3 modes sums each day accurately and subtracts the expense-only day once
    rpt = client.get("/api/report?from_date=2026-12-01&to_date=2027-02-28").json()
    assert rpt["summary"]["pay_mode"] == "mixed"
    assert rpt["summary"]["owed_driver"] == 70.0          # 60 + (-60) + 70
    assert rpt["summary"]["expense_total"] == 25.0
    assert rpt["summary"]["driver_earnings"] == 105.0     # (60 + 0 + 70) - 25

    # CSV and Fleet report match the exact same historical math
    csv_text = client.get("/api/report/csv?from_date=2026-12-01&to_date=2027-02-28").text
    assert "Pay Mode,mixed" in csv_text
    assert "Driver Earnings,105.0" in csv_text

    # Setup page displays Pay Rate History and allows deleting an entry
    setup_html = client.get("/setup").text
    assert "Pay Rate History" in setup_html
    assert "2027-01-01" in setup_html and "2027-02-01" in setup_html

    del_r = client.post("/setup/pay-history/delete", data={"effective_date": "2027-02-01"}, follow_redirects=False)
    assert del_r.status_code == 303
    prof_after = main._read_profile(did)
    assert [h["effective_date"] for h in prof_after["pay_history"]] == ["0000-01-01", "2027-01-01"]
    assert prof_after["pay_mode"] == "gate" and prof_after["gate_fee"] == 120.0

    # Fleet report uses per-day historical rates
    _login(client, "admin1")
    fr = client.get("/api/admin/fleet-report?from_date=2026-12-01&to_date=2027-01-31").json()
    assert fr["summary"]["owed_driver"] == 0.0        # 60 + (-60)
    assert fr["summary"]["driver_earnings"] == 35.0   # (60 + 0) - 25


def test_debrief_cache_preserved_when_future_rate_changes(client):
    did = _create_user(client, "driver1", role="driver")
    _login(client, "driver1")
    _write_ai_settings({"provider": "gemini", "gemini_api_key_encrypted": _encrypt_key("gem-key")})
    main._write(main.PROFILE_F, {"driver_name": "Driver One", "pay_mode": "standard"}, did)
    main._write(main.PICKUPS_F, [{
        "id": "p1", "pickup_date": "2026-12-10", "pickup_time": "10:00",
        "street_address": "1st St", "destination_address": "Airport",
        "meter_total": 80.0, "payment_method": "Credit", "tip": 10.0,
        "tip_payment_method": "Credit", "calculated_total": 90.0,
    }], did)

    with patch("main.ask_ai", return_value="Dec debrief"):
        r1 = client.get("/api/debrief?period=day&local_date=2026-12-10")
        assert r1.status_code == 200 and r1.json()["cached"] is False

        # Add a new pay rate starting 2027-01-01 -> Dec 2026 debrief cache stays valid!
        client.post("/setup", data={
            "driver_name": "Driver One", "pay_mode": "owner", "effective_date": "2027-01-01",
        }, follow_redirects=False)
        r2 = client.get("/api/debrief?period=day&local_date=2026-12-10")
        assert r2.status_code == 200 and r2.json()["cached"] is True

        # Backdate a rate change to 2026-12-01 -> Dec 2026 debrief cache invalidates!
        client.post("/setup", data={
            "driver_name": "Driver One", "pay_mode": "commission", "company_pct": "30", "effective_date": "2026-12-01",
        }, follow_redirects=False)
        r3 = client.get("/api/debrief?period=day&local_date=2026-12-10")
        assert r3.status_code == 200 and r3.json()["cached"] is False






