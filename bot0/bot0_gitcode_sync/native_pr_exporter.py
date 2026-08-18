"""Export GitCode-native merged MRs to GitHub PRs for traceability."""

from __future__ import annotations

import traceback
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.git_sync import GitCodeToGitHubSync, GitSyncError
from bot0_gitcode_sync.github_auth import resolve_github_token
from bot0_gitcode_sync.github_client import (
    GITCODE_MIRROR_LABEL,
    GitHubSyncClient,
)
from bot0_gitcode_sync.github_fork_repo import (
    ensure_github_fork_repo,
    github_pr_head_from_fork,
    verify_fork_belongs_to_upstream,
)
from bot0_gitcode_sync.naming import export_pr_title
from bot0_gitcode_sync.models.events import MergeEvent
from bot0_gitcode_sync.state.store import NativeExportRecord, StateStore
from shared.github_native_export import NATIVE_EXPORT_PR_MARKER
from shared.config import MirrorTarget
from shared.logging.console import log
from shared.pr_pair_line import strip_pr_pair_line, upsert_pr_pair_line
from shared.retry import is_transient_github_error, retry_call
from shared.utils.sha import normalize_sha

EXPORT_STATUS_SUCCEEDED = "succeeded"
EXPORT_STATUS_FAILED = "failed"
EXPORT_STATUS_MERGED = "merged"
EXPORT_STATUS_SKIPPED_IN_BASE = "skipped_in_base"

_PR_CREATE_RETRY_MARKERS = (
    "not a valid",
    "invalid head",
    "head ref",
    "was submitted too quickly",
    "repository metadata",
)


def _is_retryable_pr_create_error(detail: str) -> bool:
    return any(marker in detail for marker in _PR_CREATE_RETRY_MARKERS)


@dataclass(frozen=True)
class GitCodeMrDetails:
    merge_request_id: int
    title: str
    description: str
    author: str
    source_branch: str
    target_branch: str
    head_sha: str
    merge_commit_sha: str
    web_url: str = ""


@dataclass(frozen=True)
class NativeExportResult:
    github_pr_number: Optional[int]
    github_export_branch: str
    export_status: str
    github_fork_repo: str = ""
    merge_method: str = ""
    skipped: bool = False
    merge_request_id: int = 0


def _pull_field(pull: object, *names: str, default: object = None) -> object:
    if isinstance(pull, dict):
        for name in names:
            if name in pull and pull[name] is not None:
                return pull[name]
        return default
    for name in names:
        value = getattr(pull, name, None)
        if value is not None:
            return value
    return default


def _user_login(user: object) -> str:
    if user is None:
        return ""
    if isinstance(user, dict):
        for key in ("login", "username", "name"):
            value = user.get(key)
            if value:
                return str(value).strip()
        return ""
    for attr in ("login", "username", "name"):
        value = getattr(user, attr, None)
        if value:
            return str(value).strip()
    return ""


def _head_sha_from_pull(pull: object) -> str:
    head = _pull_field(pull, "head")
    if isinstance(head, dict):
        sha = head.get("sha") or head.get("commit", {}).get("sha")
        if sha:
            return normalize_sha(str(sha))
    elif head is not None:
        sha = _pull_field(head, "sha")
        if sha:
            return normalize_sha(str(sha))
    sha = _pull_field(pull, "head_sha", "last_commit", "sha")
    if sha:
        return normalize_sha(str(sha))
    return ""


def _normalize_branch_ref(branch: str) -> str:
    text = branch.strip()
    if ":" in text:
        return text.rsplit(":", 1)[-1].strip()
    return text


def _source_branch_from_pull(pull: object) -> str:
    branch = str(_pull_field(pull, "source_branch", default="") or "").strip()
    if branch:
        return _normalize_branch_ref(branch)

    head = _pull_field(pull, "head")
    if isinstance(head, dict):
        ref = head.get("ref")
        if ref:
            return _normalize_branch_ref(str(ref))
    elif head is not None:
        ref = _pull_field(head, "ref")
        if ref:
            return _normalize_branch_ref(str(ref))
    return ""


def _merge_sha_from_pull(pull: object) -> str:
    for key in ("merge_commit_sha", "merge_commit_id", "merge_commit"):
        value = _pull_field(pull, key)
        if value:
            if isinstance(value, dict):
                nested = value.get("sha") or value.get("id")
                if nested:
                    return normalize_sha(str(nested))
            return normalize_sha(str(value))
    return ""


