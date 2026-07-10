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


def _check_run(
    name: str,
    *,
    status: str = "completed",
    conclusion: str = "success",
) -> dict:
    return {"name": name, "status": status, "conclusion": conclusion}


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


def test_get_check_runs_paginates() -> None:
    gate = _gate()
    first = MagicMock()
    first.raise_for_status.return_value = None
    first.json.return_value = {"check_runs": [_check_run("build")] * 100}
    second = MagicMock()
    second.raise_for_status.return_value = None
    second.json.return_value = {"check_runs": [_check_run("lint")]}
    gate._http = MagicMock()
    gate._http.get.side_effect = [first, second]

    runs = gate.get_check_runs("abc123def4567890abcdef1234567890abcdef12")

    assert len(runs) == 101
    assert gate._http.get.call_count == 2


def test_is_cla_passed_accepts_license_cla_or_cla_assistant() -> None:
    gate = _gate()
    gate.get_check_runs = MagicMock(
        return_value=[
            _check_run("build"),
            _check_run("license/cla", status="completed", conclusion="success"),
        ]
    )
    gate.get_commit_status = MagicMock(return_value=_commit_status(statuses=[]))
    assert gate.is_cla_passed(_pr()) is True

    gate.get_check_runs.return_value = [
        _check_run("CLA Assistant", status="completed", conclusion="success"),
    ]
    assert gate.is_cla_passed(_pr()) is True

    gate.get_check_runs.return_value = [
        _check_run("license/cla", status="completed", conclusion="failure"),
    ]
    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("license/cla", state="success")]
    )
    assert gate.is_cla_passed(_pr()) is True

    gate.get_check_runs.return_value = []
    gate.get_commit_status.return_value = _commit_status(
        statuses=[_commit_status_entry("license/cla", state="failure")]
    )
    assert gate.is_cla_passed(_pr()) is False


def test_is_cla_passed_from_commit_status_only() -> None:
    gate = _gate()
    gate.get_check_runs = MagicMock(return_value=[])
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            statuses=[_commit_status_entry("CLA Assistant", state="success")]
        )
    )
    assert gate.is_cla_passed(_pr()) is True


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


def test_are_all_checks_green_ignores_skipped_and_neutral() -> None:
    gate = _gate()
    gate.get_check_runs = MagicMock(
        return_value=[
            _check_run("build"),
            _check_run("optional", conclusion="skipped"),
            _check_run("info", conclusion="neutral"),
        ]
    )
    gate.get_commit_status = MagicMock(return_value=_commit_status(statuses=[]))
    assert gate.are_all_checks_green(_pr()) is True

    gate.get_check_runs.return_value = [
        _check_run("build", status="in_progress", conclusion=None),
    ]
    assert gate.are_all_checks_green(_pr()) is False


def test_are_all_checks_green_requires_commit_status_success_when_present() -> None:
    gate = _gate()
    gate.get_check_runs = MagicMock(
        return_value=[_check_run("license/cla")]
    )
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            state="success",
            statuses=[
                _commit_status_entry("build"),
                _commit_status_entry("lint"),
            ],
        )
    )
    assert gate.are_all_checks_green(_pr()) is True

    gate.get_commit_status.return_value = _commit_status(
        state="pending",
        statuses=[
            _commit_status_entry("build", state="success"),
            _commit_status_entry("lint", state="pending"),
        ],
    )
    assert gate.are_all_checks_green(_pr()) is False


def test_are_all_checks_green_mixed_check_runs_and_commit_status() -> None:
    gate = _gate()
    gate.get_check_runs = MagicMock(
        return_value=[_check_run("license/cla")]
    )
    gate.get_commit_status = MagicMock(
        return_value=_commit_status(
            state="success",
            statuses=[_commit_status_entry("build"), _commit_status_entry("lint")],
        )
    )
    assert gate.are_all_checks_green(_pr()) is True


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


def test_is_ready_for_mirror_reuses_check_run_and_status_cache() -> None:
    gate = _gate()
    check_response = MagicMock()
    check_response.raise_for_status.return_value = None
    check_response.json.return_value = {
        "check_runs": [
            _check_run("license/cla"),
            _check_run("build"),
        ]
    }
    status_response = MagicMock()
    status_response.raise_for_status.return_value = None
    status_response.json.return_value = _commit_status(
        state="success",
        statuses=[_commit_status_entry("build")],
    )
    gate._http = MagicMock()
    gate._http.get.side_effect = [check_response, status_response]
    gate.get_pr = MagicMock(return_value=_pr())

    assert gate.is_ready_for_mirror() == {"ready": True, "reason": "ready"}

    assert gate._http.get.call_count == 2
