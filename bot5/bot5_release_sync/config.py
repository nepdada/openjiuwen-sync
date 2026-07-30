"""Bot 5 configuration from environment variables."""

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
    parse_env_bool,
    parse_mirror_map_raw,
    read_token_file,
)
from shared.github_app import GitHubAppCredentials, load_github_app_credentials_from_env

DEFAULT_BOT5_ENV_FILES = (
    "/opt/prowx-deploy/bot5.env",
    "/root/bot5.env",
)
DEFAULT_BOT1_STATE_FILES = (
    "/data/bot1/bot1-state.json",
    "/data/bot1/state.json",
)
DEFAULT_BOT3_STATE_FILES = (
    "/data/bot3/bot3-issue-state.json",
)
DEFAULT_BOT4_STATE_FILES = (
    "/data/bot4/bot4-pr-state.json",
)


@dataclass(frozen=True)
class Bot5Config:
    github_app: GitHubAppCredentials
    mirror_map: MirrorMap
    gitcode_token: str
    gitcode_api: str = "https://gitcode.com/api/v5"
    assets_pattern: str = r".*"
    upload_timeout: float = 1800.0
    page_size: int = 50
    upload_retries: int = 3
    sync_source_packages: bool = False
    require_tag_sha_match: bool = True
    skip_tags_older_than_days: int = 0
    # Temp dir for streamed asset spool files (multi-GB releases).
    tmp_dir: Path = Path("/tmp/bot5-assets")
    # Optional Bot1/Bot3/Bot4 state for release-body issue/PR link rewrite.
    bot1_state_file: Optional[Path] = None
    bot3_state_file: Optional[Path] = None
    bot4_state_file: Optional[Path] = None


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_bot5_env_file(script_dir: Path) -> Optional[Path]:
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    for candidate in (*DEFAULT_BOT5_ENV_FILES, script_dir / "bot5.env", script_dir / ".env"):
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    return None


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


def _load_mirror_map_from_env_only() -> MirrorMap:
    """Load repo pairs from BOT_MIRROR_MAP only (never PROW_CONFIG / prow YAML)."""
    env_raw = os.getenv("BOT_MIRROR_MAP", "").strip()
    if not env_raw:
        raise ValueError("BOT_MIRROR_MAP is required (Bot5 does not read PROW_CONFIG)")
    entries, forks = parse_mirror_map_raw(env_raw)
    if not entries:
        raise ValueError("BOT_MIRROR_MAP must contain at least one github:gitcode mapping")
    return MirrorMap(entries=entries, default=None, github_fork_repos=forks)


def _resolve_optional_state_file(
    env_key: str, defaults: tuple[str, ...]
) -> Optional[Path]:
    """Return a state path only when the file exists (missing → no link rewrite)."""
    explicit = os.getenv(env_key, "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    for candidate in defaults:
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    return None


def load_config(*, env_dir: Optional[Path] = None) -> Bot5Config:
    script_dir = env_dir or Path(__file__).resolve().parents[1]
    env_file = _resolve_bot5_env_file(script_dir)
    if env_file:
        load_env_file_into_os(env_file)

    github_app = load_github_app_credentials_from_env()
    if github_app is None:
        raise ValueError(
            "GitHub App auth required: set GITHUB_APP_ID + private key "
            "(GITHUB_APP_PRIVATE_KEY or GITHUB_APP_PRIVATE_KEY_FILE) "
            "(same App / Secret as Bot0: bot0-github-app)"
        )

    mirror_map = _load_mirror_map_from_env_only()
    gitcode_token = _resolve_gitcode_token()
    if not gitcode_token:
        raise ValueError("set GITCODE_TOKEN or GITCODE_TOKEN_FILE")

    return Bot5Config(
        github_app=github_app,
        mirror_map=mirror_map,
        gitcode_token=gitcode_token,
        gitcode_api=os.getenv("GITCODE_API", "https://gitcode.com/api/v5").strip().rstrip("/")
        or "https://gitcode.com/api/v5",
        assets_pattern=os.getenv("ASSETS_PATTERN", r".*").strip() or r".*",
        upload_timeout=float(os.getenv("UPLOAD_TIMEOUT", "1800") or "1800"),
        page_size=int(os.getenv("PAGE_SIZE", "50") or "50"),
        upload_retries=int(os.getenv("UPLOAD_RETRIES", "3") or "3"),
        sync_source_packages=parse_env_bool(
            os.getenv("SYNC_SOURCE_PACKAGES", ""), default=False
        ),
        require_tag_sha_match=parse_env_bool(
            os.getenv("REQUIRE_TAG_SHA_MATCH", "1"), default=True
        ),
        skip_tags_older_than_days=int(os.getenv("SKIP_TAGS_OLDER_THAN_DAYS", "0") or "0"),
        tmp_dir=Path(
            os.getenv("BOT5_TMP_DIR", "").strip() or "/tmp/bot5-assets"
        ),
        bot1_state_file=_resolve_optional_state_file(
            "BOT1_STATE_FILE", DEFAULT_BOT1_STATE_FILES
        ),
        bot3_state_file=_resolve_optional_state_file(
            "BOT3_STATE_FILE", DEFAULT_BOT3_STATE_FILES
        ),
        bot4_state_file=_resolve_optional_state_file(
            "BOT4_STATE_FILE", DEFAULT_BOT4_STATE_FILES
        ),
    )
