"""Tests for Bot1 GitHub↔GitCode PR pair line writeback."""

from unittest.mock import MagicMock

from bot1_pr_mirror.gitcode_mirror import GitCodeMirrorService
from bot1_pr_mirror.github_client import GitHubPRClient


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
            "<!-- bot1-mirror-meta -->\n"
            "github_pr: 5\n"
            "<!-- /bot1-mirror-meta -->\n\n"
            "Paired: GitHub #5 ↔ GitCode !12\n\n"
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
    assert mirror.ensure_pr_pair_line(12, github_pr=5, gitcode_mr=12) is True
    client.pulls.update.assert_called_once()
    body = client.pulls.update.call_args.kwargs["body"]
    assert "Paired: GitHub #5 ↔ GitCode !12" in body
    assert body.index("<!-- /bot1-mirror-meta -->") < body.index("Paired:")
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
            "<!-- bot1-mirror-meta -->\n"
            "github_pr: 5\n"
            "<!-- /bot1-mirror-meta -->\n\n"
            "Paired: GitHub #5 ↔ GitCode !12\n\n"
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
    assert mirror.ensure_pr_pair_line(12, github_pr=5, gitcode_mr=12) is True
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
    assert client.ensure_pr_pair_line("o", "r", 5, github_pr=5, gitcode_mr=12) is True
    assert patched["body"].startswith("Paired: GitHub #5 ↔ GitCode !12")
    assert "user description" in patched["body"]
