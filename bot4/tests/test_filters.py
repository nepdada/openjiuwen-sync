"""Tests for Bot4 sync eligibility gates."""

from __future__ import annotations

from bot4_pr_sync.filters import evaluate_sync_gate, is_bot1_mirror_mr


def test_gate_requires_open_cla_and_not_conflicted() -> None:
    ok = evaluate_sync_gate(
        state="opened",
        labels=["openJiuwen-cla/yes", "enhancement"],
    )
    assert ok.ok is True


def test_gate_rejects_missing_cla() -> None:
    result = evaluate_sync_gate(state="opened", labels=["bug"])
    assert result.ok is False
    assert result.reason == "missing_cla_yes"


def test_gate_skip_cla_check_allows_missing_cla() -> None:
    result = evaluate_sync_gate(state="opened", labels=["bug"], skip_cla_check=True)
    assert result.ok is True


def test_gate_skip_cla_check_still_applies_other_gates() -> None:
    result = evaluate_sync_gate(
        state="opened",
        labels=["conflicted"],
        skip_cla_check=True,
    )
    assert result.ok is False
    assert result.reason == "conflicted"

    result = evaluate_sync_gate(
        state="closed",
        labels=["bug"],
        skip_cla_check=True,
    )
    assert result.ok is False
    assert result.reason == "not_open"


def test_gate_rejects_conflicted() -> None:
    result = evaluate_sync_gate(
        state="opened",
        labels=["openJiuwen-cla/yes", "conflicted"],
    )
    assert result.ok is False
    assert result.reason == "conflicted"


def test_gate_rejects_closed() -> None:
    result = evaluate_sync_gate(
        state="closed",
        labels=["openJiuwen-cla/yes"],
    )
    assert result.ok is False
    assert result.reason == "not_open"


def test_gate_rejects_bot1_mirror_meta() -> None:
    body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 1",
            "github_repo: openJiuwen-ai/test-sync",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    assert is_bot1_mirror_mr(body=body) is True
    result = evaluate_sync_gate(
        state="opened",
        labels=["openJiuwen-cla/yes"],
        body=body,
    )
    assert result.ok is False
    assert result.reason == "bot1_mirror_mr"


def test_gate_rejects_github_mirror_label() -> None:
    result = evaluate_sync_gate(
        state="opened",
        labels=["openJiuwen-cla/yes", "github-mirror"],
    )
    assert result.ok is False
    assert result.reason == "bot1_mirror_mr"
