from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.api.auth import WebAuthenticator, hash_password
from ai_quant_assistant.config import Settings


def _auth_settings(tmp_path: Path, password: str) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        artifact_dir=tmp_path / "artifacts",
        cache_dir=tmp_path / "cache",
        duckdb_path=tmp_path / "data" / "catalog.duckdb",
        web_username="admin",
        web_password=password,
        web_session_secret="test-session-secret-0123456789abcdef",
    )


def test_scrypt_password_hash_verifies_and_rejects_wrong_or_malformed(tmp_path: Path) -> None:
    encoded = hash_password("s3cr3t-pass!")
    assert encoded.startswith("scrypt$")
    assert "s3cr3t-pass!" not in encoded

    auth = WebAuthenticator(_auth_settings(tmp_path, encoded))
    assert auth.verify_credentials("admin", "s3cr3t-pass!") is True
    assert auth.verify_credentials("admin", "wrong-pass") is False
    assert auth.verify_credentials("other", "s3cr3t-pass!") is False

    malformed = WebAuthenticator(_auth_settings(tmp_path, "scrypt$bad$format"))
    assert malformed.verify_credentials("admin", "scrypt$bad$format") is False


def test_plaintext_password_remains_backwards_compatible(tmp_path: Path) -> None:
    auth = WebAuthenticator(_auth_settings(tmp_path, "legacy-plain"))
    assert auth.verify_credentials("admin", "legacy-plain") is True
    assert auth.verify_credentials("admin", "other") is False


def test_login_with_scrypt_hash_sets_httponly_lax_cookie(tmp_path: Path) -> None:
    encoded = hash_password("strong-pass-123")
    app = create_app(_auth_settings(tmp_path, encoded))
    app.state.database.initialize()
    client = TestClient(app, follow_redirects=False)

    response = client.post(
        "/login",
        data={"username": "admin", "password": "strong-pass-123", "next": "/"},
    )
    assert response.status_code == 303
    set_cookie = response.headers.get("set-cookie", "").lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
