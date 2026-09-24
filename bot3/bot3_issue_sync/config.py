"""Bot 3 configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from shared.config import (
    DEFAULT_GITCODE_TOKEN_FILES,
    MirrorMap,
    first_existing_file,
    load_env_file_into_os,
    load_mirror_map,
    parse_env_bool,
    read_token_file,
    resolve_env_file,
)
from shared.github_app import GitHubAppCredentials, load_github_app_credentials_from_env

from .filters import DEFAULT_SKIP_ISSUE_TYPES

DEFAULT_BOT3_ENV_FILES = (
    "/opt/prowx-deploy/bot3.env",
    "/root/bot3.env",
)
DEFAULT_BOT3_DATA_DIR = "/data/bot3"


@dataclass(frozen=True)
class Bot3Config:
    github_app: Optional[GitHubAppCredentials]
    mirror_map: MirrorMap
    data_dir: Path
    state_file: Path
    host: str
    port: int
    webhook_secret: str
    enable_reopen_sync: bool
    api_retry_attempts: int
    api_timeout_seconds: int
    gitcode_token: str = ""
    gitcode_web_token: str = ""
    gitcode_web_refresh_token: str = ""
    enable_comment_backfill: bool = False
    enable_reverse_state_sync: bool = False
    # Legacy GitCode -> GitHub issue path. The Jenkins architecture is
    # GitHub-authoritative and leaves this disabled.
    enable_gitcode_to_github_sync: bool = False
    github_webhook_secret: str = ""
    ignore_github_actors: frozenset[str] = frozenset()
    github_app_bot_login: str = ""
    # GitCode issue_type titles that must not be created on GitHub.
    skip_issue_types: frozenset[str] = DEFAULT_SKIP_ISSUE_TYPES
    # Optional PR mapping state files for body link rewrite (issue lookup uses Bot3 state).
    bot1_state_file: Optional[Path] = None
    bot4_state_file: Optional[Path] = None
    bot0_state_file: Optional[Path] = None
    webhook_max_concurrent: int = 10
    webhook_queue_max_size: int = 100
    pending_webhook_max: int = 5000
    state_reload_on_save: bool = True
    state_pretty_json: bool = False
    deferred_retry_base_seconds: float = 1.0
    deferred_retry_max_seconds: float = 60.0
    deferred_retry_max_attempts: int = 20
    # GitCode quota (HTTP 429, or 500 wrapping error_code 429): wait this long
    # before draining the durable pending again. Does not count toward abandon.
    rate_limit_retry_seconds: float = 3600.0
    # Ceiling on the total quota wait, so a permanently throttled token cannot
    # pin the pending store forever. 0 disables the ceiling.
    rate_limit_max_wait_seconds: float = 3 * 24 * 3600.0
    # Background re-drain so peer-visible / resurrected-safe pendings do not stall
    # when no new webhook arrives. 0 disables the loop (tests).
    pending_drain_interval_seconds: float = 10.0
    log_verbose: bool = False
    # Drop comment mappings for issues closed longer than this many days (0=off).
    comment_prune_retention_days: int = 90
    comment_prune_interval_seconds: float = 3600.0


def _resolve_gitcode_token() -> str:
    token = os.getenv("GITCODE_TOKEN", "").strip()
    if not token:
        token = os.getenv("GITCODE_ACCESS_TOKEN", "").strip()
    if not token:
        token = read_token_file(
            os.getenv("GITCODE_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITCODE_TOKEN_FILES)
        )
    return token


DEFAULT_GITCODE_WEB_TOKEN_FILES = (
    "/opt/prowx-secrets/bot3-gitcode-web-token",
    "/opt/prowx-secrets/bot3-gitcode-web-token/access_token",
)
DEFAULT_GITCODE_WEB_REFRESH_FILES = (
    "/opt/prowx-secrets/bot3-gitcode-web-refresh-token",
    "/opt/prowx-secrets/bot3-gitcode-web-token/refresh_token",
)


def _resolve_gitcode_web_token() -> str:
    token = os.getenv("GITCODE_WEB_TOKEN", "").strip()
    if token:
        return token
    return read_token_file(
        os.getenv("GITCODE_WEB_TOKEN_FILE", "").strip()
        or first_existing_file(DEFAULT_GITCODE_WEB_TOKEN_FILES)
    )


def _resolve_gitcode_web_refresh_token() -> str:
    token = os.getenv("GITCODE_WEB_REFRESH_TOKEN", "").strip()
    if token:
        return token
    return read_token_file(
        os.getenv("GITCODE_WEB_REFRESH_TOKEN_FILE", "").strip()
        or first_existing_file(DEFAULT_GITCODE_WEB_REFRESH_FILES)
    )


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_bot3_env_file(script_dir: Path) -> Optional[Path]:
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    for candidate in (*DEFAULT_BOT3_ENV_FILES, script_dir / "bot3.env", script_dir / ".env"):
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    found = resolve_env_file(script_dir)
    return found if found and _safe_is_file(found) else None


def _resolve_data_dir() -> Path:
    data_dir = os.getenv("BOT3_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir)
    return Path(DEFAULT_BOT3_DATA_DIR)


def _resolve_state_file(data_dir: Path) -> Path:
    return data_dir / "bot3-issue-state.json"


def _optional_state_file(env_name: str) -> Optional[Path]:
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return None
    return Path(raw)


DEFAULT_GITHUB_WEBHOOK_SECRET_FILES = (
    "/opt/prowx-secrets/github-webhook-secret",
    "/opt/prowx-secrets/github-webhook-secret/token",
)


def _resolve_github_webhook_secret() -> str:
    """GitHub webhook HMAC secret — same host file as Bot1 (`github-webhook-secret`)."""
    secret = os.getenv("BOT3_GITHUB_WEBHOOK_SECRET", "").strip()
    if secret:
        return secret
    return read_token_file(
        os.getenv("BOT3_GITHUB_WEBHOOK_SECRET_FILE", "").strip()
        or first_existing_file(DEFAULT_GITHUB_WEBHOOK_SECRET_FILES)
    )


def load_config(
    *,
    env_dir: Optional[Path] = None,
    require_github_app: bool = True,
) -> Bot3Config:
    script_dir = env_dir or Path(__file__).resolve().parents[1]
    env_file = _resolve_bot3_env_file(script_dir)
    if env_file:
        load_env_file_into_os(env_file)

    mirror_map = load_mirror_map()

    github_app = load_github_app_credentials_from_env()
    if github_app is None and require_github_app:
        raise ValueError(
            "GitHub App auth required: set GITHUB_APP_ID + private key "
            "(GITHUB_APP_PRIVATE_KEY or GITHUB_APP_PRIVATE_KEY_FILE)"
        )

    if not mirror_map.entries and mirror_map.default is None:
        raise ValueError("BOT_MIRROR_MAP or GITCODE_OWNER/GITCODE_REPO is required")

    data_dir = _resolve_data_dir()

    skip_raw = os.getenv("BOT3_SKIP_ISSUE_TYPES")
    if skip_raw is None:
        skip_issue_types = DEFAULT_SKIP_ISSUE_TYPES
    else:
        skip_issue_types = frozenset(
            part.strip() for part in skip_raw.split(",") if part.strip()
        )

    from .logutil import configure_log_verbose

    log_verbose = parse_env_bool(os.getenv("BOT3_LOG_VERBOSE", ""), default=False)
    configure_log_verbose(verbose=log_verbose)

    return Bot3Config(
        github_app=github_app,
        mirror_map=mirror_map,
        data_dir=data_dir,
        state_file=_resolve_state_file(data_dir),
        host=os.getenv("BOT3_HOST", "0.0.0.0").strip() or "0.0.0.0",
        port=int(os.getenv("BOT3_PORT", "8080")),
        webhook_secret=os.getenv("BOT3_WEBHOOK_SECRET", "").strip(),
        enable_reopen_sync=parse_env_bool(
            os.getenv("BOT3_ENABLE_REOPEN_SYNC", ""), default=True
        ),
        api_retry_attempts=int(os.getenv("BOT3_API_RETRY_ATTEMPTS", "3")),
        api_timeout_seconds=int(os.getenv("BOT3_API_TIMEOUT_SECONDS", "60")),
        gitcode_token=_resolve_gitcode_token(),
        gitcode_web_token=_resolve_gitcode_web_token(),
        gitcode_web_refresh_token=_resolve_gitcode_web_refresh_token(),
        enable_comment_backfill=parse_env_bool(
            os.getenv("BOT3_ENABLE_COMMENT_BACKFILL", ""), default=False
        ),
        enable_reverse_state_sync=parse_env_bool(
            os.getenv("BOT3_ENABLE_REVERSE_STATE_SYNC", ""), default=False
        ),
        enable_gitcode_to_github_sync=parse_env_bool(
            os.getenv("BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC", ""), default=False
        ),
        github_webhook_secret=_resolve_github_webhook_secret(),
        ignore_github_actors=frozenset(
            actor.strip()
            for actor in os.getenv("BOT3_IGNORE_GITHUB_ACTORS", "").split(",")
            if actor.strip()
        ),
        github_app_bot_login=os.getenv("BOT3_GITHUB_APP_BOT_LOGIN", "").strip(),
        skip_issue_types=skip_issue_types,
        bot1_state_file=_optional_state_file("BOT3_BOT1_STATE_FILE"),
        bot4_state_file=_optional_state_file("BOT3_BOT4_STATE_FILE"),
        bot0_state_file=_optional_state_file("BOT3_BOT0_STATE_FILE"),
        webhook_max_concurrent=max(
            1, int(os.getenv("BOT3_WEBHOOK_MAX_CONCURRENT", "10"))
        ),
        webhook_queue_max_size=max(
            1, int(os.getenv("BOT3_WEBHOOK_QUEUE_MAX_SIZE", "100"))
        ),
        pending_webhook_max=max(
            1, int(os.getenv("BOT3_PENDING_WEBHOOK_MAX", "5000"))
        ),
        state_reload_on_save=parse_env_bool(
            os.getenv("BOT3_STATE_RELOAD_ON_SAVE", ""), default=True
        ),
        state_pretty_json=parse_env_bool(
            os.getenv("BOT3_STATE_PRETTY_JSON", ""), default=False
        ),
        deferred_retry_base_seconds=max(
            0.05, float(os.getenv("BOT3_DEFERRED_RETRY_BASE_SECONDS", "1") or "1")
        ),
        deferred_retry_max_seconds=max(
            0.05, float(os.getenv("BOT3_DEFERRED_RETRY_MAX_SECONDS", "60") or "60")
        ),
        deferred_retry_max_attempts=max(
            1, int(os.getenv("BOT3_DEFERRED_RETRY_MAX_ATTEMPTS", "20") or "20")
        ),
        rate_limit_retry_seconds=max(
            1.0,
            float(os.getenv("BOT3_RATE_LIMIT_RETRY_SECONDS", "3600") or "3600"),
        ),
        rate_limit_max_wait_seconds=max(
            0.0,
            float(
                os.getenv("BOT3_RATE_LIMIT_MAX_WAIT_SECONDS", "259200") or "259200"
            ),
        ),
        log_verbose=log_verbose,
        comment_prune_retention_days=max(
            0, int(os.getenv("BOT3_COMMENT_PRUNE_RETENTION_DAYS", "90") or "90")
        ),
        comment_prune_interval_seconds=max(
            0.0,
            float(os.getenv("BOT3_COMMENT_PRUNE_INTERVAL_SECONDS", "3600") or "3600"),
        ),
    )
