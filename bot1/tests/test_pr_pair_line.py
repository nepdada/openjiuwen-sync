"""Tests for Bot1 GitHub↔GitCode PR pair line writeback."""

from unittest.mock import MagicMock

from bot1_pr_mirror.gitcode_mirror import GitCodeMirrorService
from bot1_pr_mirror.github_client import GitHubPRClient
from shared.pr_pair_line import format_pr_pair_line

_PAIR = format_pr_pair_line(
    github_pr=5,
    gitcode_mr=12,
    github_repo="acme/demo",
    gitcode_owner="org",
    gitcode_repo="mirror",
)


def test_gitcode_ensure_pr_pair_line_writes_body(monkeypatch) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    before = {
        "description": (
            "<!-- bot1-mirror-meta -->\n"
            "github_pr: 5\n"
            "<!-- /bot1-mirror-meta -->\n\n"
            "GitHub PR mirror for CodeArts CI.\n"
        )
    }
    after = {
        "description": (
            f"{_PAIR}\n\n"
            "<!-- bot1-mirror-meta -->\n"
            "github_pr: 5\n"
            "<!-- /bot1-mirror-meta -->\n\n"
            "GitHub PR mirror for CodeArts CI.\n"
        )
    }
    client = MagicMock()
    # initial fetch + verify fetch after pulls.update
    client.pulls.get.side_effect = [before, after]
    mirror = GitCodeMirrorService(
        client,
        mr_owner="org",
        mr_repo="mirror",
        branch_owner="org",
        branch_repo="mirror",
        codearts_test_env="ci",
    )
    assert (
        mirror.ensure_pr_pair_line(
            12, github_pr=5, gitcode_mr=12, github_repo="acme/demo"
        )
        is True
    )
    client.pulls.update.assert_called_once()
    body = client.pulls.update.call_args.kwargs["body"]
    assert body.startswith(_PAIR)
    assert body.index("Paired:") < body.index("<!-- bot1-mirror-meta -->")
    client.issues.update.assert_not_called()


def test_gitcode_ensure_pr_pair_line_falls_back_to_issues_update(monkeypatch) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    before = {
        "description": (
            "<!-- bot1-mirror-meta -->\n"
            "github_pr: 5\n"
            "<!-- /bot1-mirror-meta -->\n\n"
            "hello\n"
        )
    }
    after = {
        "description": (
            f"{_PAIR}\n\n"
            "<!-- bot1-mirror-meta -->\n"
            "github_pr: 5\n"
            "<!-- /bot1-mirror-meta -->\n\n"
            "hello\n"
        )
    }
    client = MagicMock()
    # initial + two pulls.update verifies (stale) + issues.update verify
    client.pulls.get.side_effect = [before, before, before, after]
    mirror = GitCodeMirrorService(
        client,
        mr_owner="org",
        mr_repo="mirror",
        branch_owner="org",
        branch_repo="mirror",
        codearts_test_env="ci",
    )
    assert (
        mirror.ensure_pr_pair_line(
            12, github_pr=5, gitcode_mr=12, github_repo="acme/demo"
        )
        is True
    )
    assert client.pulls.update.call_count == 2
    client.issues.update.assert_called_once()


def test_github_ensure_pr_pair_line_writes_body(monkeypatch) -> None:
    client = GitHubPRClient("token", timeout=5.0)
    monkeypatch.setattr(
        client,
        "get_pull_request",
        lambda *_a, **_k: {"body": "user description"},
    )
    patched: dict[str, str] = {}

    def _update(owner, repo, number, *, body: str) -> dict:
        patched["body"] = body
        return {}

    monkeypatch.setattr(client, "update_pull_request_body", _update)
    assert (
        client.ensure_pr_pair_line(
            "acme",
            "demo",
            5,
            github_pr=5,
            gitcode_mr=12,
            gitcode_owner="org",
            gitcode_repo="mirror",
        )
        is True
    )
    assert patched["body"].startswith(_PAIR)
    assert "user description" in patched["body"]
