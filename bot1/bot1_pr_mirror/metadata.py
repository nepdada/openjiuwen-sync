"""Structured metadata embedded in GitCode mirror PR bodies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

META_START = "<!-- bot1-mirror-meta -->"
META_END = "<!-- /bot1-mirror-meta -->"
META_SYNC_COMMENT = "<!-- bot1-mirror-meta-comment -->"

_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class MirrorMetadata:
    github_pr: int
    head_repo: str
    head_ref: str
    head_sha: str
    base_repo: str
    base_ref: str
    base_sha: str = ""
    github_user: str = ""

    @property
    def github_repo(self) -> str:
        return self.base_repo

    @property
    def base_branch(self) -> str:
        return self.base_ref

    def to_block(self) -> str:
        lines = [
            META_START,
            f"github_pr: {self.github_pr}",
            f"head_repo: {self.head_repo}",
            f"head_ref: {self.head_ref}",
            f"head_sha: {self.head_sha}",
            f"base_repo: {self.base_repo}",
            f"base_ref: {self.base_ref}",
            # Legacy aliases consumed by Bot 2 and older mirror MRs.
            f"github_repo: {self.base_repo}",
            f"base_branch: {self.base_ref}",
        ]
        if self.base_sha:
            lines.append(f"base_sha: {self.base_sha}")
        if self.github_user:
            lines.append(f"github_user: {self.github_user}")
        lines.append(META_END)
        return "\n".join(lines)


def build_mirror_body(
    *,
    github_pr: int,
    head_repo: str,
    head_ref: str,
    head_sha: str,
    base_repo: str,
    base_ref: str,
    base_sha: str = "",
    github_user: str = "",
    extra: str = "",
) -> str:
    meta = MirrorMetadata(
        github_pr=github_pr,
        head_repo=head_repo,
        head_ref=head_ref,
        head_sha=head_sha,
        base_repo=base_repo,
        base_ref=base_ref,
        base_sha=base_sha,
        github_user=github_user,
    )
    parts = [meta.to_block(), "GitHub PR mirror for CodeArts CI."]
    if github_user.strip():
        parts.append(f"GitHub author: @{github_user.strip()}")
    if extra.strip():
        parts.append(extra.strip())
    return "\n\n".join(parts)


def build_mirror_meta_sync_comment(*, mirror_body: str, head_sha: str) -> str:
    """Comment body when GitCode refuses to PATCH the MR description."""
    short_sha = (head_sha or "").strip()[:7]
    return (
        f"{META_SYNC_COMMENT}\n"
        f"Mirror metadata sync @ {short_sha} "
        f"(GitCode MR description could not be updated).\n\n"
        f"{mirror_body}"
    )


def parse_mirror_body(body: Optional[str]) -> Optional[MirrorMetadata]:
    if not body or META_START not in body:
        return None
    start = body.index(META_START) + len(META_START)
    end = body.index(META_END, start) if META_END in body[start:] else len(body)
    block = body[start:end]
    fields: dict[str, str] = {}
    for match in _FIELD_RE.finditer(block):
        fields[match.group(1)] = match.group(2).strip()

    base_repo = fields.get("base_repo") or fields.get("github_repo")
    base_ref = fields.get("base_ref") or fields.get("base_branch")
    head_repo = fields.get("head_repo") or base_repo
    head_ref = fields.get("head_ref") or ""
    required = ("github_pr", "head_sha", "base_repo", "base_ref")
    if not base_repo or not base_ref:
        return None
    if not all(key in fields for key in ("github_pr", "head_sha")):
        return None
    try:
        github_pr = int(fields["github_pr"])
    except ValueError:
        return None
    if not head_repo:
        return None
    return MirrorMetadata(
        github_pr=github_pr,
        head_repo=head_repo,
        head_ref=head_ref,
        head_sha=fields["head_sha"],
        base_repo=base_repo,
        base_ref=base_ref,
        base_sha=fields.get("base_sha", ""),
        github_user=fields.get("github_user", ""),
    )