def parse_mr_details(pull: object, *, fallback: MergeEvent) -> GitCodeMrDetails:
    lookup_numbers = []
    for key in ("iid", "number", "id"):
        value = _pull_field(pull, key)
        if value is not None:
            lookup_numbers.append(int(value))
    mr_id = lookup_numbers[0] if lookup_numbers else fallback.merge_request_id

    title = str(_pull_field(pull, "title", default="") or "").strip() or f"GitCode MR #{mr_id}"
    description = str(_pull_field(pull, "description", "body", default="") or "").strip()
    author = _user_login(_pull_field(pull, "author", "user"))
    source_branch = _source_branch_from_pull(pull) or fallback.source_branch.strip()
    target_branch = str(
        _pull_field(pull, "target_branch", "base_branch", default=fallback.target_branch) or ""
    ).strip()
    head_sha = _head_sha_from_pull(pull)
    merge_commit_sha = _merge_sha_from_pull(pull) or fallback.merge_commit_sha
    web_url = str(_pull_field(pull, "web_url", "html_url", default="") or "").strip()
    if not web_url:
        web_url = (
            f"https://gitcode.com/{fallback.gitcode_owner}/{fallback.gitcode_repo}"
            f"/merge_requests/{mr_id}"
        )

    return GitCodeMrDetails(
        merge_request_id=mr_id,
        title=title,
        description=description,
        author=author,
        source_branch=source_branch,
        target_branch=target_branch or fallback.target_branch,
        head_sha=head_sha,
        merge_commit_sha=merge_commit_sha,
        web_url=web_url,
    )


def export_branch_name(*, prefix: str, merge_request_id: int, head_sha: str) -> str:
    short_sha = normalize_sha(head_sha)[:7]
    return f"{prefix}{merge_request_id}-{short_sha}"


def resolve_export_push_sha(mr: GitCodeMrDetails, event: MergeEvent) -> str:
    """Pick the Git ref to push for a merged MR export.

    Prefer MR head so GitHub PR commits match GitCode MR commits. When head is
    already contained in the upstream base branch, callers may retry with
    :func:`resolve_export_merge_commit_sha`.
    """
    if mr.head_sha:
        return normalize_sha(mr.head_sha)
    for candidate in (mr.merge_commit_sha, event.merge_commit_sha):
        if candidate:
            return normalize_sha(str(candidate))
    return ""


def resolve_export_merge_commit_sha(mr: GitCodeMrDetails, event: MergeEvent) -> str:
    """GitCode merge commit on the target branch (fallback export ref)."""
    for candidate in (mr.merge_commit_sha, event.merge_commit_sha):
        if candidate:
            return normalize_sha(str(candidate))
    return ""


def resolve_export_fetch_spec(mr: GitCodeMrDetails, push_sha: str) -> str:
    if push_sha:
        return push_sha
    if mr.source_branch:
        return mr.source_branch
    if mr.head_sha:
        return mr.head_sha
    return ""


def build_github_pr_title(mr: GitCodeMrDetails, *, gitcode_repo: str = "") -> str:
    return export_pr_title(
        gitcode_mr_id=mr.merge_request_id,
        gitcode_mr_title=mr.title,
    )


def build_github_pr_body(
    mr: GitCodeMrDetails,
    *,
    github_repo: str = "",
    github_pr: int = 0,
    gitcode_repo_full: str = "",
) -> str:
    """Build GitHub PR body with native-export marker + optional Paired line."""
    visible = strip_pr_pair_line(mr.description)
    if int(github_pr) > 0 and github_repo.strip() and gitcode_repo_full.strip():
        owner, _, repo = gitcode_repo_full.strip().partition("/")
        if owner and repo:
            visible = upsert_pr_pair_line(
                visible,
                github_pr=int(github_pr),
                gitcode_mr=mr.merge_request_id,
                github_repo=github_repo,
                gitcode_owner=owner,
                gitcode_repo=repo,
                gitcode_url=(mr.web_url or "").strip(),
            )
    if visible:
        return f"{NATIVE_EXPORT_PR_MARKER}\n\n{visible}"
    return NATIVE_EXPORT_PR_MARKER


