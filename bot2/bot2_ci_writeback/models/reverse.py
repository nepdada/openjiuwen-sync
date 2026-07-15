"""Models for GitHub → GitCode comment reverse sync."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class GitHubPRComment:
    comment_id: int
    body: str
    author: str
    author_type: str = "User"
    is_review: bool = False
    in_reply_to: Optional[int] = None
    path: str = ""
    line: int = 0
    commit_id: str = ""
    side: str = "RIGHT"
    created_at: str = ""


@dataclass(frozen=True)
class GitHubReviewLocation:
    path: str
    line: int = 0


@dataclass(frozen=True)
class GitHubPRReview:
    review_id: int
    body: str
    author: str
    author_type: str = "User"
    state: str = "COMMENTED"
    commit_id: str = ""
    submitted_at: str = ""
    locations: tuple[GitHubReviewLocation, ...] = ()


@dataclass(frozen=True)
class ReverseWritebackResult:
    github_comment_id: int
    gitcode_comment_id: str
    comment_kind: str  # "issue" | "review" | "review_submission"
    used_reply_fallback: bool = False
    skipped: bool = False
    reason: str = ""
