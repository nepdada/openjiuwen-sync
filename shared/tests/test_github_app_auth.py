"""Tests for GitHub App installation token minting."""

from __future__ import annotations

from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from shared.github_app.auth import GitHubAppAuth, GitHubAppCredentials


def _rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


def test_get_token_mints_and_caches() -> None:
    pem = _rsa_pem()
    http = MagicMock()
    mint = MagicMock()
    mint.status_code = 201
    mint.raise_for_status = MagicMock()
    mint.json.return_value = {
        "token": "ghs_test_token",
        "expires_at": "2023-11-14T22:20:00Z",  # ~now for clock below
    }
    http.post.return_value = mint

    clock = {"t": 1_700_000_000.0}  # 2023-11-14 22:13:20 UTC

    auth = GitHubAppAuth(
        GitHubAppCredentials(app_id="12345", private_key_pem=pem, installation_id="99"),
        http_client=http,
        time_fn=lambda: clock["t"],
    )
    assert auth.get_token() == "ghs_test_token"
    assert auth.get_token() == "ghs_test_token"
    assert http.post.call_count == 1
    path = http.post.call_args.args[0]
    assert path.endswith("/app/installations/99/access_tokens")
    # App JWT must be RS256 and iss=app_id
    auth_header = http.post.call_args.kwargs["headers"]["Authorization"]
    assert auth_header.startswith("Bearer ")
    decoded = jwt.decode(
        auth_header.removeprefix("Bearer "),
        options={"verify_signature": False},
        algorithms=["RS256"],
    )
    assert decoded["iss"] == "12345"

    # Past skew relative to expires_at → refresh
    clock["t"] = 1_700_000_300.0
    mint.json.return_value = {
        "token": "ghs_refreshed",
        "expires_at": "2099-06-01T00:00:00Z",
    }
    assert auth.get_token() == "ghs_refreshed"
    assert http.post.call_count == 2


def test_get_token_valid_for_remints_when_remaining_lifetime_is_too_short() -> None:
    pem = _rsa_pem()
    http = MagicMock()
    mint = MagicMock()
    mint.status_code = 201
    mint.raise_for_status = MagicMock()
    mint.json.return_value = {
        "token": "ghs_short",
        "expires_at": "2023-11-14T22:20:00Z",  # 400s after clock below
    }
    http.post.return_value = mint
    clock = {"t": 1_700_000_000.0}  # 2023-11-14 22:13:20 UTC

    auth = GitHubAppAuth(
        GitHubAppCredentials(app_id="12345", private_key_pem=pem, installation_id="99"),
        http_client=http,
        time_fn=lambda: clock["t"],
    )
    assert auth.get_token() == "ghs_short"
    mint.json.return_value = {
        "token": "ghs_long_upload",
        "expires_at": "2099-06-01T00:00:00Z",
    }
    # Remaining ~400s is past the 120s skew, but not enough for a 30min upload.
    assert auth.get_token(valid_for=1800) == "ghs_long_upload"
    assert http.post.call_count == 2


def test_get_token_valid_for_keeps_cache_when_lifetime_covers_request() -> None:
    pem = _rsa_pem()
    http = MagicMock()
    mint = MagicMock()
    mint.status_code = 201
    mint.raise_for_status = MagicMock()
    mint.json.return_value = {
        "token": "ghs_fresh",
        "expires_at": "2099-06-01T00:00:00Z",
    }
    http.post.return_value = mint
    clock = {"t": 1_700_000_000.0}

    auth = GitHubAppAuth(
        GitHubAppCredentials(app_id="12345", private_key_pem=pem, installation_id="99"),
        http_client=http,
        time_fn=lambda: clock["t"],
    )
    assert auth.get_token() == "ghs_fresh"
    assert auth.get_token(valid_for=1800) == "ghs_fresh"
    assert http.post.call_count == 1


def test_invalidate_forces_next_get_token_to_remint() -> None:
    pem = _rsa_pem()
    http = MagicMock()
    mint = MagicMock()
    mint.status_code = 201
    mint.raise_for_status = MagicMock()
    mint.json.return_value = {
        "token": "ghs_one",
        "expires_at": "2099-06-01T00:00:00Z",
    }
    http.post.return_value = mint
    auth = GitHubAppAuth(
        GitHubAppCredentials(app_id="12345", private_key_pem=pem, installation_id="99"),
        http_client=http,
        time_fn=lambda: 1_700_000_000.0,
    )
    assert auth.get_token() == "ghs_one"
    auth.invalidate()
    mint.json.return_value = {
        "token": "ghs_two",
        "expires_at": "2099-07-01T00:00:00Z",
    }
    assert auth.get_token() == "ghs_two"
    assert http.post.call_count == 2


def test_resolve_installation_from_account() -> None:
    pem = _rsa_pem()
    http = MagicMock()
    org = MagicMock()
    org.status_code = 200
    org.raise_for_status = MagicMock()
    org.json.return_value = {"id": 777}
    mint = MagicMock()
    mint.raise_for_status = MagicMock()
    mint.json.return_value = {"token": "ghs_x", "expires_at": "2099-01-01T00:00:00Z"}
    http.get.return_value = org
    http.post.return_value = mint

    auth = GitHubAppAuth(
        GitHubAppCredentials(
            app_id="1",
            private_key_pem=pem,
            installation_id="",
            account_login="openJiuwen-ai",
        ),
        http_client=http,
    )
    assert auth.get_token() == "ghs_x"
    assert http.get.call_args.args[0] == "/orgs/openJiuwen-ai/installation"


def test_multiple_installations_require_explicit_id() -> None:
    pem = _rsa_pem()
    http = MagicMock()
    listing = MagicMock()
    listing.raise_for_status = MagicMock()
    listing.json.return_value = [
        {"id": 1, "account": {"login": "a"}},
        {"id": 2, "account": {"login": "b"}},
    ]
    http.get.return_value = listing
    auth = GitHubAppAuth(
        GitHubAppCredentials(app_id="1", private_key_pem=pem),
        http_client=http,
    )
    with pytest.raises(ValueError, match="multiple"):
        auth.resolve_installation_id()
