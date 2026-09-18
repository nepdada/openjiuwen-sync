"""CI status and scanned mirror PR snapshot."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from bot2_ci_writeback.metadata import MirrorMetadata


class CIStatus(str, Enum):
    RUNNING = "ci-pipeline-running"
    SUCCESSFUL = "ci-pipeline-passed"
    FAILED = "ci-pipeline-failed"
    UNKNOWN = "unknown"

    @property
    def is_terminal(self) -> bool:
        return self in {CIStatus.SUCCESSFUL, CIStatus.FAILED}


CI_LABELS = frozenset({CIStatus.RUNNING, CIStatus.SUCCESSFUL, CIStatus.FAILED})


def status_from_label(name: str) -> Optional[CIStatus]:
    normalized = (name or "").strip().lower()
    for status in CI_LABELS:
        if status.value == normalized:
            return status
    return None


def resolve_ci_status(
    *,
    labels: list[str],
) -> CIStatus:
    """Pick CI status from GitCode PR labels (terminal beats running)."""
    found: list[CIStatus] = []
    for label in labels:
        parsed = status_from_label(label)
        if parsed is not None:
            found.append(parsed)

    if not found:
        return CIStatus.UNKNOWN

    for terminal in (CIStatus.FAILED, CIStatus.SUCCESSFUL):
        if terminal in found:
            return terminal
    if CIStatus.RUNNING in found:
        return CIStatus.RUNNING
    return CIStatus.UNKNOWN


def infer_status_from_comment(body: str) -> Optional[CIStatus]:
    """Fallback when GitCode labels are missing: infer from check.py HTML."""
    import re

    text = body or ""
    if re.search(r"(?:&#10060;|❌)\s*(?:FAILED|NOT_FOUND)", text, re.IGNORECASE):
        return CIStatus.FAILED
    if re.search(r"(?:&#9989;|✅)\s*SUCCESS", text, re.IGNORECASE):
        return CIStatus.SUCCESSFUL
    return None


@dataclass(frozen=True)
class CIResult:
    status: CIStatus
    comment_body: str = ""
    labels: tuple[str, ...] = ()
    gitcode_comment_id: Optional[str] = None
    parent_gitcode_comment_id: Optional[str] = None
    file_path: str = ""
    line: int = 0
    start_line: int = 0
    commit_sha: str = ""
    review_side: str = "RIGHT"
    has_suggestion: bool = False
    use_review_comment: bool = False
    note_type: str = ""
    source: str = ""
    check_run: Optional[dict[str, Any]] = None
    author: str = ""
    author_id: str = ""
    created_at: str = ""
    is_openlibing_ci: bool = False
    # Denylist mode: mirror the comment regardless of CI-status gating.
    force_sync: bool = False

    def fingerprint(self) -> str:
        """Stable dedup key fragment for this CI outcome."""
        if self.gitcode_comment_id is not None:
            return f"gc-comment-{self.gitcode_comment_id}"
        return f"{self.status.value}|{self.comment_body.strip()}"


@dataclass
class MirrorPRSnapshot:
    """One GitCode mirror PR and its collected CI signals."""

    gitcode_pr_number: int
    source_branch: str
    title: str
    body: str
    metadata: MirrorMetadata
    gitcode_owner: str = ""
    gitcode_repo: str = ""
    gitcode_state: str = "open"
    github_pr_open: bool = True
    labels: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    ci_results: list[CIResult] = field(default_factory=list)
    ci_result: Optional[CIResult] = None

    @property
    def is_merged(self) -> bool:
        state = (self.gitcode_state or "").strip().lower()
        return state in {"merged", "merge"}

    @property
    def is_gitcode_open(self) -> bool:
        state = (self.gitcode_state or "").strip().lower()
        return state in {"", "open", "opened", "active", "locked"}

    @property
    def is_active(self) -> bool:
        return self.is_gitcode_open and not self.is_merged and self.github_pr_open
