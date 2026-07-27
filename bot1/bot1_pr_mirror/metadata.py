"""Structured metadata embedded in GitCode mirror PR bodies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

META_START = "<!-- bot1-mirror-meta -->"
META_END = "<!-- /bot1-mirror-meta -->"
META_SYNC_COMMENT = "<!-- bot1-mirror-meta-comment -->"
SOURCE_BODY_START = "<!-- bot1-source-body -->"
SOURCE_BODY_END = "<!-- /bot1-source-body -->"

_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.+?)\s*$", re.MULTILINE)
_META_BLOCK_RE = re.compile(
    re.escape(META_START) + r"[\s\S]*?" + re.escape(META_END),
    re.MULTILINE,
)
_SOURCE_BODY_BLOCK_RE = re.compile(
    re.escape(SOURCE_BODY_START) + r"[\s\S]*?" + re.escape(SOURCE_BODY_END),
    re.MULTILINE,
)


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


def render_source_body_block(source_body: str) -> str:
    """Wrap the GitHub PR description for the GitCode mirror MR body."""
    text = (source_body or "").strip()
    if text:
        return f"{SOURCE_BODY_START}\n{text}\n{SOURCE_BODY_END}"
    return f"{SOURCE_BODY_START}\n{SOURCE_BODY_END}"


def extract_source_body_block(body: Optional[str]) -> Optional[str]:
    """Return the fenced bot1-source-body block from ``body``, if present."""
    if not body:
        return None
    match = _SOURCE_BODY_BLOCK_RE.search(body)
    if not match:
        return None
    return match.group(0)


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
    source_body: Optional[str] = None,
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
    if source_body is not None:
        parts.append(render_source_body_block(source_body))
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


def extract_mirror_meta_block(body: Optional[str]) -> Optional[str]:
    """Return the fenced bot1-mirror-meta block from ``body``, if present."""
    if not body:
        return None
    match = _META_BLOCK_RE.search(body)
    if not match:
        return None
    return match.group(0)


def _upsert_source_body_block(body: str, source_block: str) -> str:
    """Replace or insert the bot1-source-body fence, keeping related-issues after it."""
    match = _SOURCE_BODY_BLOCK_RE.search(body)
    if match:
        return body[: match.start()] + source_block + body[match.end() :]

    # Insert before related-issues fences when present; otherwise append.
    related_markers = (
        "<!-- bot1-related-issues -->",
        "<!-- related-issues -->",
    )
    lower = body
    insert_at: Optional[int] = None
    for marker in related_markers:
        idx = lower.find(marker)
        if idx >= 0 and (insert_at is None or idx < insert_at):
            insert_at = idx
    if insert_at is not None:
        before = body[:insert_at].rstrip()
        after = body[insert_at:].lstrip("\n")
        if before:
            return before + "\n\n" + source_block + "\n\n" + after
        return source_block + "\n\n" + after

    trimmed = (body or "").rstrip()
    if trimmed:
        return trimmed + "\n\n" + source_block
    return source_block


def merge_mirror_body_metadata(current: str, template: str) -> str:
    """Update mirror metadata/source body without wiping Bot1 managed content.

    Replaces (or prepends) the ``bot1-mirror-meta`` fence from ``template``.
    When ``template`` includes a ``bot1-source-body`` fence, upserts that fence
    too. Preserves the rest of ``current`` — including GitHub author markdown
    links, free-form description text, and the related-issues fence.
    When ``current`` is empty, returns ``template`` unchanged.
    """
    new_meta = extract_mirror_meta_block(template)
    if not (current or "").strip():
        return template

    merged = current
    if new_meta:
        match = _META_BLOCK_RE.search(merged)
        if match:
            merged = merged[: match.start()] + new_meta + merged[match.end() :]
        else:
            rest = merged.lstrip("\n")
            merged = new_meta + ("\n\n" + rest if rest else "")

    source_block = extract_source_body_block(template)
    if source_block:
        merged = _upsert_source_body_block(merged, source_block)
    return merged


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
