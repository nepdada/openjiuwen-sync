"""Bot 0 configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from shared.config import (
    DEFAULT_CONFIG_FILE,
    DEFAULT_GITHUB_FORK_TOKEN_FILES,
    DEFAULT_GITHUB_TOKEN_FILES,
    DEFAULT_GITCODE_TOKEN_FILES,
    MirrorMap,
    MirrorTarget,
    first_existing_file,
    load_env_file_into_os,
    load_mirror_map,
    parse_env_bool,
    read_token_file,
    resolve_env_file,
)
from shared.github_app import GitHubAppCredentials, load_github_app_credentials_from_env
from shared.gitcode_comments.rules import SYNC_MODE_DENYLIST, normalize_sync_mode

DEFAULT_BOT0_ENV_FILES = (
    "/opt/prowx-deploy/bot0.env",
    "/root/bot0.env",
)
DEFAULT_BOT0_DATA_DIR = "/data/bot0"
DEFAULT_GITCODE_WEBHOOK_SECRET_FILES = (
    "/secrets/gitcode-webhook/secret",
    "/opt/prowx-secrets/gitcode-webhook-secret",
)


@dataclass(frozen=True)
class Bot0Config:
    github_token: str
    github_fork_token: str
    gitcode_token: str
    mirror_map: MirrorMap
    github_clone_url_template: str
    gitcode_clone_url_template: str
    state_file: Path
    git_workdir: Path
    force_push: bool
    push_retry_attempts: int
    api_retry_attempts: int
    listen_host: str
    listen_port: int
    webhook_secret: str
    skip_git_sync: bool
    default_github_repo: str
    merged_label: str
    merge_github_pr: bool
    github_pr_merge_method: str
    poll_interval_seconds: int
    poll_merged_limit: int
    export_gitcode_native_pr: bool
    native_pr_branch_prefix: str
    native_pr_merge_method: str
    export_native_pr_non_fatal: bool
    native_pr_mirror_label: str
    delete_exported_branch_after_merge: bool
    comment_sync_enabled: bool
    comment_sync_worker_enabled: bool
    comment_sync_interval_seconds: int
    comment_sync_batch_size: int
    comment_sync_max_attempts: int
    comment_sync_max_comments: int
    comment_sync_include_bot_comments: bool
    comment_sync_skip_system_messages: bool
    comment_sync_transport_filters: bool
    comment_sync_marker: str
    comment_sync_mode: str
    git_command_timeout_seconds: float
    state_prune_retention_days: int
    webhook_max_concurrent: int
    github_app: Optional[GitHubAppCredentials] = None
    github_fork_token_configured: bool = False

    @property
    def uses_github_app(self) -> bool:
        return self.github_app is not None

    def gitcode_remote_url(self, target: MirrorTarget) -> str:
        return self.gitcode_clone_url_template.format(
            token=self.gitcode_token,
            owner=target.gitcode_owner,
            repo=target.gitcode_repo,
        )

    def github_remote_url(self, github_repo: str, *, token: str | None = None) -> str:
        owner, repo = github_repo.split("/", 1)
        return self.github_clone_url_template.format(
            token=self.github_token if token is None else token,
            owner=owner,
            repo=repo,
        )

    def github_fork_remote_url(self, github_fork_repo: str) -> str:
        owner, repo = github_fork_repo.split("/", 1)
        return self.github_clone_url_template.format(
            token=self.github_fork_token,
            owner=owner,
            repo=repo,
        )

    def resolve_gitcode_target(self, gitcode_owner: str, gitcode_repo: str) -> Optional[MirrorTarget]:
        gc_full = f"{gitcode_owner}/{gitcode_repo}"
        for target in self.mirror_map.entries.values():
            if target.full_name == gc_full:
                return target
        if self.mirror_map.default and self.mirror_map.default.full_name == gc_full:
            return self.mirror_map.default
        return None

    def resolve_github_repo(self, gitcode_owner: str, gitcode_repo: str) -> Optional[str]:
        gc_full = f"{gitcode_owner}/{gitcode_repo}"
        matches = [
            github_repo
            for github_repo, target in self.mirror_map.entries.items()
            if target.full_name == gc_full
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return None
        if self.mirror_map.default and self.mirror_map.default.full_name == gc_full:
            if self.default_github_repo:
                return self.default_github_repo
            if len(self.mirror_map.entries) == 1:
                return next(iter(self.mirror_map.entries))
        return None

    def resolve_github_fork_repo(self, github_repo: str) -> Optional[str]:
        return self.mirror_map.resolve_github_fork(github_repo)


def _env_bool(name: str, default: bool = False) -> bool:
    return parse_env_bool(os.getenv(name, ""), default=default)


def _default_github_app_account(mirror_map: MirrorMap) -> str:
    for repo in sorted(mirror_map.mapped_github_repos()):
        if "/" in repo:
            return repo.split("/", 1)[0]
    return ""


def _explicit_github_fork_token() -> str:
    token = os.getenv("GITHUB_FORK_TOKEN", "").strip()
    if not token:
        token = read_token_file(
            os.getenv("GITHUB_FORK_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_FORK_TOKEN_FILES)
        )
    return token


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_bot0_env_file(script_dir: Path) -> Optional[Path]:
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    for candidate in (*DEFAULT_BOT0_ENV_FILES, script_dir / "bot0.env", script_dir / ".env"):
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    found = resolve_env_file(script_dir)
    return found if found and _safe_is_file(found) else None


def _resolve_data_paths() -> tuple[Path, Path]:
    data_dir = os.getenv("BOT0_DATA_DIR", "").strip()
    if data_dir:
        root = Path(data_dir)
        return root / "bot0-state.json", root / "git-sync"
    return (
        Path(os.getenv("BOT0_STATE_FILE", "data/bot0-state.json")),
        Path(os.getenv("BOT0_GIT_WORKDIR", "data/git-sync")),
    )


def load_config(*, env_dir: Optional[Path] = None) -> Bot0Config:
    script_dir = env_dir or Path(__file__).resolve().parents[1]
    env_file = _resolve_bot0_env_file(script_dir)
    if env_file:
        load_env_file_into_os(env_file)

    gitcode_token = os.getenv("GITCODE_ACCESS_TOKEN", "").strip()
    if not gitcode_token:
        gitcode_token = read_token_file(
            os.getenv("GITCODE_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITCODE_TOKEN_FILES)
        )

    prow_path = Path(os.getenv("PROW_CONFIG", DEFAULT_CONFIG_FILE))
    mirror_map = load_mirror_map(prow_path=prow_path if _safe_is_file(prow_path) else None)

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

    if github_app is None and not github_token:
        raise ValueError(
            "GitHub auth required: set GITHUB_APP_ID + private key "
            "(openjiuwen-release-bot), or GITHUB_TOKEN / GITHUB_TOKEN_FILE"
        )
    if not gitcode_token:
        raise ValueError("GITCODE_ACCESS_TOKEN or GITCODE_TOKEN_FILE is required")
    if not mirror_map.entries and mirror_map.default is None:
        raise ValueError("BOT_MIRROR_MAP or GITCODE_OWNER/GITCODE_REPO is required")

    explicit_fork = _explicit_github_fork_token()
    if explicit_fork:
        github_fork_token = explicit_fork
        fork_configured = True
    elif github_app is None:
        github_fork_token = github_token
        fork_configured = False
    else:
        github_fork_token = ""
        fork_configured = False

    # when App configured, clear stored PAT so callers cannot accidentally use it
    stored_github_token = "" if github_app is not None else github_token

    state_file, git_workdir = _resolve_data_paths()

    webhook_secret = os.getenv("GITCODE_WEBHOOK_SECRET", "").strip()
    if not webhook_secret:
        webhook_secret = read_token_file(
            os.getenv("GITCODE_WEBHOOK_SECRET_FILE", "").strip()
            or first_existing_file(DEFAULT_GITCODE_WEBHOOK_SECRET_FILES)
        )

    return Bot0Config(
        github_token=stored_github_token,
        github_fork_token=github_fork_token,
        gitcode_token=gitcode_token,
        mirror_map=mirror_map,
        github_clone_url_template=os.getenv(
            "GITHUB_CLONE_URL_TEMPLATE",
            "https://x-access-token:{token}@github.com/{owner}/{repo}.git",
        ),
        gitcode_clone_url_template=os.getenv(
            "GITCODE_CLONE_URL_TEMPLATE",
            os.getenv(
                "GITCODE_PUSH_URL_TEMPLATE",
                "https://oauth2:{token}@gitcode.com/{owner}/{repo}.git",
            ),
        ),
        state_file=state_file,
        git_workdir=git_workdir,
        force_push=_env_bool("BOT0_FORCE_PUSH", True),
        push_retry_attempts=int(os.getenv("BOT0_PUSH_RETRY_ATTEMPTS", "3")),
        api_retry_attempts=int(os.getenv("BOT0_API_RETRY_ATTEMPTS", "3")),
        listen_host=os.getenv("BOT0_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0",
        listen_port=int(os.getenv("BOT0_LISTEN_PORT", "8082")),
        webhook_secret=webhook_secret,
        skip_git_sync=_env_bool("BOT0_SKIP_GIT_SYNC", False),
        default_github_repo=os.getenv("BOT0_DEFAULT_GITHUB_REPO", "").strip(),
        merged_label=os.getenv("BOT0_MERGED_LABEL", "merged").strip(),
        merge_github_pr=_env_bool("BOT0_MERGE_GITHUB_PR", False),
        github_pr_merge_method=os.getenv("BOT0_GITHUB_PR_MERGE_METHOD", "merge").strip() or "merge",
        poll_interval_seconds=int(os.getenv("BOT0_POLL_INTERVAL_SECONDS", "60")),
        poll_merged_limit=int(os.getenv("BOT0_POLL_MERGED_LIMIT", "50")),
        export_gitcode_native_pr=_env_bool("BOT0_EXPORT_GITCODE_NATIVE_PR", False),
        native_pr_branch_prefix=os.getenv("BOT0_NATIVE_PR_BRANCH_PREFIX", "gitcode-mr-").strip()
        or "gitcode-mr-",
        native_pr_merge_method=os.getenv("BOT0_NATIVE_PR_MERGE_METHOD", "merge").strip() or "merge",
        export_native_pr_non_fatal=_env_bool("BOT0_EXPORT_NATIVE_PR_NON_FATAL", True),
        native_pr_mirror_label=os.getenv("BOT0_NATIVE_PR_MIRROR_LABEL", "check-successful").strip()
        or "check-successful",
        delete_exported_branch_after_merge=_env_bool(
            "BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE",
            True,
        ),
        comment_sync_enabled=_env_bool("BOT0_COMMENT_SYNC_ENABLED", False),
        comment_sync_worker_enabled=_env_bool("BOT0_COMMENT_SYNC_WORKER_ENABLED", True),
        comment_sync_interval_seconds=int(os.getenv("BOT0_COMMENT_SYNC_INTERVAL_SECONDS", "60")),
        comment_sync_batch_size=int(os.getenv("BOT0_COMMENT_SYNC_BATCH_SIZE", "20")),
        comment_sync_max_attempts=int(os.getenv("BOT0_COMMENT_SYNC_MAX_ATTEMPTS", "20")),
        comment_sync_max_comments=max(
            0, int(os.getenv("BOT0_COMMENT_SYNC_MAX_COMMENTS", "10"))
        ),
        comment_sync_include_bot_comments=_env_bool(
            "BOT0_COMMENT_SYNC_INCLUDE_BOT_COMMENTS",
            True,
        ),
        comment_sync_skip_system_messages=_env_bool(
            "BOT0_COMMENT_SYNC_SKIP_SYSTEM_MESSAGES",
            True,
        ),
        comment_sync_transport_filters=_env_bool(
            "BOT0_COMMENT_SYNC_TRANSPORT_FILTERS",
            True,
        ),
        comment_sync_marker=os.getenv(
            "BOT0_COMMENT_SYNC_MARKER",
            "<!-- bot0-gitcode-comment-sync -->",
        ).strip()
        or "<!-- bot0-gitcode-comment-sync -->",
        comment_sync_mode=normalize_sync_mode(
            os.getenv("BOT0_COMMENT_SYNC_MODE", "").strip()
            or os.getenv("BOT2_COMMENT_SYNC_MODE", SYNC_MODE_DENYLIST),
        ),
        git_command_timeout_seconds=float(
            os.getenv("BOT0_GIT_COMMAND_TIMEOUT_SECONDS", "600")
        ),
        state_prune_retention_days=max(
            0, int(os.getenv("BOT0_STATE_PRUNE_RETENTION_DAYS", "30"))
        ),
        webhook_max_concurrent=max(
            1, int(os.getenv("BOT0_WEBHOOK_MAX_CONCURRENT", "10"))
        ),
        github_app=github_app,
        github_fork_token_configured=fork_configured,
    )
