import json
from pathlib import Path
from unittest.mock import MagicMock

from bot2_ci_writeback.bot1_registry import load_bot1_last_head_sha, load_gitcode_pr_numbers
from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner, _terminal_labels
from bot2_ci_writeback.scanner.mirror_filter import (
    has_ci_signal,
    is_bot1_mirror_branch,
    is_probable_bot1_mirror,
    label_syncable,
)
from shared.config.mirror_map import MirrorTarget


def test_label_syncable_excludes_cla_labels() -> None:
    assert label_syncable("mindspore-cla/no") is False
    assert label_syncable("mindspore-cla/yes") is False
    assert label_syncable("priority/high") is True
    assert label_syncable("ci-pipeline-passed") is True
    assert label_syncable("") is False


def test_terminal_labels_drops_cla_labels() -> None:
    labels = ["mindspore-cla/no", "mindspore-cla/yes", "priority/high"]
    assert _terminal_labels(labels) == ("priority/high",)


def test_is_bot1_mirror_branch() -> None:
    assert is_bot1_mirror_branch("github-pr-12-abc") is True
    assert is_bot1_mirror_branch("github-pr-1") is True
    assert is_bot1_mirror_branch("fix/skillpanel-polling-on-inactive") is False
    assert is_bot1_mirror_branch("sync/pr-99") is False
    assert is_bot1_mirror_branch("") is False


def test_is_probable_bot1_mirror() -> None:
    assert is_probable_bot1_mirror({"title": "[mirror] org/repo#1", "source_branch": "github-pr-1"}) is True
    assert is_probable_bot1_mirror({"title": "Regular PR", "source_branch": "feature/foo"}) is False


def test_has_ci_signal() -> None:
    assert has_ci_signal(["stat/needs-squash", "ci-pipeline-passed"]) is True
    assert has_ci_signal(["openJiuwen-cla/no"]) is False


def test_load_gitcode_pr_numbers_from_bot1_state(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    state = {
        "syncs": {
            "org/repo#1": {
                "status": "active",
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 42,
            },
            "org/repo#2": {
                "status": "archived",
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 99,
            },
        }
    }
    path = tmp_path / "bot1-state.json"
    path.write_text(json.dumps(state), encoding="utf-8")

    assert load_gitcode_pr_numbers(path, target, active_only=True) == [42]
    assert load_gitcode_pr_numbers(path, target, active_only=False) == [42, 99]


def test_load_bot1_last_head_sha(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    state = {
        "syncs": {
            "org/repo#1": {
                "status": "active",
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 42,
                "last_head_sha": "81ec66d1234567890abcdef1234567890abcdef12",
            }
        }
    }
    path = tmp_path / "bot1-state.json"
    path.write_text(json.dumps(state), encoding="utf-8")

    assert load_bot1_last_head_sha(path, target, 42) == (
        "81ec66d1234567890abcdef1234567890abcdef12"
    )
    assert load_bot1_last_head_sha(path, target, 99) is None


def test_active_scan_skips_open_fallback_when_bot1_path_configured(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    missing_state = tmp_path / "missing-bot1-state.json"
    client = MagicMock()

    scanner = GitCodeScanner(client, target, bot1_state_file=missing_state)
    numbers = scanner._active_scan_pr_numbers()

    assert numbers == []
    client.pulls.list.assert_not_called()


def test_active_scan_uses_bot1_registry_only(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    state_path = tmp_path / "bot1-state.json"
    state_path.write_text(
        json.dumps(
            {
                "syncs": {
                    "org/repo#1": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 7,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    client = MagicMock()
    client.pulls.get.return_value = {
        "number": 7,
        "state": "open",
        "title": "[mirror] org/repo#1",
        "source_branch": "github-pr-1",
        "body": """<!-- bot1-mirror-meta -->
github_pr: 1
github_repo: org/repo
head_sha: abc
base_branch: main
<!-- /bot1-mirror-meta -->""",
        "labels": [{"name": "ci-pipeline-passed"}],
    }
    client.pulls.list_labels.return_value = []
    client.request.return_value = []

    scanner = GitCodeScanner(client, target, bot1_state_file=state_path)
    numbers = scanner._active_scan_pr_numbers()

    assert numbers == [7]
    client.pulls.list.assert_not_called()


def test_list_labels_prefers_list_labels_api_over_stale_pull_embed() -> None:
    """pulls.get often embeds a stale/partial label set; CI flips must use list_labels."""
    target = MirrorTarget("openJiuwen", "test-sync")
    client = MagicMock()
    client.pulls.list_labels.return_value = [
        {"name": "stat/needs-squash"},
        {"name": "openJiuwen-cla/yes"},
        {"name": "ci-pipeline-running"},
    ]
    pull = {
        "labels": [
            {"name": "stat/needs-squash"},
            {"name": "openJiuwen-cla/yes"},
            {"name": "ci-pipeline-passed"},
        ]
    }
    scanner = GitCodeScanner(client, target)
    names = scanner._list_labels(75, pull=pull, fetch_remote=True)  # noqa: SLF001
    assert "ci-pipeline-running" in names
    assert "ci-pipeline-passed" not in names
    client.pulls.list_labels.assert_called_once()


def test_branch_tip_skips_non_mirror_branch_on_external_repo() -> None:
    branch_client = MagicMock()
    target = MirrorTarget(
        gitcode_owner="openJiuwen",
        gitcode_repo="jiuwenswarm",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-jiuwenswarm",
    )
    scanner = GitCodeScanner(MagicMock(), target, branch_client=branch_client)
    assert (
        scanner._branch_tip_sha("fix/skillpanel-polling-on-inactive") == ""  # noqa: SLF001
    )
    branch_client.branches.get.assert_not_called()


def test_branch_tip_looks_up_github_pr_branch_on_external_repo() -> None:
    branch_client = MagicMock()
    branch_client.branches.get.return_value = MagicMock(
        commit={"sha": "abcdef1234567890abcdef1234567890abcdef12"}
    )
    target = MirrorTarget(
        gitcode_owner="openJiuwen",
        gitcode_repo="jiuwenswarm",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-jiuwenswarm",
    )
    scanner = GitCodeScanner(MagicMock(), target, branch_client=branch_client)
    sha = scanner._branch_tip_sha("github-pr-12-abc")  # noqa: SLF001
    assert sha.startswith("abcdef")
    branch_client.branches.get.assert_called_once_with(
        branch="github-pr-12-abc",
        owner="openjiuwen-sync",
        repo="bot1-branches-jiuwenswarm",
    )
