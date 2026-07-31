"""Tests for merge handler."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.metadata import GitHubMirrorRef
from bot0_gitcode_sync.models.events import parse_merge_event
from bot0_gitcode_sync.state.store import StateStore
from shared.config import MirrorMap, MirrorTarget


FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path: Path, **overrides: object) -> Bot0Config:
    mirror = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                gitcode_owner="openJiuwen",
                gitcode_repo="test-sync",
            )
        }
    )
    defaults = dict(
        github_token="gh-token",
        github_fork_token="gh-token",
        gitcode_token="gc-token",
        mirror_map=mirror,
        github_clone_url_template="https://github.com/{owner}/{repo}.git",
        gitcode_clone_url_template="https://gitcode.com/{owner}/{repo}.git",
        state_file=tmp_path / "state.json",
        git_workdir=tmp_path / "git",
        force_push=True,
        push_retry_attempts=3,
        api_retry_attempts=3,
        listen_host="127.0.0.1",
        listen_port=8082,
        webhook_secret="",
        skip_git_sync=True,
        default_github_repo="",
        merged_label="merged",
        merge_github_pr=False,
        github_pr_merge_method="merge",
        poll_interval_seconds=60,
        poll_merged_limit=50,
        poll_merged_max_age_seconds=86400,
        export_gitcode_native_pr=False,
        native_pr_branch_prefix="gitcode-mr-",
        native_pr_merge_method="merge",
        export_native_pr_non_fatal=True,
        native_pr_mirror_label="check-successful",
        delete_exported_branch_after_merge=True,
        comment_sync_enabled=False,
        comment_sync_worker_enabled=True,
        comment_sync_interval_seconds=60,
        comment_sync_batch_size=20,
        comment_sync_max_attempts=20,
        comment_sync_max_comments=10,
        comment_sync_include_bot_comments=True,
        comment_sync_skip_system_messages=True,
        comment_sync_transport_filters=True,
        comment_sync_marker="<!-- bot0-gitcode-comment-sync -->",
        comment_sync_mode="denylist",
        git_command_timeout_seconds=600.0,
        state_prune_retention_days=30,
        webhook_max_concurrent=10,
    )
    defaults.update(overrides)
    return Bot0Config(**defaults)


def test_handler_syncs_and_closes_github_pr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)

    mirror_body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 42",
            "github_repo: openJiuwen-ai/test-sync",
            "head_sha: abc123def4567890abcdef1234567890abcdef12",
            "base_branch: develop",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    handler._gitcode.pulls.get = MagicMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(body=mirror_body)
    )
    handler._github.is_pr_open = MagicMock(return_value=True)  # type: ignore[method-assign]
    handler._github.is_pr_merged = MagicMock(return_value=False)  # type: ignore[method-assign]
    handler._github.create_pr_comment = MagicMock(return_value=1)  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock(return_value=["merged"])  # type: ignore[method-assign]

    result = handler.handle(event)
    assert result.skipped is False
    assert result.reason == "synced"
    assert result.github_repo == "openJiuwen-ai/test-sync"
    assert result.github_pr == 42
    handler._github.create_pr_comment.assert_called_once()
    handler._github.close_pull_request.assert_called_once_with("openJiuwen-ai/test-sync", 42)
    handler._github.add_labels.assert_called_once_with("openJiuwen-ai/test-sync", 42, ["merged"])
    assert store.is_processed(event.dedup_key)


def test_handler_uses_webhook_description_without_api(tmp_path: Path) -> None:
    mirror_body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 42",
            "github_repo: openJiuwen-ai/test-sync",
            "head_sha: abc123def4567890abcdef1234567890abcdef12",
            "base_branch: develop",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    payload["object_attributes"]["description"] = mirror_body
    event = parse_merge_event(payload)
    assert event is not None
    assert event.pr_description == mirror_body

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    handler._gitcode.pulls.get = MagicMock()  # type: ignore[method-assign]
    handler._github.is_pr_open = MagicMock(return_value=True)  # type: ignore[method-assign]
    handler._github.is_pr_merged = MagicMock(return_value=False)  # type: ignore[method-assign]
    handler._github.create_pr_comment = MagicMock(return_value=1)  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock(return_value=["merged"])  # type: ignore[method-assign]

    result = handler.handle(event)
    assert result.github_pr == 42
    handler._gitcode.pulls.get.assert_not_called()
    handler._github.close_pull_request.assert_called_once()
    handler._github.add_labels.assert_called_once()


def test_handler_idempotent_on_retry(tmp_path: Path) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    handler._gitcode.pulls.get = MagicMock(return_value=SimpleNamespace(body=""))  # type: ignore[method-assign]

    first = handler.handle(event)
    second = handler.handle(event)
    assert first.skipped is False
    assert second.skipped is True
    assert second.reason == "already_processed"


def test_native_gitcode_pr_only_syncs(tmp_path: Path) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path, export_gitcode_native_pr=False)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    handler._gitcode.pulls.get = MagicMock(return_value=SimpleNamespace(body="Native GitCode PR"))  # type: ignore[method-assign]
    handler._github.create_pr_comment = MagicMock()  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock()  # type: ignore[method-assign]

    result = handler.handle(event)
    assert result.skipped is False
    assert result.github_pr is None
    handler._github.create_pr_comment.assert_not_called()
    handler._github.close_pull_request.assert_not_called()
    handler._github.add_labels.assert_not_called()


def test_native_gitcode_pr_exports_when_enabled(tmp_path: Path) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path, export_gitcode_native_pr=True)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    handler._gitcode.pulls.get = MagicMock(return_value=SimpleNamespace(body="Native GitCode PR"))  # type: ignore[method-assign]
    handler._try_export_native_pr = MagicMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            github_pr_number=88,
            github_export_branch="gitcode-mr-123-deadbee",
            github_fork_repo="openJiuwen-bot/bot0-branches",
            export_status="merged",
            merge_method="merge",
            skipped=False,
            merge_request_id=123,
        )
    )
    handler._github.is_pr_merged = MagicMock(return_value=True)  # type: ignore[method-assign]
    handler._github.create_pr_comment = MagicMock(return_value=1)  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock(return_value=["merged"])  # type: ignore[method-assign]

    result = handler.handle(event)
    assert result.github_pr == 88
    handler._try_export_native_pr.assert_called_once()


def test_sync_branch_timeout_notifies_and_leaves_unprocessed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from bot0_gitcode_sync.git_sync import GitSyncTimeoutError
    from bot0_gitcode_sync.models.events import MergeEvent
    from shared.config import MirrorTarget

    config = _config(tmp_path, skip_git_sync=False, push_retry_attempts=1)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    event = MergeEvent(
        delivery_id="d1",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
        merge_request_id=9,
        target_branch="develop",
        merge_commit_sha="c" * 40,
    )
    notified: list[str] = []

    monkeypatch.setattr(
        "bot0_gitcode_sync.handler.resolve_github_token",
        lambda _cfg: "tok",
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.handler.retry_call",
        lambda fn, **kwargs: (_ for _ in ()).throw(
            GitSyncTimeoutError("git fetch timed out after 600s")
        ),
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.handler.send_notification",
        lambda body, subject="": notified.append(subject) or True,
    )

    with pytest.raises(GitSyncTimeoutError):
        handler._sync_branch(
            event=event,
            github_repo="openJiuwen-ai/test-sync",
            target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
        )

    assert notified == ["[Bot0] git_timeout"]
    assert not store.is_processed(event.dedup_key)


def _github_status_error(status: int, message: str = "error") -> httpx.HTTPStatusError:
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.github.com/x"))
    return httpx.HTTPStatusError(message, request=response.request, response=response)


def _mirror_ref() -> GitHubMirrorRef:
    return GitHubMirrorRef(github_pr=42, github_repo="openJiuwen-ai/test-sync")


def test_comment_with_retry_retries_transient_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    attempts = {"count": 0}

    def create_comment(*args: object, **kwargs: object) -> int:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _github_status_error(503, "service unavailable")
        return 1

    handler._github.create_pr_comment = MagicMock(side_effect=create_comment)  # type: ignore[method-assign]
    monkeypatch.setattr("shared.retry.time.sleep", lambda _seconds: None)

    handler._comment_with_retry(_mirror_ref())

    assert attempts["count"] == 2
    handler._github.create_pr_comment.assert_called()


def test_comment_with_retry_does_not_retry_on_404(tmp_path: Path) -> None:
    config = _config(tmp_path)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    handler._github.create_pr_comment = MagicMock(  # type: ignore[method-assign]
        side_effect=_github_status_error(404, "not found"),
    )

    handler._comment_with_retry(_mirror_ref())

    handler._github.create_pr_comment.assert_called_once()


def test_add_merged_label_with_retry_retries_transient_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    attempts = {"count": 0}

    def add_labels(*args: object, **kwargs: object) -> list[str]:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _github_status_error(429, "rate limited")
        return ["merged"]

    handler._github.add_labels = MagicMock(side_effect=add_labels)  # type: ignore[method-assign]
    monkeypatch.setattr("shared.retry.time.sleep", lambda _seconds: None)

    handler._add_merged_label_with_retry(_mirror_ref())

    assert attempts["count"] == 2


def test_close_pr_if_open_retries_transient_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    handler._github.is_pr_open = MagicMock(return_value=True)  # type: ignore[method-assign]
    attempts = {"count": 0}

    def close_pull_request(*args: object, **kwargs: object) -> None:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _github_status_error(502, "bad gateway")

    handler._github.close_pull_request = MagicMock(side_effect=close_pull_request)  # type: ignore[method-assign]
    monkeypatch.setattr("shared.retry.time.sleep", lambda _seconds: None)

    handler._close_pr_if_open(_mirror_ref())

    assert attempts["count"] == 2


def test_post_sync_deletes_bot4_fork_sync_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mirror = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                gitcode_owner="openJiuwen",
                gitcode_repo="test-sync",
            )
        },
        github_fork_repos={"openJiuwen-ai/test-sync": "openJiuwen-bot/test-sync"},
    )
    config = _config(tmp_path, mirror_map=mirror)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    handler._github.create_pr_comment = MagicMock(return_value=1)  # type: ignore[method-assign]
    handler._github.is_pr_open = MagicMock(return_value=True)  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock(return_value=["merged"])  # type: ignore[method-assign]

    fork_client = MagicMock()
    fork_client.delete_branch.return_value = True
    fork_client.close = MagicMock()
    monkeypatch.setattr(
        "bot0_gitcode_sync.handler.GitHubSyncClient",
        MagicMock(return_value=fork_client),
    )

    ref = GitHubMirrorRef(
        github_pr=70,
        github_repo="openJiuwen-ai/test-sync",
        github_branch="sync/pr-70",
        is_bot4=True,
    )
    handler._post_sync_github_actions(ref)

    fork_client.delete_branch.assert_called_once_with(
        "openJiuwen-bot/test-sync",
        "sync/pr-70",
    )
    fork_client.close.assert_called_once()
    handler._github.add_labels.assert_any_call(
        "openJiuwen-ai/test-sync",
        70,
        ["merged"],
    )
    handler._github.add_labels.assert_any_call(
        "openJiuwen-ai/test-sync",
        70,
        ["check-successful"],
    )


def test_post_sync_skips_check_successful_for_bot1_mirror(tmp_path: Path) -> None:
    config = _config(tmp_path)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    handler._github.create_pr_comment = MagicMock(return_value=1)  # type: ignore[method-assign]
    handler._github.is_pr_open = MagicMock(return_value=True)  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock(return_value=["merged"])  # type: ignore[method-assign]

    handler._post_sync_github_actions(_mirror_ref())

    handler._github.add_labels.assert_called_once_with(
        "openJiuwen-ai/test-sync",
        42,
        ["merged"],
    )


def test_delete_bot4_sync_branch_noop_without_github_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    client_ctor = MagicMock()
    monkeypatch.setattr("bot0_gitcode_sync.handler.GitHubSyncClient", client_ctor)

    handler._delete_bot4_sync_branch_if_present(_mirror_ref())

    client_ctor.assert_not_called()


def test_merge_mode_merges_before_push_and_skips_close(tmp_path: Path) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    mirror_body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 42",
            "github_repo: openJiuwen-ai/test-sync",
            "head_sha: abc123def4567890abcdef1234567890abcdef12",
            "base_branch: develop",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    payload["object_attributes"]["description"] = mirror_body
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path, merge_github_pr=True, skip_git_sync=False)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)

    call_order: list[str] = []

    handler._github.is_pr_merged = MagicMock(return_value=False)  # type: ignore[method-assign]
    handler._github.is_pr_open = MagicMock(return_value=True)  # type: ignore[method-assign]
    handler._github.merge_pull_request = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda *args, **kwargs: call_order.append("merge") or "merge"
    )
    handler._sync_branch = MagicMock(  # type: ignore[method-assign]
        return_value="abc123def4567890abcdef1234567890abcdef12",
        side_effect=lambda **kwargs: call_order.append("push")
        or "abc123def4567890abcdef1234567890abcdef12",
    )
    handler._github.create_pr_comment = MagicMock(return_value=1)  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock(return_value=["merged"])  # type: ignore[method-assign]

    result = handler.handle(event)
    assert result.reason == "synced"
    assert call_order == ["merge", "push"]
    handler._github.merge_pull_request.assert_called_once_with(
        "openJiuwen-ai/test-sync",
        42,
        fallback_merge_method="merge",
    )
    handler._github.close_pull_request.assert_not_called()
    handler._github.add_labels.assert_called_once()


def test_merge_mode_skips_merge_when_already_merged(tmp_path: Path) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    mirror_body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 42",
            "github_repo: openJiuwen-ai/test-sync",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    payload["object_attributes"]["description"] = mirror_body
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path, merge_github_pr=True, skip_git_sync=False)
    handler = MergeEventHandler(config, StateStore(config.state_file))
    handler._github.is_pr_merged = MagicMock(return_value=True)  # type: ignore[method-assign]
    handler._github.merge_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._sync_branch = MagicMock(  # type: ignore[method-assign]
        return_value="abc123def4567890abcdef1234567890abcdef12"
    )
    handler._github.create_pr_comment = MagicMock(return_value=1)  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock(return_value=["merged"])  # type: ignore[method-assign]

    handler.handle(event)
    handler._github.merge_pull_request.assert_not_called()
    handler._github.close_pull_request.assert_not_called()
