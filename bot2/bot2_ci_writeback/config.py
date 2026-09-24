"""Bot 2 configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bot2_ci_writeback.scanner.ci_comment import (
    SYNC_MODE_DENYLIST,
    normalize_sync_mode,
)
from shared.config import (
    DEFAULT_GITHUB_TOKEN_FILES,
    DEFAULT_GITCODE_TOKEN_FILES,
    MirrorMap,
    first_existing_file,
    load_env_file_into_os,
    load_mirror_map,
    read_token_file,
    resolve_env_file,
    resolve_gitcode_branch_token,
)
from shared.github_app import GitHubAppCredentials, load_github_app_credentials_from_env

DEFAULT_BOT2_ENV_FILES = (
    "/opt/prowx-deploy/bot2.env",
    "/root/bot2.env",
)
DEFAULT_BOT2_DATA_DIR = "/data/bot2"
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
class Bot2Config:
    github_token: str
    gitcode_token: str
    gitcode_branch_token: str
    mirror_map: MirrorMap
    state_file: Path
    poll_interval_seconds: float
    writeback_retry_attempts: int
    pending_max_attempts: int
    enable_check_run: bool
    enable_cleanup: bool
    bot1_state_file: Optional[Path]
    bot3_state_file: Optional[Path]
    bot4_state_file: Optional[Path]
    listen_host: str
    listen_port: int
    webhook_secret: str
    comment_sync_mode: str = SYNC_MODE_DENYLIST
    enable_github_comment_sync: bool = False
    # Legacy GitCode -> GitHub comments/CI/labels. Jenkins one-way mode keeps
    # this disabled so GitHub remains the sole source of truth.
    enable_gitcode_to_github_sync: bool = False
    reconcile_interval_seconds: float = 900.0
    github_webhook_secret: str = ""
    github_bot_logins: frozenset[str] = frozenset()
    github_app: Optional[GitHubAppCredentials] = None
    # Positive: keep only the newest N GitCode/GitHub comments (and reviews)
    # per PR; also bounds discussion pagination to 1 page. 0: unlimited.
    max_comments_per_pr: int = 10
    # Positive: on full reconcile, compact any leftover fat cleaned_up rows.
    # Tombstones themselves are kept forever so webhooks keep skipping.
    # 0 disables that compact pass (mark_cleaned_up still compacts immediately).
    state_prune_retention_days: int = 30
    # Optional token used only when reverse-posting bare ``ci-pipeline`` /
    # ``ci-pipeline-enterprise`` to GitCode.
    # Env: ``CI-PIPELINE-TOKEN`` (or ``CI_PIPELINE_TOKEN`` / ``CI_PIPELINE_TOKEN_FILE``).
    ci_pipeline_token: str = ""

    @property
    def dedup_file(self) -> Path:
        return self.state_file.parent / "bot2-dedup.json"

    @property
    def pending_file(self) -> Path:
        return self.state_file.parent / "bot2-pending.json"

    @property
    def uses_github_app(self) -> bool:
        return self.github_app is not None


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_bot2_env_file(script_dir: Path) -> Optional[Path]:
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    for candidate in (*DEFAULT_BOT2_ENV_FILES, script_dir / "bot2.env", script_dir / ".env"):
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    found = resolve_env_file(script_dir)
    return found if found and _safe_is_file(found) else None


def _resolve_state_file() -> Path:
    data_dir = os.getenv("BOT2_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "bot2-state.json"
    return Path(os.getenv("BOT2_STATE_FILE", "data/bot2-state.json"))


def resolve_probe_state_file() -> Path:
    """Writable probe state path (isolated from production bot2-state.json)."""
    explicit = os.getenv("BOT2_PROBE_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    data_dir = os.getenv("BOT2_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "bot2-probe-state.json"
    return Path("data/bot2-probe-state.json")


def _resolve_bot1_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT1_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    for candidate in DEFAULT_BOT1_STATE_FILES:
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    return None


def _resolve_bot3_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT3_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    for candidate in DEFAULT_BOT3_STATE_FILES:
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    return None


def _resolve_bot4_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT4_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    for candidate in DEFAULT_BOT4_STATE_FILES:
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    return None


def _default_github_app_account(mirror_map: MirrorMap) -> str:
    """Prefer the first mapped GitHub org as App installation account."""
    repos = mirror_map.mapped_github_repos()
    if not repos:
        return ""
    return repos[0].split("/", 1)[0]


def load_config(*, env_dir: Optional[Path] = None) -> Bot2Config:
    script_dir = env_dir or Path(__file__).resolve().parents[1]
    env_file = _resolve_bot2_env_file(script_dir)
    if env_file:
        load_env_file_into_os(env_file)

    mirror_map = load_mirror_map()

    github_app = load_github_app_credentials_from_env()
    if github_app is not None and not github_app.installation_id and not github_app.account_login:
        account = os.getenv("GITHUB_APP_ACCOUNT", "").strip() or _default_github_app_account(
            mirror_map
        )
        if account:
            github_app = GitHubAppCredentials(
                app_id=github_app.app_id,
                private_key_pem=github_app.private_key_pem,
                installation_id=github_app.installation_id,
                account_login=account,
            )

    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    if not github_token:
        github_token = read_token_file(
            os.getenv("GITHUB_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_TOKEN_FILES)
        )

    gitcode_token = os.getenv("GITCODE_ACCESS_TOKEN", "").strip()
    if not gitcode_token:
        gitcode_token = read_token_file(
            os.getenv("GITCODE_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITCODE_TOKEN_FILES)
        )

    if github_app is None and not github_token:
        raise ValueError(
            "GitHub auth required: set GITHUB_APP_ID + private key, "
            "or GITHUB_TOKEN / GITHUB_TOKEN_FILE"
        )
    if not gitcode_token:
        raise ValueError("GITCODE_ACCESS_TOKEN or GITCODE_TOKEN_FILE is required")
    if not mirror_map.entries and mirror_map.default is None:
        raise ValueError("BOT_MIRROR_MAP or GITCODE_OWNER/GITCODE_REPO is required")

    bot_logins_raw = os.getenv("BOT2_GITHUB_BOT_LOGINS", "").strip()
    github_bot_logins = frozenset(
        part.strip() for part in bot_logins_raw.split(",") if part.strip()
    )

    ci_pipeline_token = (
        os.getenv("CI-PIPELINE-TOKEN", "").strip()
        or os.getenv("CI_PIPELINE_TOKEN", "").strip()
        or read_token_file(os.getenv("CI_PIPELINE_TOKEN_FILE", "").strip())
    )

    return Bot2Config(
        github_token=github_token,
        gitcode_token=gitcode_token,
        gitcode_branch_token=resolve_gitcode_branch_token(fallback=gitcode_token),
        mirror_map=mirror_map,
        state_file=_resolve_state_file(),
        poll_interval_seconds=float(os.getenv("BOT2_POLL_INTERVAL_SECONDS", "60")),
        writeback_retry_attempts=int(os.getenv("BOT2_WRITEBACK_RETRY_ATTEMPTS", "3")),
        pending_max_attempts=int(os.getenv("BOT2_PENDING_MAX_ATTEMPTS", "10")),
        enable_check_run=_env_bool("BOT2_ENABLE_CHECK_RUN", False),
        enable_cleanup=_env_bool("BOT2_ENABLE_CLEANUP", True),
        bot1_state_file=_resolve_bot1_state_file(),
        bot3_state_file=_resolve_bot3_state_file(),
        bot4_state_file=_resolve_bot4_state_file(),
        listen_host=os.getenv("BOT2_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0",
        listen_port=int(os.getenv("BOT2_LISTEN_PORT", "8081")),
        webhook_secret=os.getenv("GITCODE_WEBHOOK_SECRET", "").strip(),
        comment_sync_mode=normalize_sync_mode(
            os.getenv("BOT2_COMMENT_SYNC_MODE", SYNC_MODE_DENYLIST)
        ),
        enable_github_comment_sync=_env_bool("BOT2_ENABLE_GITHUB_COMMENT_SYNC", False),
        enable_gitcode_to_github_sync=_env_bool(
            "BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC", False
        ),
        reconcile_interval_seconds=float(
            os.getenv("BOT2_RECONCILE_INTERVAL_SECONDS", "900")
        ),
        github_webhook_secret=os.getenv("GITHUB_WEBHOOK_SECRET", "").strip(),
        github_bot_logins=github_bot_logins,
        github_app=github_app,
        max_comments_per_pr=max(0, int(os.getenv("BOT2_MAX_COMMENTS_PER_PR", "10"))),
        state_prune_retention_days=max(
            0, int(os.getenv("BOT2_STATE_PRUNE_RETENTION_DAYS", "30"))
        ),
        ci_pipeline_token=ci_pipeline_token,
    )
