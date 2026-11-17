"""Bot 1 configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from shared.config import (
    DEFAULT_GITHUB_TOKEN_FILES,
    DEFAULT_GITCODE_TOKEN_FILES,
    MirrorMap,
    MirrorTarget,
    first_existing_file,
    load_env_file_into_os,
    load_mirror_map,
    read_token_file,
    resolve_env_file,
    resolve_gitcode_branch_token,
)
from shared.github_app import GitHubAppCredentials, load_github_app_credentials_from_env

# Production env file paths (same layout as Bot 3 / pair-sync on the server).
DEFAULT_BOT1_ENV_FILES = (
    "/opt/prowx-deploy/bot1.env",
    "/root/bot1.env",
)
DEFAULT_BOT1_DATA_DIR = "/data/bot1"
DEFAULT_BOT3_STATE_FILES = (
    "/data/bot3/bot3-issue-state.json",
    "/data/bot3/state.json",
)
DEFAULT_BOT4_STATE_FILES = (
    "/data/bot4/bot4-pr-state.json",
)
DEFAULT_BOT0_STATE_FILES = (
    "/data/bot0/bot0-state.json",
    "/data/bot0-studio/bot0-state.json",
)
DEFAULT_GITHUB_WEBHOOK_SECRET_FILES = (
    "/secrets/github-webhook/secret",
    "/opt/prowx-secrets/github-webhook-secret",
)


@dataclass(frozen=True)
class Bot1Config:
    github_token: str
    gitcode_token: str
    gitcode_branch_token: str
    mirror_map: MirrorMap
    github_clone_url_template: str
    gitcode_push_url_template: str
    state_file: Path
    git_workdir: Path
    codearts_test_env: str
    trigger_codearts_ci: bool
    gitcode_testers: tuple[str, ...]
    listen_host: str
    listen_port: int
    webhook_secret: str
    skip_git_sync: bool
    pending_poll_interval_seconds: int
    pending_retry_interval_seconds: int
    state_prune_retention_days: int
    github_poll_tokens: tuple[str, ...]
    github_api_timeout_seconds: float
    github_api_retry_attempts: int
    skip_bot0_export_prs: bool = True
    bot0_export_branch_prefix: str = "gitcode-mr-"
    skip_bot4_sync_prs: bool = True
    bot4_branch_prefix: str = "sync/pr-"
    bot4_sync_managed_label: str = "sync-managed"
    # Prefer GitHub App (openjiuwen-mirror-bot) over PAT when set — not bot2/bot3's App.
    github_app: Optional[GitHubAppCredentials] = None
    # Read-only Bot3 issue mapping state (optional; enables MR↔issue link sync).
    bot3_state_file: Optional[Path] = None
    # Read-only Bot4 PR mapping state (optional; rewrite Bot4-synced PR refs).
    bot4_state_file: Optional[Path] = None
    # Read-only Bot0 native-export state files (prod + studio, tried in order).
    bot0_state_files: tuple[Path, ...] = ()
    # Issue-link reconcile is decoupled from the main pending poll interval.
    issue_link_reconcile_interval_seconds: int = 600
    issue_link_reconcile_batch_size: int = 20
    issue_link_reconcile_429_backoff_seconds: int = 3600
    # Cap concurrent webhook workers (serve mode). Excess events still get 202
    # and wait for a slot — GitHub does not auto-redeliver failed webhooks.
    webhook_max_concurrent: int = 10
    # Serve-mode closed-PR cleanup for active syncs (poll mode uses GitHub scan).
    # Background-only: does not affect open-PR latency; default is once per day.
    active_sync_cleanup_interval_seconds: int = 86400
    active_sync_cleanup_batch_size: int = 20
    # Cap per-PR mirror snapshots retained in state (oldest dropped).
    sync_snapshots_max: int = 20
    # When a pending PR has no CLA commit status after this age, GET
    # cla-assistant.io/check/... once per head SHA (public URL, no token).
    cla_recheck_after_seconds: int = 600
    # Jenkins/test escape hatch: mirror without requiring GitHub CLA status.
    skip_cla_check: bool = False
    # Jenkins/test escape hatch: mirror as soon as the PR exists, skipping the
    # CI-checks and mergeability gates (CLA gate still applies). Merge conflicts
    # surface later on the GitCode MR instead of blocking the mirror.
    skip_checks_gate: bool = False
    # A merged GitHub PR's mirror MR is marked merged by GitCode itself once
    # Bot0's base-branch push lands. Cleanup polls this long for that before it
    # falls back to closing the MR.
    merged_verify_timeout_seconds: float = 30.0
    merged_verify_interval_seconds: float = 3.0

    @property
    def bot0_state_file(self) -> Optional[Path]:
        """First Bot0 state path (compat); prefer ``bot0_state_files``."""
        return self.bot0_state_files[0] if self.bot0_state_files else None

    @property
    def uses_github_app(self) -> bool:
        return self.github_app is not None

    @property
    def github_remote_url(self) -> str:
        return self.github_clone_url_template

    def resolve_mirror(self, github_repo: str) -> Optional[MirrorTarget]:
        return self.mirror_map.resolve(github_repo)

    def gitcode_remote_url(self, target: MirrorTarget) -> str:
        """Git push/delete remote for mirror branches (may differ from MR target repo)."""
        token = self.gitcode_branch_token if target.uses_external_branch_repo else self.gitcode_token
        return self.gitcode_push_url_template.format(
            token=token,
            owner=target.branch_repo_owner,
            repo=target.branch_repo_name,
        )


def _parse_csv_users(raw: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in (raw or "").split(",") if item.strip())


def _parse_poll_tokens(primary: str) -> tuple[str, ...]:
    extra = _parse_csv_users(os.getenv("GITHUB_POLL_TOKENS", ""))
    if extra:
        return extra
    if primary:
        return (primary,)
    return ()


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


def _default_github_app_account(mirror_map: MirrorMap) -> str:
    """Prefer the first mapped GitHub org as App installation account."""
    for repo in sorted(mirror_map.mapped_github_repos()):
        if "/" in repo:
            return repo.split("/", 1)[0]
    return ""


def _resolve_bot1_env_file(script_dir: Path) -> Optional[Path]:
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    # In K8s the container runs as non-root; skip pair-sync paths under /root.
    for candidate in (*DEFAULT_BOT1_ENV_FILES, script_dir / "bot1.env", script_dir / ".env"):
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    found = resolve_env_file(script_dir)
    return found if found and _safe_is_file(found) else None


def _resolve_data_paths() -> tuple[Path, Path]:
    """Return (state_file, git_workdir), honoring BOT1_DATA_DIR when set."""
    data_dir = os.getenv("BOT1_DATA_DIR", "").strip()
    if data_dir:
        root = Path(data_dir)
        return root / "bot1-state.json", root / "git-mirror"
    return (
        Path(os.getenv("BOT1_STATE_FILE", "data/bot1-state.json")),
        Path(os.getenv("BOT1_GIT_WORKDIR", "data/git-mirror")),
    )


def _resolve_bot3_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT3_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    found = first_existing_file(DEFAULT_BOT3_STATE_FILES)
    return Path(found) if found else None


def _resolve_bot4_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT4_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    found = first_existing_file(DEFAULT_BOT4_STATE_FILES)
    return Path(found) if found else None


def _parse_path_list(raw: str) -> tuple[Path, ...]:
    """Split ``a:b,c`` style path lists (Unix ``:`` / comma / semicolon)."""
    text = (raw or "").strip()
    if not text:
        return ()
    parts: list[Path] = []
    for chunk in text.replace(";", ":").replace(",", ":").split(":"):
        chunk = chunk.strip()
        if chunk:
            parts.append(Path(chunk))
    return tuple(parts)


def _resolve_bot0_state_files() -> tuple[Path, ...]:
    """Resolve Bot0 state paths: ``BOT0_STATE_FILES``, else ``BOT0_STATE_FILE``, else defaults.

    Defaults include both production and studio so one Bot1 can rewrite either.
    Missing files are skipped at lookup time.
    """
    multi = _parse_path_list(os.getenv("BOT0_STATE_FILES", ""))
    if multi:
        return multi
    single = os.getenv("BOT0_STATE_FILE", "").strip()
    if single:
        return (Path(single),)
    return tuple(Path(p) for p in DEFAULT_BOT0_STATE_FILES)


def load_config(*, env_dir: Optional[Path] = None) -> Bot1Config:
    script_dir = env_dir or Path(__file__).resolve().parents[1]
    env_file = _resolve_bot1_env_file(script_dir)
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
            "GitHub auth required: set GITHUB_APP_ID + private key "
            "(openjiuwen-mirror-bot), or GITHUB_TOKEN / GITHUB_TOKEN_FILE"
        )
    if not gitcode_token:
        raise ValueError("GITCODE_ACCESS_TOKEN or GITCODE_TOKEN_FILE is required")
    if not mirror_map.entries and mirror_map.default is None:
        raise ValueError("BOT_MIRROR_MAP or GITCODE_OWNER/GITCODE_REPO is required")

    github_tpl = os.getenv(
        "GITHUB_CLONE_URL_TEMPLATE",
        "https://x-access-token:{token}@github.com/{owner}/{repo}.git",
    )
    gitcode_tpl = os.getenv(
        "GITCODE_PUSH_URL_TEMPLATE",
        "https://oauth2:{token}@gitcode.com/{owner}/{repo}.git",
    )

    state_file, git_workdir = _resolve_data_paths()

    webhook_secret = os.getenv("GITHUB_WEBHOOK_SECRET", "").strip()
    if not webhook_secret:
        webhook_secret = read_token_file(
            os.getenv("GITHUB_WEBHOOK_SECRET_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_WEBHOOK_SECRET_FILES)
        )

    poll_tokens = () if github_app is not None else _parse_poll_tokens(github_token)

    return Bot1Config(
        github_token=github_token if github_app is None else "",
        gitcode_token=gitcode_token,
        gitcode_branch_token=resolve_gitcode_branch_token(fallback=gitcode_token),
        mirror_map=mirror_map,
        github_clone_url_template=github_tpl,
        gitcode_push_url_template=gitcode_tpl,
        state_file=state_file,
        git_workdir=git_workdir,
        codearts_test_env=os.getenv("CODEARTS_TEST_ENV", "ci").strip() or "ci",
        trigger_codearts_ci=_env_bool("BOT1_TRIGGER_CODEARTS_CI", False),
        gitcode_testers=_parse_csv_users(os.getenv("GITCODE_TESTERS", "")),
        listen_host=os.getenv("BOT1_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0",
        listen_port=int(os.getenv("BOT1_LISTEN_PORT", "8080")),
        webhook_secret=webhook_secret,
        skip_git_sync=_env_bool("BOT1_SKIP_GIT_SYNC", False),
        skip_cla_check=_env_bool("BOT1_SKIP_CLA_CHECK", False),
        skip_checks_gate=_env_bool("BOT1_SKIP_CHECKS_GATE", False),
        merged_verify_timeout_seconds=float(os.getenv("BOT1_MERGED_VERIFY_TIMEOUT_SECONDS", "30")),
        merged_verify_interval_seconds=float(os.getenv("BOT1_MERGED_VERIFY_INTERVAL_SECONDS", "3")),
        pending_poll_interval_seconds=int(os.getenv("BOT1_PENDING_POLL_INTERVAL_SECONDS", "60")),
        pending_retry_interval_seconds=int(os.getenv("BOT1_PENDING_RETRY_INTERVAL_SECONDS", "120")),
        state_prune_retention_days=int(os.getenv("BOT1_STATE_PRUNE_RETENTION_DAYS", "5")),
        github_poll_tokens=poll_tokens,
        github_api_timeout_seconds=float(os.getenv("BOT1_GITHUB_API_TIMEOUT_SECONDS", "60")),
        github_api_retry_attempts=int(os.getenv("BOT1_GITHUB_API_RETRY_ATTEMPTS", "3")),
        skip_bot0_export_prs=_env_bool("BOT1_SKIP_BOT0_EXPORT_PRS", True),
        bot0_export_branch_prefix=(
            os.getenv("BOT1_BOT0_EXPORT_BRANCH_PREFIX", "gitcode-mr-").strip() or "gitcode-mr-"
        ),
        skip_bot4_sync_prs=_env_bool("BOT1_SKIP_BOT4_SYNC_PRS", True),
        bot4_branch_prefix=(
            os.getenv("BOT1_BOT4_BRANCH_PREFIX", "sync/pr-").strip() or "sync/pr-"
        ),
        bot4_sync_managed_label=(
            os.getenv("BOT1_BOT4_SYNC_MANAGED_LABEL", "sync-managed").strip() or "sync-managed"
        ),
        github_app=github_app,
        bot3_state_file=_resolve_bot3_state_file(),
        bot4_state_file=_resolve_bot4_state_file(),
        bot0_state_files=_resolve_bot0_state_files(),
        issue_link_reconcile_interval_seconds=int(
            os.getenv("BOT1_ISSUE_LINK_RECONCILE_INTERVAL_SECONDS", "600")
        ),
        issue_link_reconcile_batch_size=int(
            os.getenv("BOT1_ISSUE_LINK_RECONCILE_BATCH_SIZE", "20")
        ),
        issue_link_reconcile_429_backoff_seconds=int(
            os.getenv("BOT1_ISSUE_LINK_RECONCILE_429_BACKOFF_SECONDS", "3600")
        ),
        webhook_max_concurrent=max(
            1, int(os.getenv("BOT1_WEBHOOK_MAX_CONCURRENT", "10"))
        ),
        active_sync_cleanup_interval_seconds=int(
            os.getenv("BOT1_ACTIVE_SYNC_CLEANUP_INTERVAL_SECONDS", "86400")
        ),
        active_sync_cleanup_batch_size=int(
            os.getenv("BOT1_ACTIVE_SYNC_CLEANUP_BATCH_SIZE", "20")
        ),
        sync_snapshots_max=max(1, int(os.getenv("BOT1_SYNC_SNAPSHOTS_MAX", "20"))),
        cla_recheck_after_seconds=max(
            0, int(os.getenv("BOT1_CLA_RECHECK_AFTER_SECONDS", "600"))
        ),
    )
