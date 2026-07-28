"""Markers and helpers shared by Bot4 PR sync and Bot0/Bot1/Bot2 consumers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

BOT4_META_START = "<!-- bot4-pr-sync-meta"
BOT4_META_END = "-->"
SYNC_MANAGED_LABEL = "sync-managed"
DEFAULT_BOT4_BRANCH_PREFIX = "sync/pr-"
BOT4_SCHEMA_VERSION = "1"

_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.+?)\s*$", re.MULTILINE)
_META_BLOCK_RE = re.compile(
    re.escape(BOT4_META_START) + r".*?" + re.escape(BOT4_META_END),
    re.DOTALL,
)


@dataclass(frozen=True)
class Bot4PrSyncMeta:
    """Parsed Bot4 PR sync mapping from a PR/MR body."""

    gitcode_repo: str
    gitcode_mr: int
    github_repo: str
    github_pr: int
    github_branch: str
    schema_version: str = BOT4_SCHEMA_VERSION
    source: str = "gitcode"

    @property
    def fields(self) -> dict[str, str]:
        return {
            "schema_version": self.schema_version,
            "source": self.source,
            "gitcode_repo": self.gitcode_repo,
            "gitcode_mr": str(self.gitcode_mr),
            "github_repo": self.github_repo,
            "github_pr": str(self.github_pr),
            "github_branch": self.github_branch,
        }


def bot4_branch_name(gitcode_mr: int, *, prefix: str = DEFAULT_BOT4_BRANCH_PREFIX) -> str:
    """Return the stable GitHub fork branch name for a GitCode MR."""
    clean_prefix = (prefix or DEFAULT_BOT4_BRANCH_PREFIX).strip() or DEFAULT_BOT4_BRANCH_PREFIX
    return f"{clean_prefix}{int(gitcode_mr)}"


def format_bot4_meta(
    *,
    gitcode_repo: str,
    gitcode_mr: int,
    github_repo: str,
    github_pr: int,
    github_branch: str,
    source: str = "gitcode",
    schema_version: str = BOT4_SCHEMA_VERSION,
) -> str:
    """Format a Bot4 hidden metadata block."""
    fields = {
        "schema_version": schema_version,
        "source": source,
        "gitcode_repo": gitcode_repo,
        "gitcode_mr": str(gitcode_mr),
        "github_repo": github_repo,
        "github_pr": str(github_pr),
        "github_branch": github_branch,
    }
    lines = [BOT4_META_START]
    for key, value in fields.items():
        if value:
            lines.append(f"{key}: {value}")
    lines.append(BOT4_META_END)
    return "\n".join(lines)


def parse_bot4_meta(body: Optional[str]) -> Optional[Bot4PrSyncMeta]:
    """Parse Bot4 metadata from a PR/MR body, if present and complete."""
    fields = _parse_bot4_fields(body)
    if fields is None:
        return None
    try:
        gitcode_mr = int(str(fields.get("gitcode_mr", "")).strip())
        github_pr = int(str(fields.get("github_pr", "")).strip())
    except (TypeError, ValueError):
        return None

    gitcode_repo = (fields.get("gitcode_repo") or "").strip()
    github_repo = (fields.get("github_repo") or "").strip()
    github_branch = (fields.get("github_branch") or "").strip()
    if not gitcode_repo or not github_repo or not github_branch:
        return None
    if gitcode_mr <= 0 or github_pr <= 0:
        return None

    return Bot4PrSyncMeta(
        gitcode_repo=gitcode_repo,
        gitcode_mr=gitcode_mr,
        github_repo=github_repo,
        github_pr=github_pr,
        github_branch=github_branch,
        schema_version=(fields.get("schema_version") or BOT4_SCHEMA_VERSION).strip(),
        source=(fields.get("source") or "gitcode").strip() or "gitcode",
    )


def has_bot4_meta(body: Optional[str]) -> bool:
    """Return True when a body contains a Bot4 metadata marker."""
    return BOT4_META_START in (body or "")


def upsert_bot4_meta(body: Optional[str], *, fields: dict[str, str]) -> str:
    """Attach or replace Bot4 metadata on a PR/MR body.

    ``fields`` must include the keys consumed by :func:`format_bot4_meta`.
    Visible body content (everything outside the meta block) is preserved.
    """
    visible = strip_bot4_meta(body).rstrip()
    meta = format_bot4_meta(
        gitcode_repo=str(fields.get("gitcode_repo", "")),
        gitcode_mr=int(fields["gitcode_mr"]),
        github_repo=str(fields.get("github_repo", "")),
        github_pr=int(fields["github_pr"]),
        github_branch=str(fields.get("github_branch", "")),
        source=str(fields.get("source") or "gitcode"),
        schema_version=str(fields.get("schema_version") or BOT4_SCHEMA_VERSION),
    )
    if visible:
        return f"{visible}\n\n{meta}"
    return meta


def strip_bot4_meta(body: Optional[str]) -> str:
    """Remove Bot4 metadata blocks from a body, leaving visible content."""
    text = body or ""
    cleaned = _META_BLOCK_RE.sub("", text)
    return cleaned.strip()


def bot4_managed_body_equivalent(left: Optional[str], right: Optional[str]) -> bool:
    """True when two bodies match aside from managed-block ordering/whitespace.

    Used to skip no-op PATCHes when ``upsert_bot4_meta`` only moves
    ``related-issues`` / ``Paired`` relative to the meta fence.
    """
    # Local imports keep shared.bot4_pr_sync free of import cycles at module load.
    from shared.issue_links.fence import (
        extract_related_issues_block,
        strip_related_issues_block,
    )

    def _fingerprint(body: Optional[str]) -> tuple[str, str, tuple[tuple[str, str], ...]]:
        text = body or ""
        meta_items = tuple(sorted((_parse_bot4_fields(text) or {}).items()))
        related = extract_related_issues_block(text).strip()
        # Human text + Paired line (meta and related-issues fences removed).
        core = strip_related_issues_block(strip_bot4_meta(text))
        core_norm = re.sub(r"\n{3,}", "\n\n", core).strip()
        return (core_norm, related, meta_items)

    return _fingerprint(left) == _fingerprint(right)


def _parse_bot4_fields(body: Optional[str]) -> Optional[dict[str, str]]:
    if not body or BOT4_META_START not in body:
        return None
    try:
        block_start = body.index(BOT4_META_START) + len(BOT4_META_START)
        end = body.index(BOT4_META_END, block_start)
    except ValueError:
        return None
    block = body[block_start:end]
    fields: dict[str, str] = {}
    for match in _FIELD_RE.finditer(block):
        fields[match.group(1)] = match.group(2).strip()
    return fields or None
