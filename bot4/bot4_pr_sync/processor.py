"""Bot4 processor: sync eligible GitCode open PRs to GitHub."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx
from gitcode_api import GitCode

from bot4_pr_sync.author_identity import AuthorIdentity, resolve_fork_repo
from bot4_pr_sync.body_rewrite import rewrite_gitcode_mr_body_for_github
from bot4_pr_sync.config import Bot4Config
from bot4_pr_sync.events import OpenPrEvent
from bot4_pr_sync.filters import evaluate_sync_gate
from bot4_pr_sync.git_sync import GitCodeToGitHubSync, GitSyncError
from bot4_pr_sync.github_client import GitHubSyncClient
from bot4_pr_sync.github_fork_repo import (
    ensure_github_fork_repo,
    github_pr_head_from_fork,
    verify_fork_belongs_to_upstream,
)
from bot4_pr_sync.metadata import (
    bot4_branch_name,
    bot4_managed_body_equivalent,
    parse_bot4_meta,
    strip_bot4_meta,
    upsert_bot4_meta,
)
from bot4_pr_sync.mirror import resolve_github_repo
from bot4_pr_sync.mr_details import GitCodeMrDetails, parse_mr_details, resolve_fetch_spec
from bot4_pr_sync.state import PrMapping, StateStore
from shared.config import MirrorTarget
from shared.backport_pr import title_is_backport_pr
from shared.issue_links import preserve_related_issues_block, strip_related_issues_block
from shared.pr_pair_line import strip_pr_pair_line, upsert_pr_pair_line
from shared.logging.console import log
from shared.utils.sha import normalize_sha

# GitCode fires description/title-only changes as update/updated more often than
# edit/edited; both must refresh GitHub title/body when the SHA is unchanged.
_TITLE_BODY_EDIT_ACTIONS = frozenset({"edit", "edited", "update", "updated"})


def _author_create_retryable(exc: httpx.HTTPStatusError) -> bool:
    """True when PR create failed on author identity, not the payload.

    GitHub returns 403 for permission errors and 422 with
    ``must be a collaborator`` when the fork repo belongs to a third party
    the author cannot reach -- both are safe to retry as the App/bot identity.
    """
    if exc.response.status_code == 403:
        return True
    if exc.response.status_code != 422:
        return False
    text = ""
    try:
        payload = exc.response.json()
        if isinstance(payload, dict):
            text = str(payload.get("errors", ""))
    except ValueError:
        text = ""
    return "must be a collaborator" in (text or str(exc)).lower()


@dataclass(frozen=True)
class ProcessResult:
    action: str
    github_pr: int = 0
    reason: str = ""


class PrSyncProcessor:
    def __init__(
        self,
        config: Bot4Config,
        store: StateStore,
        *,
        gitcode: GitCode,
        github: GitHubSyncClient,
        github_fork: GitHubSyncClient | None = None,
        issue_link_reconciler: object | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._gitcode = gitcode
        self._github = github
        self._github_fork = github_fork or github
        self._issue_link_reconciler = issue_link_reconciler
        # Per-member GitHub clients keyed by lowercase GitCode author login.
        self._author_clients: dict[str, GitHubSyncClient] = {}

    def process(self, event: OpenPrEvent) -> str:
        result = self._process(event)
        return result.action

    def _maybe_reconcile_issue_links(self, gitcode_repo: str, gitcode_mr: int) -> None:
        """Run one issue-link reconcile after a successful PR sync (best-effort)."""
        if self._issue_link_reconciler is None:
            return
        if not getattr(self._config, "enable_issue_link_sync", False):
            return
        bot3_path = getattr(self._config, "bot3_state_file", None)
        if bot3_path is None or not Path(bot3_path).is_file():
            return
        mapping = self._store.get_mapping(gitcode_repo, gitcode_mr)
        if mapping is None or not mapping.is_active:
            return
        try:
            self._issue_link_reconciler.reconcile(mapping)
        except Exception as exc:  # noqa: BLE001 - never fail the PR sync on reconcile
            log(
                "bot4",
                f"post-sync issue-link reconcile warning for "
                f"{gitcode_repo}!{gitcode_mr}: {exc}",
            )
    def _process(self, event: OpenPrEvent) -> ProcessResult:
        # Do not mark delivery until success — failed events must remain retryable.
        if event.delivery_id and self._store.has_delivery(event.delivery_id):
            log("bot4", f"skip duplicate delivery={event.delivery_id} {event.state_key}")
            return ProcessResult(action="skipped", reason="duplicate_delivery")

        if event.is_mapping_drop:
            return self._handle_mapping_drop(event)

        if event.is_cleanup:
            return self._handle_cleanup(event)

        mapped = resolve_github_repo(self._config.mirror_map, event.gitcode_repo_full)
        if mapped.status != "ok":
            log(
                "bot4",
                f"skip unmapped gitcode repo {event.gitcode_repo_full} status={mapped.status}",
            )
            return ProcessResult(action="skipped", reason=f"repo_{mapped.status}")

        github_repo = mapped.github_repo
        target = self._config.mirror_map.resolve_gitcode_target(
            event.gitcode_owner, event.gitcode_repo
        )
        if target is None:
            return ProcessResult(action="skipped", reason="missing_target")

        try:
            mr = self._load_mr_details(event)
        except Exception as exc:  # noqa: BLE001
            log("bot4", f"load MR failed {event.state_key}: {exc}")
            return ProcessResult(action="skipped", reason="load_mr_failed")

        labels = self._resolve_labels(event, mr)
        gate = evaluate_sync_gate(
            state=mr.state,
            labels=labels,
            cla_yes_label=self._config.cla_yes_label,
            conflicted_label=self._config.conflicted_label,
            body=mr.description,
            skip_cla_check=self._config.skip_cla_check,
        )
        if not gate.ok:
            log("bot4", f"skip {event.state_key} reason={gate.reason}")
            # Eligible-skip (bot1 mirror / no CLA) is stable — mark to avoid retries.
            if gate.reason in {"bot1_mirror_mr", "missing_cla_yes", "conflicted", "not_open"}:
                self._store.mark_delivery(event.delivery_id)
            return ProcessResult(action="skipped", reason=gate.reason)

        if not mr.head_sha and not mr.source_branch:
            return ProcessResult(action="skipped", reason="missing_source_ref")
        if not mr.target_branch:
            return ProcessResult(action="skipped", reason="missing_target_branch")

        github_fork_repo = self._config.resolve_github_fork_repo(github_repo)
        if not github_fork_repo:
            log("bot4", f"skip {event.state_key}: missing github fork repo for {github_repo}")
            return ProcessResult(action="skipped", reason="missing_github_fork_repo")

        identity = self._config.author_pr_tokens.get((mr.author_login or "").lower())
        member_fork_repo = ""
        if identity is not None:
            member_fork_repo = resolve_fork_repo(identity, github_repo) or ""

        branch = bot4_branch_name(mr.merge_request_id, prefix=self._config.branch_prefix)
        head_sha = normalize_sha(mr.head_sha)
        existing_meta = parse_bot4_meta(mr.description)
        cached = self._store.get_mapping(event.gitcode_repo_full, mr.merge_request_id)

        if (
            head_sha
            and cached
            and cached.github_pr > 0
            and self._config.mirror_map.same_github(cached.github_repo, github_repo)
            and cached.head_sha == head_sha
            and existing_meta
            and existing_meta.github_pr == cached.github_pr
            and existing_meta.github_branch == branch
        ):
            if event.action in _TITLE_BODY_EDIT_ACTIONS:
                return self._sync_title_body_only(
                    event=event,
                    mr=mr,
                    github_repo=github_repo,
                    github_pr=cached.github_pr,
                    branch=branch,
                )
            log(
                "bot4",
                f"skip {event.state_key}: already synced sha={head_sha[:7]} "
                f"github={github_repo}#{cached.github_pr}",
            )
            self._store.mark_delivery(event.delivery_id)
            return ProcessResult(
                action="skipped",
                github_pr=cached.github_pr,
                reason="already_synced",
            )

        workdir = self._config.git_workdir / github_repo.replace("/", "__")
        # Member fork: when the author has a fork identity, push there so the
        # PR author can be the member (the bot's fork is invisible to them).
        push_fork_repo = member_fork_repo or github_fork_repo
        push_token = identity.token if member_fork_repo and identity else ""

        try:
            # Private forks are often visible only to GITHUB_FORK_TOKEN (PAT),
            # not the GitHub App installation used for upstream PR APIs.
            ensure_github_fork_repo(
                self._author_push_client(identity) if member_fork_repo else self._github_fork,
                upstream_repo=github_repo,
                fork_repo=push_fork_repo,
            )
            verify_fork_belongs_to_upstream(
                self._github_fork,
                upstream_repo=github_repo,
                fork_repo=push_fork_repo,
            )
            push_sha = self._push_branch(
                target=target,
                github_repo=github_repo,
                github_fork_repo=push_fork_repo,
                workdir=workdir,
                mr=mr,
                branch=branch,
                fork_token=push_token,
            )
        except (GitSyncError, httpx.HTTPStatusError, ValueError) as exc:
            log("bot4", f"push/fork failed {event.state_key}: {exc}")
            return ProcessResult(action="skipped", reason="push_failed")

        head = github_pr_head_from_fork(self._github_fork, push_fork_repo, branch)
        existing_pr = self._resolve_existing_github_pr(
            event=event,
            github_repo=github_repo,
            head=head,
            mr=mr,
        )

        meta_fields = {
            "schema_version": "1",
            "source": "gitcode",
            "gitcode_repo": event.gitcode_repo_full,
            "gitcode_mr": str(mr.merge_request_id),
            "github_repo": github_repo,
            "github_branch": branch,
        }

        try:
            if existing_pr:
                github_pr = existing_pr
                meta_fields["github_pr"] = str(github_pr)
                visible_body = self._github_visible_body(
                    mr.description,
                    github_repo=github_repo,
                    gitcode_mr=mr.merge_request_id,
                    github_pr=github_pr,
                    title=mr.title,
                    web_url=mr.web_url,
                    gitcode_repo_full=event.gitcode_repo_full,
                )
                previous_body = ""
                try:
                    previous_body = str(
                        self._github.get_pull_request(github_repo, github_pr).get("body")
                        or ""
                    )
                except Exception as exc:  # noqa: BLE001 - still sync body without fence
                    log(
                        "bot4",
                        f"fetch github body before update failed "
                        f"{github_repo}#{github_pr}: {exc}",
                    )
                body = upsert_bot4_meta(
                    preserve_related_issues_block(visible_body, previous_body),
                    fields=meta_fields,
                )
                # Skip body when only managed-block order differs (e.g. related vs meta).
                update_kwargs: dict[str, str] = {"title": mr.title}
                if not bot4_managed_body_equivalent(body, previous_body):
                    update_kwargs["body"] = body
                self._author_pr_client(mr).update_pull_request(
                    github_repo,
                    github_pr,
                    **update_kwargs,
                )
                action = "updated"
            else:
                # Include bot4-pr-sync-meta on create so Bot1's opened webhook can skip
                # before the follow-up update fills in github_pr.
                visible_body = self._github_visible_body(
                    mr.description,
                    github_repo=github_repo,
                    gitcode_mr=mr.merge_request_id,
                    github_pr=0,
                    title=mr.title,
                    web_url=mr.web_url,
                    gitcode_repo_full=event.gitcode_repo_full,
                )
                create_fields = {**meta_fields, "github_pr": "0"}
                create_body = upsert_bot4_meta(visible_body, fields=create_fields)
                author_client = self._author_pr_client(mr)
                try:
                    github_pr = author_client.create_pull_request(
                        github_repo,
                        title=mr.title,
                        body=create_body,
                        head=head,
                        base=mr.target_branch,
                        maintainer_can_modify=False,
                    )
                except httpx.HTTPStatusError as exc:
                    if _author_create_retryable(exc):
                        # Author token may lack repo scope or collab on the
                        # fork: fall back to the App identity.
                        log(
                            "bot4",
                            f"author token create failed {event.state_key}: "
                            f"{GitHubSyncClient.http_error_detail(exc)}; "
                            "falling back to app identity",
                        )
                        github_pr = self._github.create_pull_request(
                            github_repo,
                            title=mr.title,
                            body=create_body,
                            head=head,
                            base=mr.target_branch,
                            maintainer_can_modify=False,
                        )
                    else:
                        raise
                meta_fields["github_pr"] = str(github_pr)
                visible_body = self._github_visible_body(
                    mr.description,
                    github_repo=github_repo,
                    gitcode_mr=mr.merge_request_id,
                    github_pr=github_pr,
                    title=mr.title,
                    web_url=mr.web_url,
                    gitcode_repo_full=event.gitcode_repo_full,
                )
                body = upsert_bot4_meta(visible_body, fields=meta_fields)
                author_client.update_pull_request(github_repo, github_pr, body=body)
                action = "created"
        except httpx.HTTPStatusError as exc:
            log(
                "bot4",
                f"github PR upsert failed {event.state_key}: {GitHubSyncClient.http_error_detail(exc)}",
            )
            return ProcessResult(action="skipped", reason="github_pr_failed")

        try:
            labels_on_pr = self._github.list_issue_labels(github_repo, github_pr)
            if self._config.sync_managed_label not in labels_on_pr:
                self._github.add_labels(
                    github_repo, github_pr, [self._config.sync_managed_label]
                )
        except httpx.HTTPStatusError as exc:
            log(
                "bot4",
                f"label sync-managed failed {github_repo}#{github_pr}: "
                f"{GitHubSyncClient.http_error_detail(exc)}",
            )

        try:
            self._write_gitcode_meta(
                event=event,
                mr=mr,
                fields=meta_fields,
            )
        except Exception as exc:  # noqa: BLE001
            log("bot4", f"gitcode meta write failed {event.state_key}: {exc}")

        self._store.upsert_mapping(
            self._mapping_for_upsert(
                event=event,
                mr=mr,
                github_repo=github_repo,
                github_pr=github_pr,
                branch=branch,
                github_fork_repo=github_fork_repo,
                head_sha=push_sha,
                cached=cached,
            )
        )
        self._store.mark_delivery(event.delivery_id)
        log(
            "bot4",
            f"{action} github PR {github_repo}#{github_pr} "
            f"from {event.state_key} branch={branch} sha={push_sha[:7]}",
        )
        self._maybe_reconcile_issue_links(event.gitcode_repo_full, mr.merge_request_id)
        return ProcessResult(action=action, github_pr=github_pr)

    def _handle_mapping_drop(self, event: OpenPrEvent) -> ProcessResult:
        """Tombstone Bot4 mapping after GitCode merge. Does not touch GitHub (Bot0).

        Keeps ``github_pr`` so later body rewrite can still resolve the MR link.
        """
        mapped = resolve_github_repo(self._config.mirror_map, event.gitcode_repo_full)
        if mapped.status != "ok":
            log(
                "bot4",
                f"mapping drop skip unmapped gitcode repo {event.gitcode_repo_full} "
                f"status={mapped.status}",
            )
            self._store.mark_delivery(event.delivery_id)
            return ProcessResult(action="skipped", reason=f"repo_{mapped.status}")

        tombstoned = self._store.tombstone_mapping(
            event.gitcode_repo_full, event.merge_request_id
        )
        self._store.mark_delivery(event.delivery_id)
        if tombstoned:
            log("bot4", f"mapping tombstoned after merge {event.state_key}")
        else:
            log("bot4", f"mapping drop noop {event.state_key}: no bot4 mapping")
        return ProcessResult(
            action="mapping_dropped" if tombstoned else "skipped",
            reason="merged" if tombstoned else "no_mapping",
        )

    def _handle_cleanup(self, event: OpenPrEvent) -> ProcessResult:
        """Close the mirrored GitHub PR and delete the fork branch (Bot1 reverse)."""
        mapped = resolve_github_repo(self._config.mirror_map, event.gitcode_repo_full)
        if mapped.status != "ok":
            log(
                "bot4",
                f"cleanup skip unmapped gitcode repo {event.gitcode_repo_full} "
                f"status={mapped.status}",
            )
            self._store.mark_delivery(event.delivery_id)
            return ProcessResult(action="skipped", reason=f"repo_{mapped.status}")

        github_repo = mapped.github_repo
        mapping = self._resolve_cleanup_mapping(event, github_repo=github_repo)
        if mapping is None:
            log("bot4", f"cleanup skip {event.state_key}: no bot4 mapping")
            self._store.mark_delivery(event.delivery_id)
            return ProcessResult(action="skipped", reason="no_mapping")

        github_pr = mapping.github_pr
        branch = mapping.github_branch or bot4_branch_name(
            event.merge_request_id, prefix=self._config.branch_prefix
        )
        github_fork_repo = (
            mapping.github_fork_repo
            or self._config.resolve_github_fork_repo(github_repo)
            or ""
        )

        if github_pr > 0:
            try:
                state = self._github.get_pr_state(github_repo, github_pr)
            except httpx.HTTPStatusError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    state = None
                else:
                    log(
                        "bot4",
                        f"cleanup get PR state failed {github_repo}#{github_pr}: "
                        f"{GitHubSyncClient.http_error_detail(exc)}",
                    )
                    return ProcessResult(action="skipped", reason="github_pr_state_failed")
            if state == "open":
                try:
                    self._github.close_pull_request(github_repo, github_pr)
                    log("bot4", f"cleanup closed github PR {github_repo}#{github_pr}")
                except httpx.HTTPStatusError as exc:
                    log(
                        "bot4",
                        f"cleanup close PR failed {github_repo}#{github_pr}: "
                        f"{GitHubSyncClient.http_error_detail(exc)}",
                    )
                    return ProcessResult(action="skipped", reason="github_pr_close_failed")
            elif state:
                log(
                    "bot4",
                    f"cleanup github PR {github_repo}#{github_pr} already state={state}",
                )

        if github_fork_repo and branch:
            try:
                self._github_fork.delete_branch(github_fork_repo, branch)
                log(
                    "bot4",
                    f"cleanup deleted fork branch {github_fork_repo}:{branch}",
                )
            except httpx.HTTPStatusError as exc:
                log(
                    "bot4",
                    f"cleanup delete branch warning {github_fork_repo}:{branch}: "
                    f"{GitHubSyncClient.http_error_detail(exc)}",
                )
                # Branch delete is best-effort; still clear state so close is not stuck.
        elif branch and not github_fork_repo:
            log(
                "bot4",
                f"cleanup skip branch delete for {event.state_key}: "
                f"missing github fork repo for {github_repo}",
            )

        self._store.remove_mapping(event.gitcode_repo_full, event.merge_request_id)
        self._store.mark_delivery(event.delivery_id)
        log(
            "bot4",
            f"cleaned {event.state_key} github={github_repo}#{github_pr} branch={branch}",
        )
        return ProcessResult(action="cleaned", github_pr=github_pr, reason="closed")

    def _resolve_cleanup_mapping(
        self,
        event: OpenPrEvent,
        *,
        github_repo: str,
    ) -> Optional[PrMapping]:
        cached = self._store.get_mapping(event.gitcode_repo_full, event.merge_request_id)
        if (
            cached
            and cached.github_pr > 0
            and (
                not cached.github_repo
                or self._config.mirror_map.same_github(cached.github_repo, github_repo)
            )
        ):
            fork_repo = cached.github_fork_repo or self._config.resolve_github_fork_repo(
                github_repo
            )
            branch = cached.github_branch or bot4_branch_name(
                event.merge_request_id, prefix=self._config.branch_prefix
            )
            return PrMapping(
                gitcode_repo=event.gitcode_repo_full,
                gitcode_mr=event.merge_request_id,
                github_repo=cached.github_repo or github_repo,
                github_pr=cached.github_pr,
                github_branch=branch,
                github_fork_repo=fork_repo or "",
                head_sha=cached.head_sha,
            )

        try:
            mr = self._load_mr_details(event)
        except Exception as exc:  # noqa: BLE001
            log("bot4", f"cleanup load MR failed {event.state_key}: {exc}")
            mr = None

        body = (mr.description if mr is not None else "") or event.description
        meta = parse_bot4_meta(body)
        if meta is None:
            return None
        if not self._config.mirror_map.same_github(meta.github_repo, github_repo):
            log(
                "bot4",
                f"cleanup meta github_repo mismatch {event.state_key}: "
                f"{meta.github_repo} != {github_repo}",
            )
            return None
        fork_repo = self._config.resolve_github_fork_repo(github_repo) or ""
        return PrMapping(
            gitcode_repo=event.gitcode_repo_full,
            gitcode_mr=event.merge_request_id,
            github_repo=github_repo,
            github_pr=meta.github_pr,
            github_branch=meta.github_branch
            or bot4_branch_name(event.merge_request_id, prefix=self._config.branch_prefix),
            github_fork_repo=fork_repo,
        )

    def _resolve_labels(self, event: OpenPrEvent, mr: GitCodeMrDetails) -> tuple[str, ...]:
        """Merge webhook/API labels with an explicit list_labels call when needed."""
        names: list[str] = []
        seen: set[str] = set()

        def add(items: tuple[str, ...] | list[str]) -> None:
            for name in items:
                text = str(name).strip()
                if text and text not in seen:
                    seen.add(text)
                    names.append(text)

        add(mr.labels)
        add(event.labels)
        # pulls.get often omits labels; list_labels is authoritative for the CLA gate.
        try:
            remote = self._gitcode.pulls.list_labels(
                number=mr.merge_request_id,
                owner=event.gitcode_owner,
                repo=event.gitcode_repo,
            )
        except Exception as exc:  # noqa: BLE001
            log("bot4", f"list_labels failed {event.state_key}: {exc}")
            return tuple(names)
        if isinstance(remote, list):
            for item in remote:
                if isinstance(item, str):
                    add((item,))
                elif isinstance(item, dict):
                    add((str(item.get("name") or item.get("title") or ""),))
                else:
                    add(
                        (
                            str(
                                getattr(item, "name", None)
                                or getattr(item, "title", None)
                                or ""
                            ),
                        )
                    )
        return tuple(names)

    def _load_mr_details(self, event: OpenPrEvent) -> GitCodeMrDetails:
        last_error: Exception | None = None
        for number in event.pr_lookup_numbers or (event.merge_request_id,):
            try:
                pull = self._gitcode.pulls.get(
                    number=number,
                    owner=event.gitcode_owner,
                    repo=event.gitcode_repo,
                )
                return parse_mr_details(
                    pull,
                    fallback_mr_id=event.merge_request_id,
                    fallback_title=event.title,
                    fallback_description=event.description,
                    fallback_source_branch=event.source_branch,
                    fallback_target_branch=event.target_branch,
                    fallback_head_sha=event.head_sha,
                    fallback_labels=event.labels,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        raise RuntimeError("unable to load GitCode MR details")

    def _author_pr_client(self, mr: GitCodeMrDetails) -> GitHubSyncClient:
        """GitHub client bound to the MR author's own PAT when configured.

        Falls back to the shared App client so unmapped authors keep working.
        The token only backs the *PR create/update* calls (author identity);
        fork pushes use the member's fork token when a member fork is set,
        otherwise the bot's GITHUB_FORK_TOKEN.
        """
        login = (mr.author_login or "").strip().lower()
        identity = self._config.author_pr_tokens.get(login) if login else None
        if identity is None:
            return self._github
        cached = self._author_clients.get(login)
        if cached is not None:
            return cached
        client = GitHubSyncClient(identity.token, timeout=self._config.api_timeout_seconds)
        self._author_clients[login] = client
        log("bot4", f"pr author identity login={login} (per-member token)")
        return client

    def _author_push_client(
        self, identity: Optional[AuthorIdentity]
    ) -> GitHubSyncClient:
        """Client for fork creation/push when pushing to a member's fork."""
        assert identity is not None
        login = f"fork-push:{identity.fork_repo}"
        cached = self._author_clients.get(login)
        if cached is not None:
            return cached
        client = GitHubSyncClient(identity.token, timeout=self._config.api_timeout_seconds)
        self._author_clients[login] = client
        return client

    def _push_branch(
        self,
        *,
        target: MirrorTarget,
        github_repo: str,
        github_fork_repo: str,
        workdir: Path,
        mr: GitCodeMrDetails,
        branch: str,
        fork_token: str = "",
    ) -> str:
        push_sha = normalize_sha(mr.head_sha)
        if not push_sha:
            raise GitSyncError("missing head sha for Bot4 push")
        fetch_spec = resolve_fetch_spec(mr) or push_sha
        syncer = GitCodeToGitHubSync(
            workdir=workdir,
            github_remote_url=self._config.github_remote_url(
                github_repo,
                token=fork_token or self._config.github_fork_token,
            ),
            gitcode_remote_url=self._config.gitcode_remote_url(target),
            github_fork_remote_url=self._config.github_fork_remote_url(
                github_fork_repo, token=fork_token or None
            ),
        )
        pushed = syncer.push_gitcode_ref_to_github_branch(
            fetch_spec=fetch_spec,
            commit_sha=push_sha,
            github_branch=branch,
            force_push=self._config.force_push,
            push_remote="github-fork",
        )
        self._github_fork.wait_for_branch_sha(github_fork_repo, branch, pushed)
        return pushed

    def _resolve_existing_github_pr(
        self,
        *,
        event: OpenPrEvent,
        github_repo: str,
        head: str,
        mr: GitCodeMrDetails,
    ) -> Optional[int]:
        candidates: list[int] = []
        cached = self._store.get_mapping(event.gitcode_repo_full, mr.merge_request_id)
        if cached and cached.github_pr > 0 and self._config.mirror_map.same_github(
            cached.github_repo, github_repo
        ):
            candidates.append(cached.github_pr)

        meta = parse_bot4_meta(mr.description)
        if (
            meta
            and self._config.mirror_map.same_github(meta.github_repo, github_repo)
            and meta.github_pr > 0
        ):
            if meta.github_pr not in candidates:
                candidates.append(meta.github_pr)

        found_open = self._github.find_pull_request_by_head(github_repo, head, state="open")
        if found_open and found_open not in candidates:
            candidates.insert(0, found_open)

        for number in candidates:
            try:
                state = self._github.get_pr_state(github_repo, number)
            except httpx.HTTPStatusError:
                continue
            if state == "open":
                return number
            log(
                "bot4",
                f"ignore non-open github PR {github_repo}#{number} state={state!r} "
                f"for {event.state_key}",
            )

        # Do not reuse closed/merged PRs — create a fresh one instead.
        return None

    def _github_visible_body(
        self,
        description: str,
        *,
        github_repo: str,
        gitcode_mr: int,
        github_pr: int = 0,
        title: str = "",
        web_url: str = "",
        gitcode_repo_full: str = "",
    ) -> str:
        """Strip managed blocks, rewrite links, prepend Paired line when both numbers known."""
        del title  # title no longer embedded in visible attribution
        visible = strip_pr_pair_line(strip_bot4_meta(description))
        visible = strip_related_issues_block(visible)
        rewritten = rewrite_gitcode_mr_body_for_github(
            visible,
            github_repo=github_repo,
            bot3_state_file=self._config.bot3_state_file,
            bot1_state_file=self._config.bot1_state_file,
            bot0_state_file=self._config.bot0_state_file,
            store=self._store,
            mirror_map=self._config.mirror_map,
        )
        if int(github_pr) <= 0 or int(gitcode_mr) <= 0:
            return rewritten
        gitcode_owner = ""
        gitcode_repo = ""
        if gitcode_repo_full and "/" in gitcode_repo_full:
            gitcode_owner, gitcode_repo = gitcode_repo_full.split("/", 1)
        return upsert_pr_pair_line(
            rewritten,
            github_pr=int(github_pr),
            gitcode_mr=int(gitcode_mr),
            github_repo=github_repo,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_url=(web_url or "").strip(),
        )

    def _sync_title_body_only(
        self,
        *,
        event: OpenPrEvent,
        mr: GitCodeMrDetails,
        github_repo: str,
        github_pr: int,
        branch: str,
    ) -> ProcessResult:
        """Same-SHA edit: patch GitHub title/body without pushing commits."""
        visible_body = self._github_visible_body(
            mr.description,
            github_repo=github_repo,
            gitcode_mr=mr.merge_request_id,
            github_pr=github_pr,
            title=mr.title,
            web_url=mr.web_url,
            gitcode_repo_full=event.gitcode_repo_full,
        )
        meta_fields = {
            "schema_version": "1",
            "source": "gitcode",
            "gitcode_repo": event.gitcode_repo_full,
            "gitcode_mr": str(mr.merge_request_id),
            "github_repo": github_repo,
            "github_pr": str(github_pr),
            "github_branch": branch,
        }
        previous_body = ""
        try:
            previous_body = str(
                self._github.get_pull_request(github_repo, github_pr).get("body") or ""
            )
        except Exception as exc:  # noqa: BLE001
            log(
                "bot4",
                f"fetch github body before title/body sync failed "
                f"{github_repo}#{github_pr}: {exc}",
            )
        body = upsert_bot4_meta(
            preserve_related_issues_block(visible_body, previous_body),
            fields=meta_fields,
        )
        update_kwargs: dict[str, str] = {"title": mr.title}
        if not bot4_managed_body_equivalent(body, previous_body):
            update_kwargs["body"] = body
        try:
            self._github.update_pull_request(
                github_repo,
                github_pr,
                **update_kwargs,
            )
        except httpx.HTTPStatusError as exc:
            log(
                "bot4",
                f"title/body sync failed {event.state_key} -> {github_repo}#{github_pr}: "
                f"{GitHubSyncClient.http_error_detail(exc)}",
            )
            return ProcessResult(action="skipped", reason="github_pr_failed")

        try:
            self._write_gitcode_meta(event=event, mr=mr, fields=meta_fields)
        except Exception as exc:  # noqa: BLE001
            log("bot4", f"gitcode meta write failed {event.state_key}: {exc}")

        cached = self._store.get_mapping(event.gitcode_repo_full, mr.merge_request_id)
        if cached is not None:
            self._store.upsert_mapping(
                self._mapping_for_upsert(
                    event=event,
                    mr=mr,
                    github_repo=github_repo,
                    github_pr=github_pr,
                    branch=branch,
                    github_fork_repo=cached.github_fork_repo,
                    head_sha=cached.head_sha,
                    cached=cached,
                )
            )

        self._store.mark_delivery(event.delivery_id)
        log(
            "bot4",
            f"updated github PR title/body {github_repo}#{github_pr} "
            f"from {event.state_key} (edit, no push)",
        )
        self._maybe_reconcile_issue_links(event.gitcode_repo_full, mr.merge_request_id)
        return ProcessResult(action="updated", github_pr=github_pr)

    def _mapping_for_upsert(
        self,
        *,
        event: OpenPrEvent,
        mr: GitCodeMrDetails,
        github_repo: str,
        github_pr: int,
        branch: str,
        github_fork_repo: str,
        head_sha: str,
        cached: Optional[PrMapping],
    ) -> PrMapping:
        """Build a PrMapping for upsert, preserving issue-link fields from ``cached``."""
        # Leave updated_at empty so upsert_mapping refreshes it (same as
        # pre-backport bare PrMapping construction).
        return PrMapping(
            gitcode_repo=event.gitcode_repo_full,
            gitcode_mr=mr.merge_request_id,
            github_repo=github_repo,
            github_pr=github_pr,
            github_branch=branch,
            github_fork_repo=github_fork_repo or "",
            head_sha=head_sha or "",
            merged_at=cached.merged_at if cached else "",
            status=cached.status if cached else "active",
            known_pairs=list(cached.known_pairs) if cached else [],
            tombstones=list(cached.tombstones) if cached else [],
            pending_issue_links=list(cached.pending_issue_links) if cached else [],
            github_managed_block_hash=(
                cached.github_managed_block_hash if cached else ""
            ),
            gitcode_managed_block_hash=(
                cached.gitcode_managed_block_hash if cached else ""
            ),
            last_github_native_issues=(
                list(cached.last_github_native_issues) if cached else []
            ),
            backport_pr=title_is_backport_pr(mr.title),
        )

    def _write_gitcode_meta(
        self,
        *,
        event: OpenPrEvent,
        mr: GitCodeMrDetails,
        fields: dict[str, str],
    ) -> None:
        visible = strip_bot4_meta(mr.description)
        try:
            github_pr = int(str(fields.get("github_pr") or "0"))
        except ValueError:
            github_pr = 0
        gitcode_mr = mr.merge_request_id
        if github_pr > 0 and gitcode_mr > 0:
            visible = upsert_pr_pair_line(
                visible,
                github_pr=github_pr,
                gitcode_mr=gitcode_mr,
                github_repo=str(fields.get("github_repo") or ""),
                gitcode_owner=event.gitcode_owner,
                gitcode_repo=event.gitcode_repo,
                gitcode_url=(mr.web_url or "").strip(),
            )
        body = upsert_bot4_meta(visible, fields=fields)
        # Avoid noop writes that can retrigger webhooks (including reorder-only
        # moves of related-issues vs bot4-pr-sync-meta).
        if bot4_managed_body_equivalent(body, mr.description):
            return
        self._gitcode.pulls.update(
            number=mr.merge_request_id,
            owner=event.gitcode_owner,
            repo=event.gitcode_repo,
            body=body,
        )
