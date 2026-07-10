"""Handler result models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SyncResult:
    skipped: bool
    reason: str
    gitcode_repo: str = ""
    merge_request_id: int = 0
    target_branch: str = ""
    merge_commit_sha: str = ""
    github_push_sha: str = ""
    github_repo: str = ""
    github_pr: Optional[int] = None
    duration_seconds: float = 0.0
    dedup_key: str = ""

    def to_audit_dict(self) -> dict:
        return {
            "skipped": self.skipped,
            "reason": self.reason,
            "gitcode_repo": self.gitcode_repo,
            "merge_request_id": self.merge_request_id,
            "target_branch": self.target_branch,
            "merge_commit_sha": self.merge_commit_sha,
            "github_push_sha": self.github_push_sha,
            "github_repo": self.github_repo,
            "github_pr": self.github_pr,
            "duration_seconds": round(self.duration_seconds, 3),
            "dedup_key": self.dedup_key,
        }
