"""Mirror PR metadata (Bot 1 format) and Bot 4 open-PR sync metadata."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Optional, Sequence

from shared.bot4_pr_sync import Bot4PrSyncMeta, parse_bot4_meta
from shared.logging.console import log
from shared.utils.sha import normalize_sha

META_START = "<!-- bot1-mirror-meta -->"
META_END = "<!-- /bot1-mirror-meta -->"
META_SYNC_COMMENT = "<!-- bot1-mirror-meta-comment -->"

_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class MirrorMetadata:
    github_pr: int
    github_repo: str
    head_sha: str
    base_branch: str
    base_sha: str = ""


def canonicalize_meta_github_repo(
    meta: MirrorMetadata, mirror_map: object
) -> MirrorMetadata:
    """Map a former GitHub repo name in MR-body metadata to the current one.

    Metadata blocks are written once and keep the repo name from that moment, so
    after a rename the body still points at the old repo and GitHub answers 301.
    """
    if mirror_map is None:
        return meta
    canonical = mirror_map.canonicalize_github(meta.github_repo)  # type: ignore[attr-defined]
    if canonical == meta.github_repo:
        return meta
    log("bot2", f"meta github_repo {meta.github_repo} -> {canonical}")
    return replace(meta, github_repo=canonical)


def pull_head_sha(pull: object) -> str:
    """Return commit SHA at the MR source branch tip when the API provides it."""
    if isinstance(pull, dict):
        head = pull.get("head")
        raw = pull.get("head_sha")
        if not raw and isinstance(head, dict):
            raw = head.get("sha")
        elif not raw and head is not None:
            raw = getattr(head, "sha", None)
        return str(raw or "").strip()
    raw = getattr(pull, "head_sha", None)
    if raw:
        return str(raw).strip()
    head = getattr(pull, "head", None)
    if head is None:
        return ""
    if isinstance(head, dict):
        return str(head.get("sha") or "").strip()
    return str(getattr(head, "sha", None) or "").strip()


def _valid_sha(sha: str) -> bool:
    normalized = normalize_sha(sha)
    return len(normalized) >= 7 and all(ch in "0123456789abcdef" for ch in normalized)


def resolve_mirror_metadata(
    meta: MirrorMetadata,
    *,
    pull: object,
    bot1_last_head_sha: Optional[str] = None,
    branch_tip_sha: Optional[str] = None,
    meta_comment_sha: Optional[str] = None,
    gitcode_pr_number: Optional[int] = None,
) -> MirrorMetadata:
    """Pick the best head SHA for CI writeback when MR title/description is stale."""
    meta_sha = normalize_sha(meta.head_sha)
    sources: list[tuple[str, str]] = []

    pull_sha = normalize_sha(pull_head_sha(pull))
    if _valid_sha(pull_sha):
        sources.append(("pull_head", pull_sha))

    branch_sha = normalize_sha(branch_tip_sha or "")
    if _valid_sha(branch_sha):
        sources.append(("branch_tip", branch_sha))

    bot1_sha = normalize_sha(bot1_last_head_sha or "")
    if _valid_sha(bot1_sha):
        sources.append(("bot1_state", bot1_sha))

    comment_sha = normalize_sha(meta_comment_sha or "")
    if _valid_sha(comment_sha):
        sources.append(("meta_comment", comment_sha))

    if _valid_sha(meta_sha):
        sources.append(("mr_body", meta_sha))

    if not sources:
        return meta

    chosen_source, chosen_sha = sources[0]
    if chosen_sha == meta_sha:
        return meta

    pr_label = f"#{gitcode_pr_number}" if gitcode_pr_number is not None else ""
    log(
        "bot2",
        f"mirror PR {pr_label} head_sha from {chosen_source}: "
        f"{chosen_sha[:7]} (mr_body had {meta_sha[:7] if meta_sha else 'missing'})",
    )
    return replace(meta, head_sha=chosen_sha)


def latest_meta_comment_sha(comments: Sequence[object]) -> Optional[str]:
    """Return head_sha from the newest bot1 metadata sync comment, if any."""
    best_at = ""
    best_sha = ""
    for comment in comments:
        if isinstance(comment, dict):
            body = str(comment.get("body") or comment.get("note") or "")
            created_at = str(comment.get("created_at") or "")
        else:
            body = str(getattr(comment, "body", None) or getattr(comment, "note", None) or "")
            created_at = str(getattr(comment, "created_at", None) or "")
        if META_SYNC_COMMENT not in body:
            continue
        parsed = parse_mirror_body(body)
        if parsed is None:
            continue
        if created_at >= best_at:
            best_at = created_at
            best_sha = parsed.head_sha
    return best_sha or None


def parse_mirror_body(body: Optional[str]) -> Optional[MirrorMetadata]:
    if not body or META_START not in body:
        return None
    start = body.index(META_START) + len(META_START)
    end = body.index(META_END, start) if META_END in body[start:] else len(body)
    block = body[start:end]
    fields: dict[str, str] = {}
    for match in _FIELD_RE.finditer(block):
        fields[match.group(1)] = match.group(2).strip()
    required = ("github_pr", "github_repo", "head_sha", "base_branch")
    if not all(key in fields for key in required):
        return None
    try:
        github_pr = int(fields["github_pr"])
    except ValueError:
        return None
    return MirrorMetadata(
        github_pr=github_pr,
        github_repo=fields["github_repo"],
        head_sha=fields["head_sha"],
        base_branch=fields["base_branch"],
        base_sha=fields.get("base_sha", ""),
    )


def parse_bot4_sync_meta(body: Optional[str]) -> Optional[Bot4PrSyncMeta]:
    """Return Bot4 mapping metadata when present on a PR/MR body."""
    return parse_bot4_meta(body)


def mirror_metadata_from_bot4(
    body: Optional[str],
    *,
    pull: object = None,
    fallback_base_branch: str = "",
) -> Optional[MirrorMetadata]:
    """Adapt Bot4 metadata into MirrorMetadata for existing comment/CI paths."""
    bot4 = parse_bot4_meta(body)
    if bot4 is None:
        return None
    head_sha = pull_head_sha(pull) if pull is not None else ""
    base_branch = fallback_base_branch
    if not base_branch and pull is not None:
        if isinstance(pull, dict):
            base_branch = str(
                pull.get("target_branch")
                or (pull.get("base") or {}).get("ref")
                or ""
            ).strip()
        else:
            base_branch = str(
                getattr(pull, "target_branch", None)
                or getattr(getattr(pull, "base", None), "ref", None)
                or ""
            ).strip()
    if not head_sha:
        # Keep a placeholder so callers can still resolve via resolve_mirror_metadata.
        head_sha = "0" * 40
    if not base_branch:
        base_branch = "main"
    return MirrorMetadata(
        github_pr=bot4.github_pr,
        github_repo=bot4.github_repo,
        head_sha=head_sha,
        base_branch=base_branch,
    )
