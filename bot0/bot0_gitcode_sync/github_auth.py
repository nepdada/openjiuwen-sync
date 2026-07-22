"""Resolve GitHub tokens for Bot 0 (App installation token or PAT)."""

from __future__ import annotations

from typing import Optional, TYPE_CHECKING

from shared.github_app import GitHubAppAuth
from shared.logging.console import log

if TYPE_CHECKING:
    from bot0_gitcode_sync.config import Bot0Config

_APP_AUTH: Optional[GitHubAppAuth] = None
_APP_AUTH_KEY: str = ""


def _app_auth_for(config: "Bot0Config") -> Optional[GitHubAppAuth]:
    global _APP_AUTH, _APP_AUTH_KEY
    creds = config.github_app
    if creds is None:
        return None
    key = (
        f"{creds.app_id}|{creds.installation_id}|{creds.account_login}|"
        f"{hash(creds.private_key_pem)}"
    )
    if _APP_AUTH is not None and _APP_AUTH_KEY == key:
        return _APP_AUTH
    if _APP_AUTH is not None:
        _APP_AUTH.close()
    _APP_AUTH = GitHubAppAuth(creds)
    _APP_AUTH_KEY = key
    log(
        "bot0",
        f"github auth=app app_id={creds.app_id} "
        f"installation_id={creds.installation_id or '(resolve)'} "
        f"account={creds.account_login or '-'} "
        f"(openjiuwen-release-bot)",
    )
    return _APP_AUTH


def resolve_github_token(config: "Bot0Config") -> str:
    """Return a current GitHub token for upstream (main) repo API/git."""
    app_auth = _app_auth_for(config)
    if app_auth is not None:
        return app_auth.get_token()
    return config.github_token
