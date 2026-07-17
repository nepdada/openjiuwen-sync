"""Map GitCode issue fields (labels/priority/type) onto GitHub equivalents."""

from __future__ import annotations

PRIORITY_LABEL_PREFIX = "priority/"

# Canonical GitHub priority label suffixes (English).
_PRIORITY_HINT = "hint"
_PRIORITY_NORMAL = "normal"
_PRIORITY_MAJOR = "major"
_PRIORITY_CRITICAL = "critical"

# GitCode numeric priority codes → English label suffix.
# Observed on openJiuwen (not a sequential severity scale):
#   1=未指定, 2=严重, 3=提示, 4=一般, 5=致命
_PRIORITY_CODE_MAP = {
    "1": "unspecified",
    "2": _PRIORITY_MAJOR,
    "3": _PRIORITY_HINT,
    "4": _PRIORITY_NORMAL,
    "5": _PRIORITY_CRITICAL,
}

# Chinese UI labels and English severity aliases → English label suffix.
_PRIORITY_ALIAS_MAP = {
    "未指定": "unspecified",
    "不指定": "unspecified",
    "提示": _PRIORITY_HINT,
    "一般": _PRIORITY_NORMAL,
    "严重": _PRIORITY_MAJOR,
    "致命": _PRIORITY_CRITICAL,
    "unspecified": "unspecified",
    "none": "unspecified",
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
    # enum/ids (e.g. ``4`` for 「一般」). Do not invent ``priority/4``.
    if text.isdigit():
        return None
    return text