class NativePrExporter:
    def __init__(
        self,
        config: Bot0Config,
        store: StateStore,
        *,
        gitcode: GitCode,
        github: GitHubSyncClient,
    ) -> None:
        self._config = config
        self._store = store
        self._gitcode = gitcode
        self._github = github
        self._github_fork: GitHubSyncClient | None = None

    def _github_fork_client(self) -> GitHubSyncClient:
        if not self._config.github_fork_token:
            # no fork credentials; callers should already guard, but avoid App token
            raise ValueError(
                "GITHUB_FORK_TOKEN is required for fork-repo operations when using GitHub App"
            )
        if (
            not self._config.github_fork_token_configured
            and self._config.github_fork_token == self._config.github_token
            and self._config.github_token
        ):
            return self._github
        if self._github_fork is None:
            self._github_fork = GitHubSyncClient(self._config.github_fork_token)
        return self._github_fork

    def export(
        self,
        event: MergeEvent,
        *,
        github_repo: str,
        workdir: Path,
        target: MirrorTarget,
    ) -> NativeExportResult:
        dedup_key = event.dedup_key
        merge_method = self._config.native_pr_merge_method
        existing = self._store.get_native_export(dedup_key)

        if existing and existing.github_pr_number:
            result = self._resume_existing_export(
                event=event,
                github_repo=github_repo,
                existing=existing,
                merge_method=merge_method,
            )
            self._log_export_result(event, github_repo, result)
            return result

        try:
            mr = self._load_mr_details(event)
        except Exception:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch="",
                merge_method=merge_method,
                reason="load_mr_details_failed",
            )

        export_branch = export_branch_name(
            prefix=self._config.native_pr_branch_prefix,
            merge_request_id=mr.merge_request_id,
            head_sha=mr.head_sha or mr.merge_commit_sha or event.merge_commit_sha,
        )
        export_push_sha = resolve_export_push_sha(mr, event)

        if not mr.source_branch and not mr.head_sha:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch=export_branch,
                merge_method=merge_method,
                reason="missing_source_ref",
            )

        github_fork_repo = self._config.resolve_github_fork_repo(github_repo)
        if not github_fork_repo:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch=export_branch,
                merge_method=merge_method,
                reason="missing_github_fork_repo",
            )

        try:
            # Private forks are often visible only to GITHUB_FORK_TOKEN (PAT),
            # not the GitHub App installation used for upstream PR APIs.
            fork_client = self._github_fork_client()
            ensure_github_fork_repo(
                fork_client,
                upstream_repo=github_repo,
                fork_repo=github_fork_repo,
            )
            verify_fork_belongs_to_upstream(
                fork_client,
                upstream_repo=github_repo,
                fork_repo=github_fork_repo,
            )
        except Exception:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch=export_branch,
                merge_method=merge_method,
                reason="ensure_github_fork_failed",
                github_fork_repo=github_fork_repo,
            )

        try:
            self._push_export_branch(
                workdir=workdir,
                github_repo=github_repo,
                github_fork_repo=github_fork_repo,
                target=target,
                mr=mr,
                export_branch=export_branch,
                push_sha=export_push_sha,
            )
        except GitSyncError:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch=export_branch,
                merge_method=merge_method,
                reason="push_export_branch_failed",
                github_fork_repo=github_fork_repo,
            )

        if not export_push_sha:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch=export_branch,
                merge_method=merge_method,
                reason="missing_export_push_sha",
                github_fork_repo=github_fork_repo,
            )

        try:
            self._wait_fork_branch_ready(
                github_fork_repo=github_fork_repo,
                export_branch=export_branch,
                head_sha=export_push_sha,
            )
        except Exception:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch=export_branch,
                merge_method=merge_method,
                reason="fork_branch_not_visible",
                github_fork_repo=github_fork_repo,
            )

        try:
            github_pr = self._create_export_pull_request(
                github_repo=github_repo,
                github_fork_repo=github_fork_repo,
                export_branch=export_branch,
                mr=mr,
                event=event,
            )
        except Exception:
            return self._fail_export(
                event=event,
                github_repo=github_repo,
                export_branch=export_branch,
                merge_method=merge_method,
                reason="create_pr_failed",
                github_fork_repo=github_fork_repo,
            )

        if github_pr is None:
            merge_fallback_sha = resolve_export_merge_commit_sha(mr, event)
            if merge_fallback_sha and merge_fallback_sha != export_push_sha:
                log(
                    "bot0",
                    "native export head already in base; retrying export push with "
                    f"merge commit {merge_fallback_sha[:7]} "
                    f"gitcode_mr_id={event.merge_request_id}",
                )
                try:
                    self._push_export_branch(
                        workdir=workdir,
                        github_repo=github_repo,
                        github_fork_repo=github_fork_repo,
                        target=target,
                        mr=mr,
                        export_branch=export_branch,
                        push_sha=merge_fallback_sha,
                    )
                    self._wait_fork_branch_ready(
                        github_fork_repo=github_fork_repo,
                        export_branch=export_branch,
                        head_sha=merge_fallback_sha,
                    )
                    github_pr = self._create_export_pull_request(
                        github_repo=github_repo,
                        github_fork_repo=github_fork_repo,
                        export_branch=export_branch,
                        mr=mr,
                        event=event,
                    )
                except Exception:
                    return self._fail_export(
                        event=event,
                        github_repo=github_repo,
                        export_branch=export_branch,
                        merge_method=merge_method,
                        reason="merge_commit_export_failed",
                        github_fork_repo=github_fork_repo,
                    )

        if github_pr is None:
            self._delete_fork_export_branch(
                github_fork_repo=github_fork_repo,
                export_branch=export_branch,
            )
            return self._skip_export_already_in_base(
                event=event,
                github_repo=github_repo,
                github_fork_repo=github_fork_repo,
                export_branch=export_branch,
                merge_method=merge_method,
            )

        self._write_native_export_record(
            event=event,
            github_repo=github_repo,
            github_fork_repo=github_fork_repo,
            export_branch=export_branch,
            github_pr=github_pr,
            export_status=EXPORT_STATUS_SUCCEEDED,
            merge_method=merge_method,
        )

        self._add_gitcode_mirror_label(github_repo, github_pr)

        merge_status = self._try_merge_pr(
            github_repo=github_repo,
            github_pr=github_pr,
            merge_method=merge_method,
        )

        if merge_status == EXPORT_STATUS_MERGED:
            self._delete_fork_export_branch(
                github_fork_repo=github_fork_repo,
                export_branch=export_branch,
            )
            return self._save_export(
                event=event,
                github_repo=github_repo,
                github_fork_repo=github_fork_repo,
                export_branch=export_branch,
                github_pr=github_pr,
                export_status=EXPORT_STATUS_MERGED,
                merge_method=merge_method,
            )

        return self._save_export(
            event=event,
            github_repo=github_repo,
            github_fork_repo=github_fork_repo,
            export_branch=export_branch,
            github_pr=github_pr,
            export_status=EXPORT_STATUS_SUCCEEDED,
            merge_method=merge_method,
        )

    def _resume_existing_export(
        self,
        *,
        event: MergeEvent,
        github_repo: str,
        existing: NativeExportRecord,
        merge_method: str,
    ) -> NativeExportResult:
        github_pr = existing.github_pr_number
        assert github_pr is not None

        try:
            if self._github.is_pr_merged(github_repo, github_pr):
                self._delete_fork_export_branch(
                    github_fork_repo=existing.github_fork_repo,
                    export_branch=existing.github_export_branch,
                )
                return NativeExportResult(
                    github_pr_number=github_pr,
                    github_export_branch=existing.github_export_branch,
                    github_fork_repo=existing.github_fork_repo,
                    export_status=EXPORT_STATUS_MERGED,
                    merge_method=existing.merge_method or merge_method,
                    skipped=True,
                    merge_request_id=event.merge_request_id,
                )
        except Exception:
            log(
                "bot0",
                f"native export resume: unable to read PR state "
                f"github_repo={github_repo} github_pr={github_pr}\n{traceback.format_exc()}",
            )
            return NativeExportResult(
                github_pr_number=github_pr,
                github_export_branch=existing.github_export_branch,
                github_fork_repo=existing.github_fork_repo,
                export_status=existing.export_status,
                merge_method=existing.merge_method or merge_method,
                skipped=True,
                merge_request_id=event.merge_request_id,
            )

        try:
            if not self._github.is_pr_open(github_repo, github_pr):
                return NativeExportResult(
                    github_pr_number=github_pr,
                    github_export_branch=existing.github_export_branch,
                    github_fork_repo=existing.github_fork_repo,
                    export_status=existing.export_status,
                    merge_method=existing.merge_method or merge_method,
                    skipped=True,
                    merge_request_id=event.merge_request_id,
                )
        except Exception:
            log(
                "bot0",
                f"native export resume: unable to read PR open state "
                f"github_repo={github_repo} github_pr={github_pr}\n{traceback.format_exc()}",
            )
            return NativeExportResult(
                github_pr_number=github_pr,
                github_export_branch=existing.github_export_branch,
                github_fork_repo=existing.github_fork_repo,
                export_status=existing.export_status,
                merge_method=existing.merge_method or merge_method,
                skipped=True,
                merge_request_id=event.merge_request_id,
            )

        merge_status = self._try_merge_pr(
            github_repo=github_repo,
            github_pr=github_pr,
            merge_method=merge_method,
        )
        if merge_status == EXPORT_STATUS_MERGED:
            self._delete_fork_export_branch(
                github_fork_repo=existing.github_fork_repo,
                export_branch=existing.github_export_branch,
            )
            return self._save_export(
                event=event,
                github_repo=github_repo,
                github_fork_repo=existing.github_fork_repo,
                export_branch=existing.github_export_branch,
                github_pr=github_pr,
                export_status=EXPORT_STATUS_MERGED,
                merge_method=merge_method,
            )

        return NativeExportResult(
            github_pr_number=github_pr,
            github_export_branch=existing.github_export_branch,
            github_fork_repo=existing.github_fork_repo,
            export_status=existing.export_status,
            merge_method=merge_method,
            merge_request_id=event.merge_request_id,
        )

    def _load_mr_details(self, event: MergeEvent) -> GitCodeMrDetails:
        lookup_numbers = event.pr_lookup_numbers or (event.merge_request_id,)
        last_error: Exception | None = None

        for number in lookup_numbers:
            try:
                pull = self._gitcode.pulls.get(
                    number=number,
                    owner=event.gitcode_owner,
                    repo=event.gitcode_repo,
                )
                return parse_mr_details(pull, fallback=event)
            except GitCodeHTTPStatusError as exc:
                if exc.status_code == 404:
                    last_error = exc
                    continue
                raise
        if last_error is not None:
            raise last_error
        raise ValueError(f"unable to load gitcode MR for {event.gitcode_repo_full}")

    def _push_export_branch(
        self,
        *,
        workdir: Path,
        github_repo: str,
        github_fork_repo: str,
        target: MirrorTarget,
        mr: GitCodeMrDetails,
        export_branch: str,
        push_sha: str,
    ) -> None:
        syncer = GitCodeToGitHubSync(
            workdir=workdir,
            github_remote_url=self._config.github_remote_url(
                github_repo,
                token=resolve_github_token(self._config),
            ),
            gitcode_remote_url=self._config.gitcode_remote_url(target),
            github_fork_remote_url=self._config.github_fork_remote_url(github_fork_repo),
            command_timeout_seconds=self._config.git_command_timeout_seconds,
        )
        fetch_spec = resolve_export_fetch_spec(mr, push_sha)

        def _push() -> str:
            return syncer.push_gitcode_ref_to_github_branch(
                fetch_spec=fetch_spec,
                commit_sha=push_sha,
                github_branch=export_branch,
                force_push=self._config.force_push,
                push_remote="github-fork",
            )

        retry_call(
            _push,
            max_attempts=self._config.push_retry_attempts,
            retry_on=(GitSyncError,),
        )

    def _wait_fork_branch_ready(
        self,
        *,
        github_fork_repo: str,
        export_branch: str,
        head_sha: str,
    ) -> None:
        expected = normalize_sha(head_sha)

        def _ready() -> bool:
            sha = self._github_fork_client().get_branch_sha(
                github_fork_repo, export_branch
            )
            if sha is None:
                return False
            return sha == expected

        def _poll() -> None:
            if _ready():
                return
            raise RuntimeError(
                f"fork branch {github_fork_repo}:{export_branch} not at {expected[:7]}",
            )

        retry_call(
            _poll,
            max_attempts=self._config.api_retry_attempts,
            base_delay=1.0,
            max_delay=8.0,
            retry_on=(RuntimeError,),
        )

    def _create_export_pull_request(
        self,
        *,
        github_repo: str,
        github_fork_repo: str,
        export_branch: str,
        mr: GitCodeMrDetails,
        event: MergeEvent,
    ) -> int | None:
        pr_head = github_pr_head_from_fork(
            self._github_fork_client(), github_fork_repo, export_branch
        )
        title = build_github_pr_title(mr, gitcode_repo=event.gitcode_repo_full)
        body = build_github_pr_body(
            mr,
            github_repo=github_repo,
            gitcode_repo_full=event.gitcode_repo_full,
        )
        base = mr.target_branch

        if not self._github.branch_exists(github_repo, base):
            raise ValueError(f"github base branch {github_repo}:{base} does not exist")

        existing = self._github.find_pull_request_by_head(github_repo, pr_head)
        if existing is not None:
            log(
                "bot0",
                f"native export reusing existing github PR {github_repo}#{existing} "
                f"(head={pr_head})",
            )
            self._ensure_export_pair_line(
                github_repo=github_repo,
                github_pr=existing,
                mr=mr,
                gitcode_repo_full=event.gitcode_repo_full,
            )
            return existing

        ahead = self._github.commits_ahead(github_repo, base=base, head=pr_head)
        if ahead == 0:
            log(
                "bot0",
                f"native export skip PR create: no commits ahead of {github_repo}:{base} "
                f"(head={pr_head})",
            )
            return None

        last_exc: Exception | None = None
        for attempt in range(1, self._config.api_retry_attempts + 1):
            try:
                github_pr = self._github.create_pull_request(
                    github_repo,
                    title=title,
                    body=body,
                    head=pr_head,
                    base=base,
                )
                self._ensure_export_pair_line(
                    github_repo=github_repo,
                    github_pr=github_pr,
                    mr=mr,
                    gitcode_repo_full=event.gitcode_repo_full,
                )
                return github_pr
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                detail = self._github.http_error_detail(exc).lower()
                log(
                    "bot0",
                    f"native export create PR failed (attempt {attempt}) "
                    f"head={pr_head} base={base}: {self._github.http_error_detail(exc)}",
                )
                recovered = self._github.find_pull_request_by_head(github_repo, pr_head)
                if recovered is not None:
                    log(
                        "bot0",
                        f"native export recovered existing PR {github_repo}#{recovered}",
                    )
                    self._ensure_export_pair_line(
                        github_repo=github_repo,
                        github_pr=recovered,
                        mr=mr,
                        gitcode_repo_full=event.gitcode_repo_full,
                    )
                    return recovered
                if "no commits between" in detail:
                    log(
                        "bot0",
                        f"native export skip PR create: already contained in "
                        f"{github_repo}:{base} (head={pr_head})",
                    )
                    return None
                if attempt < self._config.api_retry_attempts and _is_retryable_pr_create_error(
                    detail,
                ):
                    time.sleep(min(2 ** (attempt - 1), 8.0))
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def _ensure_export_pair_line(
        self,
        *,
        github_repo: str,
        github_pr: int,
        mr: GitCodeMrDetails,
        gitcode_repo_full: str,
    ) -> None:
        """Write the visible Paired line once both GitHub and GitCode numbers are known."""
        if int(github_pr) <= 0:
            return
        body = build_github_pr_body(
            mr,
            github_repo=github_repo,
            github_pr=github_pr,
            gitcode_repo_full=gitcode_repo_full,
        )
        try:
            self._github.update_pull_request(github_repo, github_pr, body=body)
        except Exception as exc:  # noqa: BLE001
            log(
                "bot0",
                f"pair line update failed on GitHub PR {github_repo}#{github_pr}: {exc}",
            )

    def _try_merge_pr(
        self,
        *,
        github_repo: str,
        github_pr: int,
        merge_method: str,
    ) -> str:
        try:
            used_method = retry_call(
                lambda: self._github.merge_pull_request_single_method(
                    github_repo,
                    github_pr,
                    merge_method=merge_method,
                ),
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"native export merged github PR {github_repo}#{github_pr} "
                f"(method={used_method})",
            )
            return EXPORT_STATUS_MERGED
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if status in {405, 422}:
                log(
                    "bot0",
                    f"WARN: native export merge failed for {github_repo}#{github_pr} "
                    f"(status={status}, method={merge_method}); continuing with code sync",
                )
                return EXPORT_STATUS_SUCCEEDED
            log(
                "bot0",
                f"WARN: native export merge error for {github_repo}#{github_pr}\n"
                f"{traceback.format_exc()}",
            )
            return EXPORT_STATUS_SUCCEEDED
        except Exception:
            log(
                "bot0",
                f"WARN: native export merge error for {github_repo}#{github_pr}\n"
                f"{traceback.format_exc()}",
            )
            return EXPORT_STATUS_SUCCEEDED

    def _add_gitcode_mirror_label(self, github_repo: str, github_pr: int) -> None:
        label = self._config.native_pr_mirror_label or GITCODE_MIRROR_LABEL

        def _add() -> None:
            self._github.add_labels(github_repo, github_pr, [label])

        try:
            retry_call(
                _add,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"native export labeled {label!r} on github {github_repo}#{github_pr}",
            )
        except Exception:
            log(
                "bot0",
                f"native export mirror label failed for {github_repo}#{github_pr}\n"
                f"{traceback.format_exc()}",
            )

    def _delete_fork_export_branch(
        self,
        *,
        github_fork_repo: str,
        export_branch: str,
    ) -> bool:
        if not self._config.delete_exported_branch_after_merge:
            log(
                "bot0",
                "native export fork branch cleanup disabled "
                f"(BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE=false); "
                f"keeping {github_fork_repo}:{export_branch}",
            )
            return False
        if not github_fork_repo or not export_branch:
            log(
                "bot0",
                "WARN: native export fork branch cleanup skipped "
                "(missing github_fork_repo or export_branch)",
            )
            return False

        log(
            "bot0",
            f"native export deleting fork branch {github_fork_repo}:{export_branch}",
        )

        def _delete() -> bool:
            return self._github_fork_client().delete_branch(github_fork_repo, export_branch)

        try:
            retry_call(
                _delete,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"native export deleted fork branch {github_fork_repo}:{export_branch}",
            )
            return True
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            hint = ""
            if status == 403:
                hint = (
                    " Hint: set GITHUB_FORK_TOKEN to a PAT with Contents write on the fork "
                    f"repo ({github_fork_repo}); org/app tokens often cannot delete refs on "
                    "personal forks."
                )
            log(
                "bot0",
                f"WARN: native export failed to delete fork branch "
                f"{github_fork_repo}:{export_branch}{hint}\n{traceback.format_exc()}",
            )
            return False
        except Exception:
            log(
                "bot0",
                f"WARN: native export failed to delete fork branch "
                f"{github_fork_repo}:{export_branch}\n{traceback.format_exc()}",
            )
            return False

    def _maybe_cleanup_merged_export_branch(
        self,
        github_repo: str,
        result: NativeExportResult,
    ) -> None:
        if result.export_status == EXPORT_STATUS_MERGED:
            return
        if not result.github_pr_number:
            return
        if not result.github_fork_repo or not result.github_export_branch:
            return
        try:
            if not self._github.is_pr_merged(github_repo, result.github_pr_number):
                return
        except Exception:
            log(
                "bot0",
                f"WARN: native export unable to verify merged state for "
                f"{github_repo}#{result.github_pr_number}\n{traceback.format_exc()}",
            )
            return
        self._delete_fork_export_branch(
            github_fork_repo=result.github_fork_repo,
            export_branch=result.github_export_branch,
        )

    def post_sync_actions(self, github_repo: str, result: NativeExportResult) -> None:
        if result.skipped or not result.github_pr_number:
            return
        if result.export_status == EXPORT_STATUS_FAILED:
            return
        self._maybe_cleanup_merged_export_branch(github_repo, result)
        self._post_export_actions(github_repo, result.github_pr_number)

    def _post_export_actions(self, github_repo: str, github_pr: int) -> None:
        label = self._config.merged_label
        if label:
            try:
                retry_call(
                    lambda: self._github.add_labels(github_repo, github_pr, [label]),
                    max_attempts=self._config.api_retry_attempts,
                    should_retry=is_transient_github_error,
                )
            except Exception:
                log(
                    "bot0",
                    f"native export label failed for {github_repo}#{github_pr}\n"
                    f"{traceback.format_exc()}",
                )

    def _skip_export_already_in_base(
        self,
        *,
        event: MergeEvent,
        github_repo: str,
        github_fork_repo: str,
        export_branch: str,
        merge_method: str,
    ) -> NativeExportResult:
        log(
            "bot0",
            "native export skipped: export branch already contained in "
            f"{github_repo}:{event.target_branch} "
            f"gitcode_repo={event.gitcode_repo_full} gitcode_mr_id={event.merge_request_id} "
            f"merge_commit_sha={event.merge_commit_sha[:7]} "
            f"github_fork_repo={github_fork_repo} github_export_branch={export_branch}",
        )
        result = NativeExportResult(
            github_pr_number=None,
            github_export_branch=export_branch,
            github_fork_repo=github_fork_repo,
            export_status=EXPORT_STATUS_SKIPPED_IN_BASE,
            merge_method=merge_method,
            skipped=True,
            merge_request_id=event.merge_request_id,
        )
        self._store.mark_native_export(
            event.dedup_key,
            NativeExportRecord(
                gitcode_repo=event.gitcode_repo_full,
                merge_request_id=event.merge_request_id,
                merge_commit_sha=event.merge_commit_sha,
                github_repo=github_repo,
                github_fork_repo=github_fork_repo,
                github_export_branch=export_branch,
                export_status=EXPORT_STATUS_SKIPPED_IN_BASE,
                merge_method=merge_method,
                processed_at=datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._log_export_result(event, github_repo, result)
        return result

    def _fail_export(
        self,
        *,
        event: MergeEvent,
        github_repo: str,
        export_branch: str,
        merge_method: str,
        reason: str,
        github_fork_repo: str = "",
    ) -> NativeExportResult:
        log(
            "bot0",
            f"WARN: native export failed ({reason}) "
            f"gitcode_repo={event.gitcode_repo_full} gitcode_mr_id={event.merge_request_id} "
            f"target_branch={event.target_branch} "
            f"merge_commit_sha={event.merge_commit_sha[:7]} "
            f"github_repo={github_repo} github_fork_repo={github_fork_repo} "
            f"github_export_branch={export_branch}",
        )
        log("bot0", traceback.format_exc())
        result = NativeExportResult(
            github_pr_number=None,
            github_export_branch=export_branch,
            github_fork_repo=github_fork_repo,
            export_status=EXPORT_STATUS_FAILED,
            merge_method=merge_method,
            merge_request_id=event.merge_request_id,
        )
        self._store.mark_native_export(
            event.dedup_key,
            NativeExportRecord(
                gitcode_repo=event.gitcode_repo_full,
                merge_request_id=event.merge_request_id,
                merge_commit_sha=event.merge_commit_sha,
                github_repo=github_repo,
                github_fork_repo=github_fork_repo,
                github_export_branch=export_branch,
                export_status=EXPORT_STATUS_FAILED,
                merge_method=merge_method,
                processed_at=datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._log_export_result(event, github_repo, result)
        return result

    def _write_native_export_record(
        self,
        *,
        event: MergeEvent,
        github_repo: str,
        github_fork_repo: str,
        export_branch: str,
        github_pr: int,
        export_status: str,
        merge_method: str,
    ) -> None:
        existing = self._store.get_native_export(event.dedup_key)
        self._store.mark_native_export(
            event.dedup_key,
            NativeExportRecord(
                gitcode_repo=event.gitcode_repo_full,
                merge_request_id=event.merge_request_id,
                merge_commit_sha=event.merge_commit_sha,
                github_repo=github_repo,
                github_fork_repo=github_fork_repo,
                github_pr_number=github_pr,
                github_export_branch=export_branch,
                export_status=export_status,
                merge_method=merge_method,
                processed_at=datetime.now(timezone.utc).isoformat(),
                synced_comments=dict(existing.synced_comments) if existing else {},
                review_comment_ids=list(existing.review_comment_ids) if existing else [],
            ),
        )

    def _save_export(
        self,
        *,
        event: MergeEvent,
        github_repo: str,
        github_fork_repo: str,
        export_branch: str,
        github_pr: int,
        export_status: str,
        merge_method: str,
    ) -> NativeExportResult:
        result = NativeExportResult(
            github_pr_number=github_pr,
            github_export_branch=export_branch,
            github_fork_repo=github_fork_repo,
            export_status=export_status,
            merge_method=merge_method,
            merge_request_id=event.merge_request_id,
        )
        self._write_native_export_record(
            event=event,
            github_repo=github_repo,
            github_fork_repo=github_fork_repo,
            export_branch=export_branch,
            github_pr=github_pr,
            export_status=export_status,
            merge_method=merge_method,
        )
        self._log_export_result(event, github_repo, result)
        return result

    @staticmethod
    def _log_export_result(
        event: MergeEvent,
        github_repo: str,
        result: NativeExportResult,
    ) -> None:
        log(
            "bot0",
            "native export "
            f"gitcode_repo={event.gitcode_repo_full} "
            f"gitcode_mr_id={event.merge_request_id} "
            f"target_branch={event.target_branch} "
            f"merge_commit_sha={event.merge_commit_sha[:7]} "
            f"github_repo={github_repo} "
            f"github_fork_repo={result.github_fork_repo} "
            f"github_export_branch={result.github_export_branch} "
            f"github_pr_number={result.github_pr_number} "
            f"export_status={result.export_status} "
            f"merge_method={result.merge_method}",
        )
