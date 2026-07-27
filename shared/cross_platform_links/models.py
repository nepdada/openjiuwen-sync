"""Mapped issue/PR types and lookup callables for cross-platform rewrite."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class MappedGithubIssue:
    github_repo: str
    github_issue_number: int


@dataclass(frozen=True)
class MappedGitcodeIssue:
    gitcode_repo: str
    gitcode_issue_number: int


@dataclass(frozen=True)
class MappedGitcodePr:
    gitcode_owner: str
    gitcode_repo: str
    gitcode_pr_number: int


@dataclass(frozen=True)
class MappedGithubPr:
    github_repo: str
    github_pr: int


GitcodeLookupFn = Callable[[str, int], Optional[MappedGithubIssue]]
GithubLookupFn = Callable[[str, int], Optional[MappedGitcodeIssue]]
PrLookupFn = Callable[[str, int], Optional[MappedGitcodePr]]
GitcodePrLookupFn = Callable[[str, int], Optional[MappedGithubPr]]
