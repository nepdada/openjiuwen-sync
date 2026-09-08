"""Eligibility gates for Bot4 open-PR sync."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from bot4_pr_sync.events import OpenPrEvent

# Bot1 mirror MRs already map to a GitHub PR; Bot4 must never re-export them.
BOT1_MIRROR_META_MARKER = "<!-- bot1-mirror-meta -->"
GITHUB_MIRROR_LABEL = "github-mirror"


@dataclass(frozen=True)
class SyncGateResult:
    ok: bool
    reason: str = ""


def _normalize_labels(labels: Iterable[str]) -> set[str]:
    return {str(label).strip() for label in labels if str(label).strip()}


def is_open_state(state: str) -> bool:
    return str(state or "").strip().lower() in {"open", "opened", "reopened"}


def has_cla_yes(labels: Sequence[str], *, cla_yes_label: str) -> bool:
    return cla_yes_label in _normalize_labels(labels)


def has_conflicted(labels: Sequence[str], *, conflicted_label: str) -> bool:
    return conflicted_label in _normalize_labels(labels)


def is_bot1_mirror_mr(*, body: str = "", labels: Sequence[str] = ()) -> bool:
    """True when this GitCode MR is a Bot1 GitHub→GitCode mirror."""
    if BOT1_MIRROR_META_MARKER in (body or ""):
        return True
    return GITHUB_MIRROR_LABEL in _normalize_labels(labels)


def evaluate_sync_gate(
    *,
    state: str,
    labels: Sequence[str],
    cla_yes_label: str = "openJiuwen-cla/yes",
    conflicted_label: str = "conflicted",
    body: str = "",
    skip_cla_check: bool = False,
) -> SyncGateResult:
    if is_bot1_mirror_mr(body=body, labels=labels):
        return SyncGateResult(ok=False, reason="bot1_mirror_mr")
    if not is_open_state(state):
        return SyncGateResult(ok=False, reason="not_open")
    if not skip_cla_check and not has_cla_yes(labels, cla_yes_label=cla_yes_label):
        return SyncGateResult(ok=False, reason="missing_cla_yes")
    if has_conflicted(labels, conflicted_label=conflicted_label):
        return SyncGateResult(ok=False, reason="conflicted")
    return SyncGateResult(ok=True)


def evaluate_event_gate(
    event: OpenPrEvent,
    *,
    cla_yes_label: str,
    conflicted_label: str,
    labels_override: Optional[Sequence[str]] = None,
    body_override: Optional[str] = None,
    skip_cla_check: bool = False,
) -> SyncGateResult:
    labels = list(labels_override) if labels_override is not None else list(event.labels)
    body = event.description if body_override is None else body_override
    return evaluate_sync_gate(
        state=event.state,
        labels=labels,
        cla_yes_label=cla_yes_label,
        conflicted_label=conflicted_label,
        body=body,
        skip_cla_check=skip_cla_check,
    )
