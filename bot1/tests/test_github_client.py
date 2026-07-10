from unittest.mock import MagicMock

from bot1_pr_mirror.github_client import (
    CI_RUNNING_LABEL,
    CI_TERMINAL_LABELS,
    CONFLICTED_LABEL,
    GitHubPRClient,
)


def test_list_open_pull_requests_paginates() -> None:
    client = GitHubPRClient("token")
    page1 = [{"number": 1}, {"number": 2}]
    page2 = [{"number": 3}]
    responses = [
        MagicMock(status_code=200, json=MagicMock(return_value=page1)),
        MagicMock(status_code=200, json=MagicMock(return_value=page2)),
    ]
    for response in responses:
        response.raise_for_status = MagicMock()
    client._http.get = MagicMock(side_effect=responses)

    pulls = client.list_open_pull_requests("acme", "demo", per_page=2)

    assert [item["number"] for item in pulls] == [1, 2, 3]
    assert client._http.get.call_count == 2


def test_mark_ci_running_clears_terminal_labels_then_adds_running() -> None:
    client = GitHubPRClient("token")
    client.remove_label = MagicMock()
    client.add_labels = MagicMock(return_value=[CI_RUNNING_LABEL])

    client.mark_ci_running("acme/demo", 123)

    removed = [call.args[2] for call in client.remove_label.call_args_list]
    assert removed == list(CI_TERMINAL_LABELS)
    client.add_labels.assert_called_once_with("acme/demo", 123, [CI_RUNNING_LABEL])


def test_sync_conflicted_label_adds_when_dirty() -> None:
    client = GitHubPRClient("token")
    client.add_labels = MagicMock(return_value=[CONFLICTED_LABEL])
    client.remove_label = MagicMock()

    action = client.sync_conflicted_label(
        "acme/demo",
        123,
        {"mergeable_state": "dirty", "labels": []},
    )

    assert action == "added"
    client.add_labels.assert_called_once_with("acme/demo", 123, [CONFLICTED_LABEL])
    client.remove_label.assert_not_called()


def test_sync_conflicted_label_skips_add_when_already_labeled() -> None:
    client = GitHubPRClient("token")
    client.add_labels = MagicMock()
    client.remove_label = MagicMock()

    action = client.sync_conflicted_label(
        "acme/demo",
        123,
        {"mergeable_state": "dirty", "labels": [{"name": CONFLICTED_LABEL}]},
    )

    assert action == "none"
    client.add_labels.assert_not_called()
    client.remove_label.assert_not_called()


def test_sync_conflicted_label_removes_when_no_longer_dirty() -> None:
    client = GitHubPRClient("token")
    client.add_labels = MagicMock()
    client.remove_label = MagicMock()

    action = client.sync_conflicted_label(
        "acme/demo",
        123,
        {
            "mergeable_state": "clean",
            "labels": [{"name": CONFLICTED_LABEL}, {"name": "bug"}],
        },
    )

    assert action == "removed"
    client.remove_label.assert_called_once_with("acme/demo", 123, CONFLICTED_LABEL)
    client.add_labels.assert_not_called()


def test_sync_conflicted_label_removes_when_blocked_after_conflict_resolved() -> None:
    client = GitHubPRClient("token")
    client.add_labels = MagicMock()
    client.remove_label = MagicMock()

    action = client.sync_conflicted_label(
        "acme/demo",
        123,
        {"mergeable_state": "blocked", "labels": [{"name": CONFLICTED_LABEL}]},
    )

    assert action == "removed"
    client.remove_label.assert_called_once_with("acme/demo", 123, CONFLICTED_LABEL)


def test_sync_conflicted_label_noop_without_mergeable_state() -> None:
    client = GitHubPRClient("token")
    client.add_labels = MagicMock()
    client.remove_label = MagicMock()

    action = client.sync_conflicted_label(
        "acme/demo",
        123,
        {"labels": [{"name": CONFLICTED_LABEL}]},
    )

    assert action == "none"
    client.add_labels.assert_not_called()
    client.remove_label.assert_not_called()


def test_sync_conflicted_label_noop_when_mergeable_state_unknown() -> None:
    client = GitHubPRClient("token")
    client.add_labels = MagicMock()
    client.remove_label = MagicMock()

    action = client.sync_conflicted_label(
        "acme/demo",
        123,
        {"mergeable_state": "unknown", "labels": [{"name": CONFLICTED_LABEL}]},
    )

    assert action == "none"
    client.add_labels.assert_not_called()
    client.remove_label.assert_not_called()
