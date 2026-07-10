"""Writeback request/response models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from bot2_ci_writeback.models.ci_state import CIStatus


@dataclass(frozen=True)
class WritebackPayload:
    github_repo: str
    github_pr: int
    head_sha: str
    status: CIStatus
    comment_body: str = ""
    labels: tuple[str, ...] = ()
    gitcode_comment_id: Optional[str] = None
    parent_gitcode_comment_id: Optional[str] = None
    in_reply_to: Optional[int] = None
    use_review_comment: bool = False
    review_path: str = ""
    review_line: int = 0
    review_start_line: int = 0
    review_commit_sha: str = ""
    review_side: str = "RIGHT"
    gitcode_author: str = ""
    gitcode_author_id: str = ""
    gitcode_created_at: str = ""
    check_run: Optional[dict[str, Any]] = None
    stale: bool = False


@dataclass
class WritebackResult:
    github_repo: str
    github_pr: int
    head_sha: str
    status: CIStatus
    comment_id: Optional[int] = None
    comment_kind: str = "issue"
    review_comment_fallback: bool = False
    labels_applied: list[str] = field(default_factory=list)
    check_run_id: Optional[int] = None


@dataclass
class ProcessOutcome:
    """Auditable result of processing one mirror PR."""

    github_repo: str
    github_pr: int
    head_sha: str
    gitcode_pr_number: int
    ci_status: str
    gitcode_comment_id: Optional[str] = None
    stale: bool = False
    duplicate: bool = False
    skipped: bool = False
    reason: str = ""
    writeback_ok: bool = False
    cleaned_up: bool = False
    error: str = ""

    def to_audit_dict(self) -> dict[str, Any]:
        return {
            "github_repo": self.github_repo,
            "github_pr": self.github_pr,
            "head_sha": self.head_sha,
            "gitcode_pr_number": self.gitcode_pr_number,
            "gitcode_comment_id": self.gitcode_comment_id,
            "ci_status": self.ci_status,
            "stale": self.stale,
            "duplicate": self.duplicate,
            "skipped": self.skipped,
            "reason": self.reason,
            "writeback_ok": self.writeback_ok,
            "cleaned_up": self.cleaned_up,
            "error": self.error,
        }
