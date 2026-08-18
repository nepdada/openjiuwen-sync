"""Tests for GitHub API retry with token rotation."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.github_retry import (
    call_github_with_retry,
    github_api_tokens,
    github_token_for_repo,
    github_tokens_for_repo,
)
from shared.config.mirror_map import MirrorMap, MirrorTarget


def _config(tmp_path: Path, **overrides: object) -> Bot1Config:
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    base = Bot1Config(
        github_token="gh-primary",
        gitcode_token="gc-test",
        gitcode_branch_token="gc-test",
        mirror_map=MirrorMap(entries={"acme/demo": target}, default=target),
        github_clone_url_template="https://example.com/{owner}/{repo}.git",
        gitcode_push_url_template="https://gitcode.example/{owner}/{repo}.git",
        state_file=tmp_path / "state.json",
        git_workdir=tmp_path / "git",
        codearts_test_env="ci",
        trigger_codearts_ci=False,
        gitcode_testers=("ci-bot",),
        listen_host="127.0.0.1",
        listen_port=8080,
        webhook_secret="",
        skip_git_sync=True,
        pending_poll_interval_seconds=60,
        pending_retry_interval_seconds=120,
        state_prune_retention_days=5,
        github_poll_tokens=("gh-poll-a", "gh-poll-b"),
        github_api_timeout_seconds=60.0,
        github_api_retry_attempts=3,
    )
    return replace(base, **overrides)


def test_github_api_tokens_dedupes_primary(tmp_path: Path) -> None:
    config = _config(tmp_path, github_poll_tokens=("gh-primary", "gh-poll-a"))
    assert github_api_tokens(config) == ("gh-primary", "gh-poll-a")


def test_github_token_for_repo_spreads_across_pool(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        github_poll_tokens=("gh-poll-a", "gh-poll-b"),
    )
    repos = sorted(config.mirror_map.mapped_github_repos())
    assert len(repos) == 1

    config_many = replace(
        config,
        mirror_map=MirrorMap(
            entries={
                f"acme/repo-{index}": target
                for index, target in enumerate(
                    [
                        MirrorTarget(gitcode_owner="gc-org", gitcode_repo=f"demo-{index}")
                        for index in range(6)
                    ]
                )
            }
        ),
    )
    repos = sorted(config_many.mirror_map.mapped_github_repos())
    assignments = {github_token_for_repo(config_many, repo) for repo in repos}
    assert assignments == {"gh-primary", "gh-poll-a", "gh-poll-b"}
    assert github_token_for_repo(config_many, "acme/repo-0") == "gh-primary"
    assert github_token_for_repo(config_many, "acme/repo-1") == "gh-poll-a"
    assert github_token_for_repo(config_many, "acme/repo-2") == "gh-poll-b"
    assert github_token_for_repo(config_many, "acme/repo-3") == "gh-primary"


def test_github_token_for_repo_uses_canonical_alias(tmp_path: Path) -> None:
    from shared.config.repo_aliases import build_repo_aliases

    entries = {
        "acme/new": MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo"),
        "acme/other": MirrorTarget(gitcode_owner="gc-org", gitcode_repo="other"),
    }
    config = _config(
        tmp_path,
        github_poll_tokens=("gh-poll-a", "gh-poll-b"),
        mirror_map=MirrorMap(
            entries=entries,
            aliases=build_repo_aliases(
                entries=entries,
                default=None,
                raw="acme/old=acme/new",
            ),
        ),
    )
    assert github_token_for_repo(config, "acme/old") == github_token_for_repo(
        config, "acme/new"
    )


def test_github_tokens_for_repo_puts_preferred_first(tmp_path: Path) -> None:
    config = _config(tmp_path, github_poll_tokens=("gh-poll-a", "gh-poll-b"))
    ordered = github_tokens_for_repo(config, "acme/demo")
    assert ordered[0] == github_token_for_repo(config, "acme/demo")
    assert set(ordered) == set(github_api_tokens(config))


def test_call_github_with_retry_uses_repo_preferred_token_first(tmp_path: Path) -> None:
    config = _config(tmp_path, github_poll_tokens=("gh-poll-a", "gh-poll-b"))
    seen: list[str] = []

    def fn(token: str) -> str:
        seen.append(token)
        return "ok"

    assert (
        call_github_with_retry(
            config,
            fn,
            github_repo="acme/demo",
        )
        == "ok"
    )
    assert seen == [github_token_for_repo(config, "acme/demo")]


def test_call_github_with_retry_succeeds_first_try(tmp_path: Path) -> None:
    config = _config(tmp_path)
    seen: list[str] = []

    def fn(token: str) -> str:
        seen.append(token)
        return "ok"

    assert call_github_with_retry(config, fn) == "ok"
    assert seen == ["gh-primary"]


def test_call_github_with_retry_rotates_tokens_on_timeout(tmp_path: Path) -> None:
    config = _config(tmp_path, github_api_retry_attempts=3)
    seen: list[str] = []

    def fn(token: str) -> str:
        seen.append(token)
        if len(seen) < 3:
            raise httpx.ReadTimeout("timed out")
        return "ok"

    with patch("bot1_pr_mirror.github_retry.time.sleep"):
        assert call_github_with_retry(config, fn, log_label="test") == "ok"

    assert seen == ["gh-primary", "gh-poll-a", "gh-poll-b"]


def test_call_github_with_retry_logs_final_failure(tmp_path: Path) -> None:
    config = _config(tmp_path, github_api_retry_attempts=2)

    def fn(_token: str) -> None:
        raise httpx.ReadTimeout("timed out")

    with patch("bot1_pr_mirror.github_retry.time.sleep"), patch(
        "bot1_pr_mirror.github_retry.log"
    ) as mock_log:
        with pytest.raises(httpx.ReadTimeout):
            call_github_with_retry(config, fn, log_label="test")

    messages = [str(call.args[1]) for call in mock_log.call_args_list]
    assert any("failed after 2 attempts" in msg for msg in messages)


def test_call_github_with_retry_does_not_retry_404(tmp_path: Path) -> None:
    config = _config(tmp_path)

    def fn(_token: str) -> None:
        request = httpx.Request("GET", "https://api.github.com/test")
        response = httpx.Response(404, request=request)
        raise httpx.HTTPStatusError("not found", request=request, response=response)

    with pytest.raises(httpx.HTTPStatusError):
        call_github_with_retry(config, fn)


def test_call_github_with_retry_uses_app_token_provider(tmp_path: Path) -> None:
    from shared.github_app import GitHubAppCredentials

    config = _config(
        tmp_path,
        github_token="",
        github_poll_tokens=(),
        github_app=GitHubAppCredentials(
            app_id="1",
            private_key_pem="unused",
            installation_id="2",
        ),
    )
    seen: list[str] = []

    def fn(token: str) -> str:
        seen.append(token)
        return "ok"

    with patch(
        "bot1_pr_mirror.github_retry.resolve_github_token",
        return_value="ghs_from_app",
    ):
        assert call_github_with_retry(config, fn, github_repo="acme/demo") == "ok"

    assert seen == ["ghs_from_app"]
