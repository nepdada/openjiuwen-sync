"""GitHub App JWT + installation access token helper."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import jwt

from shared.logging.console import log

# Installation tokens last ~1h; refresh a few minutes early.
_TOKEN_REFRESH_SKEW_SECONDS = 120
_JWT_LIFETIME_SECONDS = 540  # GitHub allows max 10 minutes
_API = "https://api.github.com"


@dataclass(frozen=True)
class GitHubAppCredentials:
    app_id: str
    private_key_pem: str
    installation_id: str = ""
    # When installation_id is empty, resolve via org/user login (e.g. openJiuwen-ai).
    account_login: str = ""


class GitHubAppAuth:
    """Mint and cache GitHub App installation tokens."""

    def __init__(
        self,
        credentials: GitHubAppCredentials,
        *,
        http_client: Optional[httpx.Client] = None,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._creds = credentials
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(
            base_url=_API,
            timeout=30.0,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        self._time = time_fn
        self._lock = threading.Lock()
        self._token = ""
        self._expires_at = 0.0
        self._installation_id = str(credentials.installation_id or "").strip()

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def invalidate(self) -> None:
        """Drop the cached installation token so the next ``get_token`` remints."""
        with self._lock:
            self._token = ""
            self._expires_at = 0.0

    def get_token(self, *, valid_for: float = 0.0) -> str:
        """Return a cached installation token, reminting when remaining life is too short.

        ``valid_for`` is the upcoming request duration in seconds (e.g. a large
        release upload). The token is refreshed when remaining lifetime is at
        most ``max(skew, valid_for)``.
        """
        with self._lock:
            now = self._time()
            skew = max(_TOKEN_REFRESH_SKEW_SECONDS, float(valid_for or 0.0))
            if self._token and now < self._expires_at - skew:
                return self._token
            token, expires_at = self._mint_installation_token()
            self._token = token
            self._expires_at = expires_at
            return self._token

    def _app_jwt(self) -> str:
        now = int(self._time())
        payload = {
            "iat": now - 60,
            "exp": now + _JWT_LIFETIME_SECONDS,
            "iss": str(self._creds.app_id).strip(),
        }
        return jwt.encode(payload, self._creds.private_key_pem, algorithm="RS256")

    def _app_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._app_jwt()}"}

    def resolve_installation_id(self) -> str:
        if self._installation_id:
            return self._installation_id
        login = (self._creds.account_login or "").strip()
        if login:
            response = self._http.get(
                f"/orgs/{login}/installation",
                headers=self._app_headers(),
            )
            if response.status_code == 404:
                response = self._http.get(
                    f"/users/{login}/installation",
                    headers=self._app_headers(),
                )
            response.raise_for_status()
            data = response.json()
            iid = str(data.get("id") or "").strip()
            if not iid:
                raise ValueError(f"GitHub App installation id missing for account={login!r}")
            self._installation_id = iid
            log("github-app", f"resolved installation_id={iid} account={login}")
            return iid

        response = self._http.get("/app/installations", headers=self._app_headers())
        response.raise_for_status()
        items = response.json()
        if not isinstance(items, list) or not items:
            raise ValueError(
                "GITHUB_APP_INSTALLATION_ID is required "
                "(or set GITHUB_APP_ACCOUNT to an org/user where the App is installed)"
            )
        if len(items) > 1:
            accounts = [
                str((item.get("account") or {}).get("login") or "?") for item in items
            ]
            raise ValueError(
                "multiple GitHub App installations found; set GITHUB_APP_INSTALLATION_ID "
                f"or GITHUB_APP_ACCOUNT. accounts={accounts}"
            )
        iid = str(items[0].get("id") or "").strip()
        if not iid:
            raise ValueError("GitHub App installation list returned empty id")
        self._installation_id = iid
        log("github-app", f"resolved sole installation_id={iid}")
        return iid

    def _mint_installation_token(self) -> tuple[str, float]:
        installation_id = self.resolve_installation_id()
        response = self._http.post(
            f"/app/installations/{installation_id}/access_tokens",
            headers=self._app_headers(),
        )
        response.raise_for_status()
        data = response.json()
        token = str(data.get("token") or "").strip()
        if not token:
            raise ValueError("GitHub App installation token response missing token")
        expires_at = _parse_expires_at(data, fallback=self._time() + 3600)
        log(
            "github-app",
            f"minted installation token installation_id={installation_id} "
            f"expires_at={expires_at:.0f}",
        )
        return token, expires_at


def _parse_expires_at(data: dict[str, Any], *, fallback: float) -> float:
    raw = data.get("expires_at")
    if not raw:
        return fallback
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        from datetime import datetime

        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return fallback


def load_github_app_credentials_from_env() -> Optional[GitHubAppCredentials]:
    """Return credentials when App ID + private key are configured; else None."""
    import os

    from shared.config.env import first_existing_file, read_token_file

    app_id = os.getenv("GITHUB_APP_ID", "").strip()
    if not app_id:
        return None

    pem = os.getenv("GITHUB_APP_PRIVATE_KEY", "").strip()
    if pem and "\\n" in pem:
        pem = pem.replace("\\n", "\n")
    if not pem:
        key_file = os.getenv("GITHUB_APP_PRIVATE_KEY_FILE", "").strip() or first_existing_file(
            (
                "/secrets/github-app/private-key.pem",
                "/secrets/github-app/key.pem",
            )
        )
        pem = read_token_file(key_file)
        # Also try Path.read_text when file is PEM (read_token_file strips fine)
        if not pem and key_file and Path(key_file).is_file():
            pem = Path(key_file).read_text(encoding="utf-8").strip()

    if not pem:
        raise ValueError(
            "GITHUB_APP_ID is set but private key is missing "
            "(GITHUB_APP_PRIVATE_KEY or GITHUB_APP_PRIVATE_KEY_FILE)"
        )
    if "BEGIN" not in pem:
        raise ValueError("GitHub App private key does not look like a PEM file")

    return GitHubAppCredentials(
        app_id=app_id,
        private_key_pem=pem if pem.endswith("\n") else pem + "\n",
        installation_id=os.getenv("GITHUB_APP_INSTALLATION_ID", "").strip(),
        account_login=os.getenv("GITHUB_APP_ACCOUNT", "").strip(),
    )
