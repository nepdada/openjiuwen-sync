"""Map GitCode issue fields (labels/priority/type) onto GitHub equivalents."""

from __future__ import annotations

import hashlib
import json

PRIORITY_LABEL_PREFIX = "priority/"

# Canonical GitHub priority label suffixes (English).
_PRIORITY_HINT = "hint"
_PRIORITY_NORMAL = "normal"
_PRIORITY_MAJOR = "major"
_PRIORITY_CRITICAL = "critical"
_PRIORITY_UNSPECIFIED = "unspecified"

# GitCode UI priority titles (authoritative for reverse writes).
_GC_HINT = "提示"
_GC_NORMAL = "一般"
_GC_MAJOR = "严重"
_GC_CRITICAL = "致命"
_GC_UNSPECIFIED = "未指定"

# GitCode numeric priority codes → English label suffix.
# Observed on openJiuwen (not a sequential severity scale):
#   1=未指定, 2=严重, 3=提示, 4=一般, 5=致命
_PRIORITY_CODE_MAP = {
    "1": _PRIORITY_UNSPECIFIED,
    "2": _PRIORITY_MAJOR,
    "3": _PRIORITY_HINT,
    "4": _PRIORITY_NORMAL,
    "5": _PRIORITY_CRITICAL,
}

# English GitHub label suffix → GitCode Chinese priority title.
_PRIORITY_LABEL_TO_NAME = {
    _PRIORITY_UNSPECIFIED: _GC_UNSPECIFIED,
    _PRIORITY_HINT: _GC_HINT,
    _PRIORITY_NORMAL: _GC_NORMAL,
    _PRIORITY_MAJOR: _GC_MAJOR,
    _PRIORITY_CRITICAL: _GC_CRITICAL,
}

# Chinese UI labels and English severity aliases → English label suffix.
_PRIORITY_ALIAS_MAP = {
    _GC_UNSPECIFIED: _PRIORITY_UNSPECIFIED,
    "不指定": _PRIORITY_UNSPECIFIED,
    _GC_HINT: _PRIORITY_HINT,
    _GC_NORMAL: _PRIORITY_NORMAL,
    _GC_MAJOR: _PRIORITY_MAJOR,
    _GC_CRITICAL: _PRIORITY_CRITICAL,
    "unspecified": _PRIORITY_UNSPECIFIED,
    "none": _PRIORITY_UNSPECIFIED,
    "trivial": _PRIORITY_HINT,
    "hint": _PRIORITY_HINT,
    "low": _PRIORITY_HINT,
    "minor": _PRIORITY_NORMAL,
    "normal": _PRIORITY_NORMAL,
    "medium": _PRIORITY_NORMAL,
    "major": _PRIORITY_MAJOR,
    "important": _PRIORITY_MAJOR,
    "high": _PRIORITY_MAJOR,
    "critical": _PRIORITY_CRITICAL,
    "blocker": _PRIORITY_CRITICAL,
    "fatal": _PRIORITY_CRITICAL,
}


def github_issue_fields(
    *,
    labels: tuple[str, ...] | None,
    priority: str | None,
    issue_type: str | None,
) -> tuple[list[str] | None, str | None]:
    """Return ``(labels, native_type)`` for the GitHub issue.

    ``labels`` is ``None`` when GitCode provided no field data at all (do not
    touch GitHub labels); otherwise it is the full replacement set.

    ``issue_type`` is passed through as the GitHub native issue type name
    (exact match with types configured in the org). It is never converted into
    a label.
    """
    if labels is None and priority is None and issue_type is None:
        return None, None

    result = list(labels or ())

    normalized_priority = _normalize_priority(priority)
    if normalized_priority:
        result.append(f"{PRIORITY_LABEL_PREFIX}{normalized_priority}")

    native_type = issue_type.strip() if issue_type and issue_type.strip() else None
    return result, native_type


def gitcode_issue_fields_from_github(
    *,
    labels: list[str] | None,
    issue_type: str | None,
) -> tuple[list[str] | None, str | None, str | None]:
    """Return ``(labels, issue_type, priority_name)`` for the GitCode issue.

    ``labels`` is ``None`` when GitHub provided no label data, or when the
    snapshot is priority-only (do not touch ordinary GitCode labels); otherwise
    it is the ordinary GitHub names with ``priority/*`` stripped. Reverse
    create POSTs those names; it must not PUT-replace the GitCode set.

    Known ``priority/<english>`` labels map to GitCode Chinese titles
    (未指定/提示/一般/严重/致命); the label is stripped from the list passed to
    GitCode. Reverse writes should send that title by name, not a numeric code.
    """
    if labels is None and issue_type is None:
        return None, None, None

    priority_name: str | None = None
    gitcode_labels: list[str] | None = None

    if labels is not None:
        gitcode_labels = []
        for label in labels:
            if label.startswith(PRIORITY_LABEL_PREFIX):
                suffix = label[len(PRIORITY_LABEL_PREFIX) :]
                mapped = _PRIORITY_LABEL_TO_NAME.get(suffix) or _PRIORITY_LABEL_TO_NAME.get(
                    suffix.lower()
                )
                if mapped is not None:
                    priority_name = mapped
                    continue
            gitcode_labels.append(label)
        # GitHub often emits a ``labeled`` webhook for ``priority/*`` alone
        # (before/after ordinary labels, or out of order). An empty list after
        # stripping priority would ``PUT []`` and wipe ordinary GitCode labels.
        # Priority-only snapshots must update priority without touching labels.
        if not gitcode_labels and priority_name is not None:
            gitcode_labels = None

    native_type = issue_type.strip() if issue_type and issue_type.strip() else None
    return gitcode_labels, native_type, priority_name


def issue_field_fingerprint(
    *,
    labels: list[str] | tuple[str, ...] | None,
    priority: str | None,
    issue_type: str | None,
) -> str:
    """Stable hash of synced issue fields (both directions use this shape)."""
    norm_labels: list[str] | None
    if labels is None:
        norm_labels = None
    else:
        norm_labels = sorted({str(item).strip() for item in labels if str(item).strip()})
    payload = {
        "labels": norm_labels,
        "priority": _normalize_priority(priority),
        "issue_type": (issue_type or "").strip() or None,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_priority(priority: str | None) -> str | None:
    if priority is None:
        return None
    text = priority.strip()
    if not text:
        return None
    if text in _PRIORITY_CODE_MAP:
        return _PRIORITY_CODE_MAP[text]
    aliased = _PRIORITY_ALIAS_MAP.get(text) or _PRIORITY_ALIAS_MAP.get(text.lower())
    if aliased:
        return aliased
    # Bare numeric codes that are not in the known map are opaque GitCode
    # enum/ids (e.g. ``9``). Do not invent ``priority/9``.
    if text.isdigit():
        return None
    return text
