"""Secret redaction patterns."""

from __future__ import annotations

from app.security.redaction import REDACTED, redact, redact_headers


def test_bearer_token_redacted():
    text = redact("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc")
    assert "eyJhbGciOiJIUzI1NiJ9.abc" not in text
    assert REDACTED in text


def test_api_key_redacted():
    assert "sk-abcdef123456" not in redact("api_key=sk-abcdef123456")
    assert "hunter2secret" not in redact('password: "hunter2secret"')


def test_cookie_redacted():
    text = redact("Cookie: session=abc123def456; theme=dark")
    assert "abc123def456" not in text


def test_jwt_redacted():
    text = redact("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature")
    assert "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature" not in text


def test_redact_headers():
    headers = {"Authorization": "Bearer secret", "Accept": "application/json", "Cookie": "a=b"}
    result = redact_headers(headers)
    assert result["Authorization"] == REDACTED
    assert result["Cookie"] == REDACTED
    assert result["Accept"] == "application/json"
