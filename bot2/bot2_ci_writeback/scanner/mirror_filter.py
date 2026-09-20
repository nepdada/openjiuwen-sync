"""Heuristics to identify Bot 1 mirror PRs without scanning the whole repo."""

from __future__ import annotations

from bot2_ci_writeback.metadata import META_START, parse_bot4_sync_meta, parse_mirror_body
from shared.bot4_pr_sync import BOT4_META_START

MIRROR_BRANCH_PREFIX = "github-pr-"
MIRROR_TITLE_PREFIX = "[mirror]"
CI_SIGNAL_LABELS = frozenset(
    {"ci-pipeline-running", "ci-pipeline-passed", "ci-pipeline-failed"}
)
# CLA labels are GitCode-only gate state; they must never reach the GitHub PR.
LABEL_SYNC_EXCLUDED = frozenset({"mindspore-cla/no", "mindspore-cla/yes"})


def label_syncable(label: str) -> bool:
    """True when the GitCode label may be mirrored onto the GitHub PR."""
    return bool(label) and label not in LABEL_SYNC_EXCLUDED


def is_bot1_mirror_branch(branch_name: str) -> bool:
    """True for Bot1 push branches hosted in the external branch fork."""
    return str(branch_name or "").strip().startswith(MIRROR_BRANCH_PREFIX)


def pull_body(pull: object) -> str:
    return str(
        getattr(pull, "body", None)
        or getattr(pull, "description", None)
        or (pull.get("body") if isinstance(pull, dict) else None)
        or (pull.get("description") if isinstance(pull, dict) else None)
        or ""
    )


def pull_title(pull: object) -> str:
    if isinstance(pull, dict):
        return str(pull.get("title") or "").strip()
    return str(getattr(pull, "title", None) or "").strip()


def pull_source_branch(pull: object) -> str:
    if isinstance(pull, dict):
        return str(pull.get("source_branch") or pull.get("head", {}).get("ref") or "").strip()
    branch = getattr(pull, "source_branch", None)
    if branch:
        return str(branch).strip()
    head = getattr(pull, "head", None)
    if head is not None:
        ref = getattr(head, "ref", None) if not isinstance(head, dict) else head.get("ref")
        if ref:
            return str(ref).strip()
    return ""


def pull_number(pull: object) -> int | None:
    if isinstance(pull, dict):
        raw = pull.get("number") or pull.get("iid")
    else:
        raw = getattr(pull, "number", None) or getattr(pull, "iid", None)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def is_probable_bot1_mirror(pull: object) -> bool:
    """Cheap filter using list payload fields (no extra API calls)."""
    body = pull_body(pull)
    if META_START in body or BOT4_META_START in body:
        return True
    title = pull_title(pull)
    branch = pull_source_branch(pull)
    return title.startswith(MIRROR_TITLE_PREFIX) and is_bot1_mirror_branch(branch)


def is_bot1_mirror_body(body: str) -> bool:
    return parse_mirror_body(body) is not None


def is_bot4_sync_body(body: str) -> bool:
    return parse_bot4_sync_meta(body) is not None


def is_syncable_pr_body(body: str) -> bool:
    """True when the MR body has Bot1 or Bot4 mapping metadata."""
    return is_bot1_mirror_body(body) or is_bot4_sync_body(body)


def labels_from_pull(pull: object) -> list[str]:
    raw = getattr(pull, "labels", None) if not isinstance(pull, dict) else pull.get("labels")
    if not raw or not isinstance(raw, list):
        return []
    names: list[str] = []
    for item in raw:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("title") or "").strip()
        else:
            name = str(getattr(item, "name", None) or getattr(item, "title", None) or "").strip()
        if name:
            names.append(name)
    return names


def has_ci_signal(labels: list[str]) -> bool:
    return any(label in CI_SIGNAL_LABELS for label in labels)
