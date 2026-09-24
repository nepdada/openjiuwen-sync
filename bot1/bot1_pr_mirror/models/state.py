"""Local sync state records (Bot 2 query surface)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from bot1_pr_mirror.models.events import PullRequestEvent


@dataclass
class MirrorSnapshot:
    """One head_sha sync: its own mirror branch and GitCode MR."""

    mirror_branch: str
    head_sha: str
    base_sha: str = ""
    gitcode_pr_number: Optional[int] = None
    synced_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "mirror_branch": self.mirror_branch,
            "head_sha": self.head_sha,
            "gitcode_pr_number": self.gitcode_pr_number,
            "synced_at": self.synced_at,
        }
        if self.base_sha:
            payload["base_sha"] = self.base_sha
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MirrorSnapshot":
        return cls(
            mirror_branch=str(data["mirror_branch"]),
            head_sha=str(data["head_sha"]),
            base_sha=str(data.get("base_sha") or ""),
            gitcode_pr_number=data.get("gitcode_pr_number"),
            synced_at=data.get("synced_at"),
        )


@dataclass
class Bot2Fields:
    """Reserved fields for Bot 2 (CI result writeback)."""

    ci_result_sha: Optional[str] = None
    writeback_status: str = "pending"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class IssueLinkPair:
    github_issue: int
    gitcode_issue: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "github_issue": self.github_issue,
            "gitcode_issue": self.gitcode_issue,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IssueLinkPair":
        return cls(
            github_issue=int(data["github_issue"]),
            gitcode_issue=int(data["gitcode_issue"]),
        )


@dataclass
class IssueLinkTombstone:
    github_issue: int
    gitcode_issue: int
    removed_by: str
    removed_at: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "github_issue": self.github_issue,
            "gitcode_issue": self.gitcode_issue,
            "removed_by": self.removed_by,
            "removed_at": self.removed_at,
        }
        if self.reason:
            payload["reason"] = self.reason
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IssueLinkTombstone":
        return cls(
            github_issue=int(data["github_issue"]),
            gitcode_issue=int(data["gitcode_issue"]),
            removed_by=str(data["removed_by"]),
            removed_at=str(data["removed_at"]),
            reason=str(data.get("reason") or ""),
        )


@dataclass
class PendingIssueLink:
    side: str
    issue: int
    reason: str
    first_seen_at: str
    last_attempt_at: str
    attempts: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "side": self.side,
            "issue": self.issue,
            "reason": self.reason,
            "first_seen_at": self.first_seen_at,
            "last_attempt_at": self.last_attempt_at,
            "attempts": self.attempts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PendingIssueLink":
        return cls(
            side=str(data["side"]),
            issue=int(data["issue"]),
            reason=str(data.get("reason") or ""),
            first_seen_at=str(data.get("first_seen_at") or ""),
            last_attempt_at=str(data.get("last_attempt_at") or ""),
            attempts=int(data.get("attempts") or 1),
        )


@dataclass
class MirrorSyncRecord:
    """One GitHub PR ↔ GitCode mirror mapping."""

    state_key: str
    github_pr: int
    github_repo: str
    mirror_branch: str
    base_branch: str
    gitcode_owner: str
    gitcode_repo: str
    gitcode_pr_number: Optional[int] = None
    last_head_sha: Optional[str] = None
    last_base_sha: Optional[str] = None
    last_sync_at: Optional[str] = None
    ci_triggered_at: Optional[str] = None
    status: str = "active"
    snapshots: list[MirrorSnapshot] = field(default_factory=list)
    bot2: Bot2Fields = field(default_factory=Bot2Fields)
    # GitHub issue numbers awaiting Bot3 mapping for MR↔issue link sync.
    pending_github_issue_links: list[int] = field(default_factory=list)
    # GitCode issue numbers awaiting Bot3 mapping for reverse (GC→GH) link sync.
    pending_gitcode_issue_links: list[int] = field(default_factory=list)
    # GitCode issue numbers currently mirrored onto the MR body (forward sync).
    linked_gitcode_issues: list[int] = field(default_factory=list)
    # GitHub issue numbers currently written onto the PR body (reverse sync).
    linked_github_issues: list[int] = field(default_factory=list)
    # (github_issue, gitcode_issue) pairs for unlink sync / pending preserve.
    linked_issue_pairs: list[tuple[int, int]] = field(default_factory=list)
    known_pairs: list[IssueLinkPair] = field(default_factory=list)
    tombstones: list[IssueLinkTombstone] = field(default_factory=list)
    github_managed_block_hash: Optional[str] = None
    gitcode_managed_block_hash: Optional[str] = None
    # Last successful GraphQL closingIssuesReferences snapshot (GitHub UI unlink).
    last_github_native_issues: list[int] = field(default_factory=list)
    pending_issue_links: list[PendingIssueLink] = field(default_factory=list)
    # True after Paired line confirmed on both bodies (create / already_synced only).
    pair_line_ok: bool = False

    def find_snapshot(self, head_sha: str) -> Optional[MirrorSnapshot]:
        target = (head_sha or "").strip().lower()
        for snapshot in self.snapshots:
            if (snapshot.head_sha or "").strip().lower() == target:
                return snapshot
        return None

    def capped_snapshots(self, max_keep: int) -> list[MirrorSnapshot]:
        """Newest ``max_keep`` snapshots (append order); no-op when within limit."""
        if max_keep <= 0 or len(self.snapshots) <= max_keep:
            return list(self.snapshots)
        return list(self.snapshots[-max_keep:])

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_key": self.state_key,
            "github_pr": self.github_pr,
            "github_repo": self.github_repo,
            "mirror_branch": self.mirror_branch,
            "base_branch": self.base_branch,
            "last_base_sha": self.last_base_sha,
            "gitcode_owner": self.gitcode_owner,
            "gitcode_repo": self.gitcode_repo,
            "gitcode_pr_number": self.gitcode_pr_number,
            "last_head_sha": self.last_head_sha,
            "last_sync_at": self.last_sync_at,
            "ci_triggered_at": self.ci_triggered_at,
            "status": self.status,
            "snapshots": [snapshot.to_dict() for snapshot in self.snapshots],
            "bot2": {
                "ci_result_sha": self.bot2.ci_result_sha,
                "writeback_status": self.bot2.writeback_status,
                "extra": dict(self.bot2.extra),
            },
            "pending_github_issue_links": list(self.pending_github_issue_links),
            "pending_gitcode_issue_links": list(self.pending_gitcode_issue_links),
            "linked_gitcode_issues": list(self.linked_gitcode_issues),
            "linked_github_issues": list(self.linked_github_issues),
            "linked_issue_pairs": [
                [int(github_n), int(gitcode_n)]
                for github_n, gitcode_n in self.linked_issue_pairs
            ],
            "known_pairs": [pair.to_dict() for pair in self.known_pairs],
            "tombstones": [tombstone.to_dict() for tombstone in self.tombstones],
            "github_managed_block_hash": self.github_managed_block_hash,
            "gitcode_managed_block_hash": self.gitcode_managed_block_hash,
            "last_github_native_issues": list(self.last_github_native_issues),
            "pending_issue_links": [
                pending.to_dict() for pending in self.pending_issue_links
            ],
            "pair_line_ok": bool(self.pair_line_ok),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MirrorSyncRecord":
        bot2_raw = data.get("bot2") or {}

        def _int_list(key: str) -> list[int]:
            numbers: list[int] = []
            for item in data.get(key) or []:
                try:
                    numbers.append(int(item))
                except (TypeError, ValueError):
                    continue
            return numbers

        pending_links = _int_list("pending_github_issue_links")
        pending_gitcode_links = _int_list("pending_gitcode_issue_links")
        linked_issues = _int_list("linked_gitcode_issues")
        linked_github = _int_list("linked_github_issues")
        linked_pairs: list[tuple[int, int]] = []
        for item in data.get("linked_issue_pairs") or []:
            try:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    linked_pairs.append((int(item[0]), int(item[1])))
            except (TypeError, ValueError):
                continue

        has_known_pairs = "known_pairs" in data
        known_pairs = [
            IssueLinkPair.from_dict(item)
            for item in (data.get("known_pairs") or [])
        ]
        legacy_unpaired_from_pairs: list[tuple[str, int]] = []
        if not has_known_pairs and linked_pairs:
            known_pairs = []
            for github_n, gitcode_n in linked_pairs:
                if github_n > 0 and gitcode_n > 0:
                    known_pairs.append(
                        IssueLinkPair(
                            github_issue=github_n,
                            gitcode_issue=gitcode_n,
                        )
                    )
                elif github_n > 0 and gitcode_n <= 0:
                    legacy_unpaired_from_pairs.append(("github", github_n))
                elif gitcode_n > 0:
                    legacy_unpaired_from_pairs.append(("gitcode", gitcode_n))

        tombstones = [
            IssueLinkTombstone.from_dict(item)
            for item in (data.get("tombstones") or [])
        ]

        has_pending_issue_links = "pending_issue_links" in data
        pending_issue_links = [
            PendingIssueLink.from_dict(item)
            for item in (data.get("pending_issue_links") or [])
        ]
        if not has_pending_issue_links:
            pending_seen: set[tuple[str, int]] = set()
            pending_issue_links = []

            def _append_pending(side: str, issue: int, *, reason: str) -> None:
                key = (side, issue)
                if key in pending_seen:
                    return
                pending_seen.add(key)
                pending_issue_links.append(
                    PendingIssueLink(
                        side=side,
                        issue=issue,
                        reason=reason,
                        first_seen_at="",
                        last_attempt_at="",
                    )
                )

            for issue in pending_links:
                _append_pending("github", issue, reason="")
            for issue in pending_gitcode_links:
                _append_pending("gitcode", issue, reason="")

            for side, issue in legacy_unpaired_from_pairs:
                _append_pending(side, issue, reason="legacy_unpaired")

            paired_github = {
                github_n
                for github_n, gitcode_n in linked_pairs
                if github_n > 0 and gitcode_n > 0
            }
            paired_gitcode = {
                gitcode_n
                for github_n, gitcode_n in linked_pairs
                if github_n > 0 and gitcode_n > 0
            }
            for issue in linked_github:
                if issue not in paired_github:
                    _append_pending("github", issue, reason="legacy_unpaired")
            for issue in linked_issues:
                if issue not in paired_gitcode:
                    _append_pending("gitcode", issue, reason="legacy_unpaired")

        return cls(
            state_key=str(data["state_key"]),
            github_pr=int(data["github_pr"]),
            github_repo=str(data["github_repo"]),
            mirror_branch=str(data["mirror_branch"]),
            base_branch=str(data.get("base_branch") or "main"),
            last_base_sha=data.get("last_base_sha"),
            gitcode_owner=str(data["gitcode_owner"]),
            gitcode_repo=str(data["gitcode_repo"]),
            gitcode_pr_number=data.get("gitcode_pr_number"),
            last_head_sha=data.get("last_head_sha"),
            last_sync_at=data.get("last_sync_at"),
            ci_triggered_at=data.get("ci_triggered_at"),
            status=str(data.get("status") or "active"),
            snapshots=[
                MirrorSnapshot.from_dict(item)
                for item in (data.get("snapshots") or [])
            ],
            bot2=Bot2Fields(
                ci_result_sha=bot2_raw.get("ci_result_sha"),
                writeback_status=str(bot2_raw.get("writeback_status") or "pending"),
                extra=dict(bot2_raw.get("extra") or {}),
            ),
            pending_github_issue_links=pending_links,
            pending_gitcode_issue_links=pending_gitcode_links,
            linked_gitcode_issues=linked_issues,
            linked_github_issues=linked_github,
            linked_issue_pairs=linked_pairs,
            known_pairs=known_pairs,
            tombstones=tombstones,
            github_managed_block_hash=data.get("github_managed_block_hash"),
            gitcode_managed_block_hash=data.get("gitcode_managed_block_hash"),
            last_github_native_issues=_int_list("last_github_native_issues"),
            pending_issue_links=pending_issue_links,
            pair_line_ok=bool(data.get("pair_line_ok")),
        )


@dataclass
class PendingPR:
    """GitHub PR waiting for mirror sync (poll discovery or manual enqueue)."""

    state_key: str
    github_repo: str
    github_pr: int
    head_repo: str
    head_ref: str
    head_sha: str
    base_repo: str
    base_ref: str
    base_sha: str
    pr_title: str
    pr_url: str
    last_action: str
    queued_at: str
    updated_at: str
    github_user: str = ""
    pr_body: str = ""
    cla_guidance_posted: bool = False
    cla_recheck_head_sha: str = ""
    lfs_warning_posted: bool = False
    mirror_block_reason: str = ""
    blocked_head_sha: str = ""
    labels: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_key": self.state_key,
            "github_repo": self.github_repo,
            "github_pr": self.github_pr,
            "head_repo": self.head_repo,
            "head_ref": self.head_ref,
            "head_sha": self.head_sha,
            "base_repo": self.base_repo,
            "base_ref": self.base_ref,
            "base_sha": self.base_sha,
            "pr_title": self.pr_title,
            "pr_url": self.pr_url,
            "pr_body": self.pr_body,
            "github_user": self.github_user,
            "last_action": self.last_action,
            "queued_at": self.queued_at,
            "updated_at": self.updated_at,
            "cla_guidance_posted": self.cla_guidance_posted,
            "cla_recheck_head_sha": self.cla_recheck_head_sha,
            "lfs_warning_posted": self.lfs_warning_posted,
            "mirror_block_reason": self.mirror_block_reason,
            "blocked_head_sha": self.blocked_head_sha,
            "labels": list(self.labels),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PendingPR":
        return cls(
            state_key=str(data["state_key"]),
            github_repo=str(data["github_repo"]),
            github_pr=int(data["github_pr"]),
            head_repo=str(data["head_repo"]),
            head_ref=str(data["head_ref"]),
            head_sha=str(data["head_sha"]),
            base_repo=str(data["base_repo"]),
            base_ref=str(data["base_ref"]),
            base_sha=str(data["base_sha"]),
            pr_title=str(data.get("pr_title") or ""),
            pr_url=str(data.get("pr_url") or ""),
            pr_body=str(data.get("pr_body") or ""),
            github_user=str(data.get("github_user") or ""),
            last_action=str(data.get("last_action") or ""),
            queued_at=str(data.get("queued_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
            cla_guidance_posted=bool(data.get("cla_guidance_posted")),
            cla_recheck_head_sha=str(data.get("cla_recheck_head_sha") or ""),
            lfs_warning_posted=bool(data.get("lfs_warning_posted")),
            mirror_block_reason=str(data.get("mirror_block_reason") or ""),
            blocked_head_sha=str(data.get("blocked_head_sha") or ""),
            labels=tuple(
                str(item).strip()
                for item in (data.get("labels") or [])
                if str(item).strip()
            ),
        )

    def to_event(self) -> PullRequestEvent:
        return PullRequestEvent(
            action=self.last_action,
            delivery_id="",
            github_pr=self.github_pr,
            head_repo=self.head_repo,
            head_ref=self.head_ref,
            head_sha=self.head_sha,
            base_repo=self.base_repo,
            base_ref=self.base_ref,
            base_sha=self.base_sha,
            merged=False,
            pr_title=self.pr_title,
            pr_url=self.pr_url,
            github_user=self.github_user,
            pr_body=self.pr_body,
            labels=self.labels,
        )


@dataclass
class ProcessResult:
    """Outcome of handling one webhook event."""

    action: str
    state_key: str
    skipped: bool
    reason: str
    head_sha: str = ""
    mirror_branch: str = ""
    gitcode_pr_number: Optional[int] = None
    ci_triggered: bool = False
