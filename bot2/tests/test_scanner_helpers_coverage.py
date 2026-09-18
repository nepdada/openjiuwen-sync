"""Pure helper coverage for scanners / filters / CLA labels."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from gitcode_api._exceptions import GitCodeAPIError

from bot2_ci_writeback.cla_labels import GitCodeClaLabelService
from bot2_ci_writeback.scanner.github_comment_scanner import (
    is_allowed_github_bot_author,
    parse_issue_comment_payload,
    parse_review_comment_payload,
)
from bot2_ci_writeback.scanner.mirror_filter import (
    has_ci_signal,
    is_bot1_mirror_branch,
    is_probable_bot1_mirror,
    is_syncable_pr_body,
    labels_from_pull,
    pull_body,
    pull_number,
    pull_source_branch,
    pull_title,
)
from shared.config.mirror_map import MirrorTarget


def test_mirror_filter_pull_helpers() -> None:
    assert pull_title({"title": "  Hi "}) == "Hi"
    assert pull_title(SimpleNamespace(title="T")) == "T"
    assert pull_body({"description": "d"}) == "d"
    assert pull_body(SimpleNamespace(body="b")) == "b"
    assert pull_source_branch({"source_branch": "github-pr-1"}) == "github-pr-1"
    assert pull_source_branch({"head": {"ref": "github-pr-2"}}) == "github-pr-2"
    assert pull_source_branch(SimpleNamespace(source_branch="github-pr-3")) == "github-pr-3"
    assert pull_source_branch(SimpleNamespace(head=SimpleNamespace(ref="github-pr-4"))) == (
        "github-pr-4"
    )
    assert pull_source_branch(SimpleNamespace(head={"ref": "github-pr-5"})) == "github-pr-5"
    assert pull_source_branch({}) == ""
    assert pull_number({"iid": "9"}) == 9
    assert pull_number(SimpleNamespace(number="bad")) is None
    assert pull_number({}) is None
    assert is_bot1_mirror_branch("github-pr-12")
    assert not is_bot1_mirror_branch("feature")


def test_mirror_filter_labels_and_probable() -> None:
    assert labels_from_pull({"labels": None}) == []
    assert labels_from_pull(
        {
            "labels": [
                "ci-pipeline-running",
                {"name": "ci-pipeline-failed"},
                {"title": "x"},
                SimpleNamespace(name="y"),
                12,
            ]
        }
    ) == ["ci-pipeline-running", "ci-pipeline-failed", "x", "y"]
    assert has_ci_signal(["ci-pipeline-running"])
    assert not has_ci_signal(["other"])
    assert is_probable_bot1_mirror(
        {"title": "[mirror] x", "source_branch": "github-pr-1", "body": ""}
    )
    assert is_probable_bot1_mirror({"body": "<!-- bot1-mirror-meta -->\n"})
    assert not is_probable_bot1_mirror({"title": "normal", "source_branch": "main", "body": ""})
    assert not is_syncable_pr_body("plain")


def test_parse_github_comment_payloads() -> None:
    assert parse_issue_comment_payload({"id": "x"}) is None
    issue = parse_issue_comment_payload(
        {
            "id": 1,
            "body": "hi",
            "user": {"login": "alice", "type": "User"},
            "in_reply_to_id": 2,
            "created_at": "t",
        }
    )
    assert issue is not None
    assert issue.in_reply_to == 2
    assert parse_issue_comment_payload({"id": 1, "in_reply_to": "bad"}) is not None
    assert parse_review_comment_payload({"id": None}) is None
    review = parse_review_comment_payload(
        {
            "id": 9,
            "body": "n",
            "user": {"login": "bob"},
            "path": "a.py",
            "original_line": "3",
            "original_commit_id": "sha",
            "side": "LEFT",
        }
    )
    assert review is not None
    assert review.is_review is True
    assert review.line == 3
    bad_line = parse_review_comment_payload({"id": 2, "line": "x", "in_reply_to": "y"})
    assert bad_line is not None
    assert bad_line.line == 0
    assert bad_line.in_reply_to is None


def test_allowed_github_bot_author() -> None:
    assert not is_allowed_github_bot_author("")
    assert is_allowed_github_bot_author("Copilot")
    assert is_allowed_github_bot_author("some-copilot-helper[bot]")
    assert not is_allowed_github_bot_author("dependabot[bot]")


def test_cla_label_api_errors() -> None:
    client = MagicMock()
    client.pulls.get.side_effect = GitCodeAPIError("fail", status_code=500)
    svc = GitCodeClaLabelService(client, MirrorTarget("o", "r"))
    assert svc.maybe_flip_cla_label(1) is False

    meta = """<!-- bot1-mirror-meta -->
github_pr: 1
github_repo: org/repo
head_sha: abc
base_branch: main
<!-- /bot1-mirror-meta -->"""
    client2 = MagicMock()
    client2.pulls.get.return_value = {
        "body": meta,
        "labels": [{"name": "openJiuwen-cla/no"}],
    }
    client2.pulls.remove_label.side_effect = GitCodeAPIError("nope", status_code=404)
    svc2 = GitCodeClaLabelService(client2, MirrorTarget("o", "r"))
    assert svc2.maybe_flip_cla_label(2) is False
