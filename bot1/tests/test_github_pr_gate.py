"""Tests for GitHubPRGate readiness checks."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bot1_pr_mirror.github_pr_gate import (
    MERGEABLE_POLL_ATTEMPTS,
    GitHubPRGate,
    MergeableTimeoutError,
)


def _gate() -> GitHubPRGate:
    return GitHubPRGate("acme", "demo", 123, "gh-token")


def _pr(
    *,
    mergeable: bool | None = True,
    mergeable_state: str = "clean",
    head_sha: str = "abc123def4567890abcdef1234567890abcdef12",
) -> dict:
    return {
        "number": 123,
        "mergeable": mergeable,
        "mergeable_state": mergeable_state,
        "head": {"sha": head_sha},
    }


def _commit_status(
    *,
    state: str = "success",
    statuses: list[dict[str, Any]] | None = None,
) -> dict:
    items = statuses or []
    return {"state": state, "statuses": items, "total_count": len(items)}


def _commit_status_entry(context: str, *, state: str = "success") -> dict:
    return {"context": context, "state": state}


def test_get_pr_calls_github_api() -> None:
    gate = _gate()
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = _pr()
    gate._http = MagicMock()
    gate._http.get.return_value = response

    data = gate.get_pr()

    assert data["number"] == 123
    gate._http.get.assert_called_once_with("/repos/acme/demo/pulls/123")


def test_wait_for_mergeable_returns_when_mergeable_known() -> None:
    gate = _gate()
    gate.get_pr = MagicMock(
        side_effect=[
            _pr(mergeable=None),
            _pr(mergeable=True),
        ]
    )

    with patch("bot1_pr_mirror.github_pr_gate.time.sleep") as sleep:
        result = gate.wait_for_mergeable()

    assert result["mergeable"] is True
    assert gate.get_pr.call_count == 2
    sleep.assert_called_once_with(2.0)


def test_wait_for_mergeable_times_out_after_max_polls() -> None:
    gate = _gate()
    gate.get_pr = MagicMock(return_value=_pr(mergeable=None))

    with patch("bot1_pr_mirror.github_pr_gate.time.sleep"):
        with pytest.raises(MergeableTimeoutError):
            gate.wait_for_mergeable()

    assert gate.get_pr.call_count == MERGEABLE_POLL_ATTEMPTS


def test_is_mergeable_blocks_conflicts_only() -> None:
    gate = _gate()
    assert gate.is_mergeable(_pr()) is True
    assert gate.is_mergeable(_pr(mergeable_state="blocked")) is True
    assert gate.is_mergeable(_pr(mergeable_state="unstable")) is True
    assert gate.is_mergeable(_pr(mergeable=False)) is False
    assert gate.is_mergeable(_pr(mergeable_state="dirty")) is False
    assert gate.is_mergeable(_pr(mergeable=None)) is False


def test_is_pr_open() -> None:
    gate = _gate()
    assert gate.is_pr_open({"state": "open"}) is True
    assert gate.is_pr_open({"state": "closed"}) is False


def test_is_cla_passed_accepts_license_cla_or_cla_assistant() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            statuses=[_commit_status_entry("license/cla", state="success")]
        )
    )
    assert gate.is_cla_passed(_pr()) is True

    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("CLA Assistant", state="success")]
    )
    assert gate.is_cla_passed(_pr()) is True

    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("license/cla", state="failure")]
    )
    assert gate.is_cla_passed(_pr()) is False

    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("license/cla", state="pending")]
    )
    assert gate.is_cla_passed(_pr()) is False


def test_is_cla_passed_ignores_non_cla_status() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            state="success",
            statuses=[_commit_status_entry("build", state="success")],
        )
    )
    assert gate.is_cla_passed(_pr()) is False


def test_has_unsuccessful_cla_status_when_cla_failure_or_pending() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            statuses=[_commit_status_entry("license/cla", state="failure")]
        )
    )
    assert gate.has_unsuccessful_cla_status(_pr()) is True

    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("CLA Assistant", state="pending")]
    )
    assert gate.has_unsuccessful_cla_status(_pr()) is True


def test_has_unsuccessful_cla_status_false_when_success_or_missing() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            statuses=[_commit_status_entry("license/cla", state="success")]
        )
    )
    assert gate.has_unsuccessful_cla_status(_pr()) is False

    gate.get_commit_status.return_value = _commit_status(statuses=[])
    assert gate.has_unsuccessful_cla_status(_pr()) is False

    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("build", state="failure")]
    )
    assert gate.has_unsuccessful_cla_status(_pr()) is False


def test_has_missing_cla_status_true_when_no_cla_context() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(return_value=_commit_status(statuses=[]))
    assert gate.has_missing_cla_status(_pr()) is True

    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("build", state="success")]
    )
    assert gate.has_missing_cla_status(_pr()) is True


def test_has_missing_cla_status_false_when_cla_present() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            statuses=[_commit_status_entry("license/cla", state="pending")]
        )
    )
    assert gate.has_missing_cla_status(_pr()) is False

    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("CLA Assistant", state="success")]
    )
    assert gate.has_missing_cla_status(_pr()) is False


def test_get_commit_status_calls_github_api() -> None:
    gate = _gate()
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = _commit_status(
        statuses=[_commit_status_entry("build"), _commit_status_entry("lint")],
    )
    gate._http = MagicMock()
    gate._http.get.return_value = response

    payload = gate.get_commit_status("abc123def4567890abcdef1234567890abcdef12")

    assert payload["state"] == "success"
    gate._http.get.assert_called_once_with(
        "/repos/acme/demo/commits/abc123def4567890abcdef1234567890abcdef12/status"
    )


def test_are_all_checks_green_empty_statuses() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(return_value=_commit_status(statuses=[]))
    assert gate.are_all_checks_green(_pr()) is True


def test_are_all_checks_green_requires_combined_success() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            state="success",
            statuses=[
                _commit_status_entry("license/cla"),
                _commit_status_entry("build"),
            ],
        )
    )
    assert gate.are_all_checks_green(_pr()) is True

    gate.get_commit_status.return_value = _commit_status(
        state="pending",
        statuses=[
            _commit_status_entry("license/cla", state="success"),
            _commit_status_entry("build", state="pending"),
        ],
    )
    assert gate.are_all_checks_green(_pr()) is False


def test_are_all_checks_green_can_ignore_cla_statuses() -> None:
    gate = _gate()
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            state="failure",
            statuses=[
                _commit_status_entry("license/cla", state="failure"),
                _commit_status_entry("build", state="success"),
            ],
        )
    )

    assert gate.are_all_checks_green(_pr(), ignore_cla_statuses=True) is True

    gate.get_commit_status.return_value = _commit_status(
        state="failure",
        statuses=[
            _commit_status_entry("CLA Assistant", state="failure"),
            _commit_status_entry("build", state="failure"),
        ],
    )

    assert gate.are_all_checks_green(_pr(), ignore_cla_statuses=True) is False


def test_is_ready_for_mirror_success() -> None:
    gate = _gate()
    gate.get_pr = MagicMock(return_value=_pr())
    gate.is_cla_passed = MagicMock(return_value=True)
    gate.are_all_checks_green = MagicMock(return_value=True)

    assert gate.is_ready_for_mirror() == {"ready": True, "reason": "ready"}


def test_is_ready_for_mirror_allows_blocked_mergeable_state() -> None:
    gate = _gate()
    gate.get_pr = MagicMock(return_value=_pr(mergeable_state="blocked"))
    gate.is_cla_passed = MagicMock(return_value=True)
    gate.are_all_checks_green = MagicMock(return_value=True)

    assert gate.is_ready_for_mirror() == {"ready": True, "reason": "ready"}


def test_is_ready_for_mirror_can_skip_cla_check() -> None:
    gate = GitHubPRGate(
        "acme",
        "demo",
        123,
        "gh-token",
        skip_cla_check=True,
    )
    gate.get_pr = MagicMock(return_value=_pr())
    gate.is_cla_passed = MagicMock(return_value=False)
    gate.are_all_checks_green = MagicMock(return_value=True)

    assert gate.is_ready_for_mirror() == {"ready": True, "reason": "ready"}
    gate.is_cla_passed.assert_not_called()


@pytest.mark.parametrize(
    ("pr", "cla", "checks", "expected_reason"),
    [
        (_pr(mergeable=None), True, True, "mergeable_unknown"),
        (_pr(mergeable=False), True, True, "not_mergeable"),
        (_pr(mergeable_state="dirty"), True, True, "mergeable_state_dirty"),
        (_pr(), False, True, "cla_not_signed"),
        (_pr(), True, False, "checks_not_green"),
    ],
)
def test_is_ready_for_mirror_failure_reasons(
    pr: dict,
    cla: bool,
    checks: bool,
    expected_reason: str,
) -> None:
    gate = _gate()
    gate.get_pr = MagicMock(return_value=pr)
    gate.is_cla_passed = MagicMock(return_value=cla)
    gate.are_all_checks_green = MagicMock(return_value=checks)

    result = gate.is_ready_for_mirror()

    assert result == {"ready": False, "reason": expected_reason}


def test_is_ready_for_mirror_uses_commit_status_only_once() -> None:
    gate = _gate()
    status_response = MagicMock()
    status_response.raise_for_status.return_value = None
    status_response.json.return_value = _commit_status(
        state="success",
        statuses=[_commit_status_entry("license/cla")],
    )
    gate._http = MagicMock()
    gate._http.get.return_value = status_response
    gate.get_pr = MagicMock(return_value=_pr())

    assert gate.is_ready_for_mirror() == {"ready": True, "reason": "ready"}

    gate._http.get.assert_called_once_with(
        "/repos/acme/demo/commits/abc123def4567890abcdef1234567890abcdef12/status"
    )
