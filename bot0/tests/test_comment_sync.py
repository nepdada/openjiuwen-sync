"""Tests for background comment sync worker."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bot0_gitcode_sync.comment_sync.enqueue import try_enqueue_comment_sync_job
from bot0_gitcode_sync.comment_sync.filter import (
    collect_background_sync_comments,
    is_bot_author,
    is_issue_thread_comment,
    is_system_message,
    passes_transport_filters,
    should_sync_background_comment,
)
from bot0_gitcode_sync.comment_sync.format import (
    extract_gitcode_comment_id,
    extract_synced_ids_from_github_comments,
    format_sync_comment,
)
from bot0_gitcode_sync.comment_sync.worker import CommentSyncWorker
from bot0_gitcode_sync.models.events import MergeEvent
from bot0_gitcode_sync.state.store import (
    COMMENT_SYNC_STATUS_DONE,
    COMMENT_SYNC_STATUS_PENDING,
    StateStore,
)
from bot0_gitcode_sync.config import Bot0Config
from shared.config import MirrorMap, MirrorTarget
from shared.gitcode_comments.rules import GitCodeComment


def bot0_test_config(tmp_path, **overrides: object) -> Bot0Config:
    mirror = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                gitcode_owner="openJiuwen",
                gitcode_repo="test-sync",
            )
        },
        github_fork_repos={"openJiuwen-ai/test-sync": "openJiuwen-bot/bot0-branches"},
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
        export_gitcode_native_pr=True,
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


def _event() -> MergeEvent:
    return MergeEvent(
        delivery_id="d1",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
        merge_request_id=42,
        target_branch="develop",
        merge_commit_sha="abc123def4567890abcdef1234567890abcdef12",
    )


def test_format_and_extract_gitcode_comment_id() -> None:
    body = format_sync_comment(
        marker="<!-- bot0-gitcode-comment-sync -->",
        gitcode_comment_id="99",
        body="hello",
    )
    assert "<!-- bot0-gitcode-comment-sync id:99 -->" in body
    assert extract_gitcode_comment_id(body) == "99"
    assert "gitcode_author" not in body
    assert "gitcode_comment_id:" not in body
    assert "hello" in body


def test_extract_synced_ids_from_github_comments() -> None:
    body = format_sync_comment(
        marker="<!-- bot0-gitcode-comment-sync -->",
        gitcode_comment_id="77",
        body="synced",
    )
    synced = extract_synced_ids_from_github_comments(
        [{"id": 1001, "body": body}],
        marker="<!-- bot0-gitcode-comment-sync -->",
    )
    assert synced == {"77": "1001"}


def test_filter_applies_shared_denylist_then_transport_filters() -> None:
    comments = [
        GitCodeComment(comment_id="1", body="Please fix", author="alice"),
        GitCodeComment(comment_id="2", body="changed this line in abcdef", author="bot"),
        GitCodeComment(
            comment_id="3",
            body="line note",
            author="bob",
            file_path="a.py",
            line=10,
            note_type="diff_comment",
        ),
        GitCodeComment(comment_id="4", body="/lgtm", author="carol"),
        GitCodeComment(comment_id="5", body="欢迎来到 openJiuwen 社区", author="bot"),
    ]
    syncable = collect_background_sync_comments(
        comments,
        mode="denylist",
        include_bot_comments=True,
        skip_system_messages=True,
    )
    assert [item.comment_id for item in syncable] == ["1"]


def test_filter_shared_denylist_blocks_welcome_without_transport_filter() -> None:
    comments = [
        GitCodeComment(comment_id="1", body="欢迎来到 openJiuwen 社区", author="bot"),
        GitCodeComment(comment_id="2", body="Please review", author="alice"),
    ]
    syncable = collect_background_sync_comments(
        comments,
        mode="denylist",
        include_bot_comments=True,
        skip_system_messages=False,
    )
    assert [item.comment_id for item in syncable] == ["2"]


def test_filter_skips_bot0_transport_filters_when_disabled() -> None:
    comments = [
        GitCodeComment(comment_id="1", body="Please fix", author="alice"),
        GitCodeComment(comment_id="2", body="changed this line in abcdef", author="bot"),
        GitCodeComment(
            comment_id="3",
            body="line note",
            author="bob",
            file_path="a.py",
            line=10,
            note_type="diff_comment",
        ),
        GitCodeComment(comment_id="5", body="欢迎来到 openJiuwen 社区", author="bot"),
    ]
    syncable = collect_background_sync_comments(
        comments,
        mode="denylist",
        include_bot_comments=True,
        skip_system_messages=True,
        apply_transport_filters=False,
    )
    assert [item.comment_id for item in syncable] == ["1", "2", "3"]


def test_filter_shared_allowlist_mode() -> None:
    ci_body = (
        "<table><tr><td>CodeCheck</td><td>&#9989;SUCCESS</td>"
        "<td>点此跳转</td></tr></table>"
    )
    comments = [
        GitCodeComment(comment_id="1", body="Please review", author="alice"),
        GitCodeComment(comment_id="2", body=ci_body, author="openLiBingCI"),
        GitCodeComment(comment_id="3", body=ci_body, author="other"),
    ]
    syncable = collect_background_sync_comments(
        comments,
        mode="allowlist",
        include_bot_comments=True,
        skip_system_messages=False,
    )
    assert [item.comment_id for item in syncable] == ["2", "3"]


def test_is_system_message() -> None:
    assert is_system_message("changed this line in deadbeef")
    assert is_system_message("")
    assert is_system_message("   ")
    assert not is_system_message("Looks good")


def test_is_bot_author_variants() -> None:
    assert not is_bot_author("")
    assert not is_bot_author("alice")
    assert is_bot_author("openLiBingCI")
    assert is_bot_author("release-bot")
    assert is_bot_author("sync_bot")
    assert is_bot_author("dependabot")
    assert is_bot_author("jenkins-ci")


def test_is_issue_thread_comment_rejects_diff_notes() -> None:
    assert is_issue_thread_comment(
        GitCodeComment(comment_id="1", body="ok", author="alice"),
    )
    assert not is_issue_thread_comment(
        GitCodeComment(
            comment_id="2",
            body="diff",
            author="alice",
            note_type="DiffNote",
        ),
    )
    assert not is_issue_thread_comment(
        GitCodeComment(
            comment_id="3",
            body="anchored",
            author="alice",
            file_path="a.py",
            line=3,
        ),
    )


def test_passes_transport_filters_skips_bot_when_disabled() -> None:
    human = GitCodeComment(comment_id="1", body="Please fix", author="alice")
    bot = GitCodeComment(comment_id="2", body="Please fix", author="helper-bot")
    assert passes_transport_filters(
        human,
        include_bot_comments=False,
        skip_system_messages=True,
    )
    assert not passes_transport_filters(
        bot,
        include_bot_comments=False,
        skip_system_messages=True,
    )


def test_should_sync_background_comment_transport_toggle() -> None:
    comment = GitCodeComment(comment_id="1", body="Please fix", author="alice")
    denied = GitCodeComment(comment_id="2", body="/lgtm", author="alice")
    assert should_sync_background_comment(
        comment,
        mode="denylist",
        include_bot_comments=True,
        skip_system_messages=True,
    )
    assert not should_sync_background_comment(
        denied,
        mode="denylist",
        include_bot_comments=True,
        skip_system_messages=True,
    )
    system = GitCodeComment(comment_id="3", body="changed this line", author="alice")
    assert should_sync_background_comment(
        system,
        mode="denylist",
        include_bot_comments=True,
        skip_system_messages=True,
        apply_transport_filters=False,
    )


def test_enqueue_comment_sync_job(tmp_path) -> None:
    config = bot0_test_config(tmp_path, comment_sync_enabled=True)
    store = StateStore(config.state_file)
    event = _event()
    assert try_enqueue_comment_sync_job(
        store,
        config,
        event=event,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=456,
    )
    store.save()

    job = store.get_comment_sync_job(
        StateStore.comment_sync_job_key(
            gitcode_repo=event.gitcode_repo_full,
            gitcode_mr=event.merge_request_id,
            merge_sha=event.merge_commit_sha,
        ),
    )
    assert job is not None
    assert job.github_pr == 456
    assert job.status == COMMENT_SYNC_STATUS_PENDING


def test_worker_posts_issue_comments_and_marks_done(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = bot0_test_config(
        tmp_path,
        comment_sync_enabled=True,
        comment_sync_batch_size=10,
    )
    store = StateStore(config.state_file)
    event = _event()
    job_key = StateStore.comment_sync_job_key(
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=event.merge_commit_sha,
    )
    store.upsert_comment_sync_job(
        job_key=job_key,
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=event.merge_commit_sha,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=456,
    )
    store.save()

    human = GitCodeComment(comment_id="10", body="Looks good", author="alice")
    welcome = GitCodeComment(comment_id="11", body="欢迎来到 openJiuwen 社区", author="bot")

    gitcode = MagicMock()
    github = MagicMock()
    github.list_issue_comments.return_value = []
    github.create_pr_comment.return_value = 1001

    gitcode_ctx = MagicMock()
    gitcode_ctx.__enter__.return_value = gitcode
    gitcode_ctx.__exit__.return_value = None
    github_ctx = MagicMock()
    github_ctx.__enter__.return_value = github
    github_ctx.__exit__.return_value = None

    monkeypatch.setattr(
        "bot0_gitcode_sync.comment_sync.worker.list_merge_request_comments",
        lambda *args, **kwargs: [human, welcome],
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.comment_sync.worker.GitCode",
        lambda *args, **kwargs: gitcode_ctx,
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.comment_sync.worker.GitHubSyncClient",
        lambda *args, **kwargs: github_ctx,
    )

    worker = CommentSyncWorker(config)
    worker.run_once()

    store = StateStore(config.state_file)
    job = store.get_comment_sync_job(job_key)
    assert job is not None
    assert job.status == COMMENT_SYNC_STATUS_DONE
    assert job.synced_comments == {"10": "1001"}
    github.create_pr_comment.assert_called_once()


def test_worker_passes_max_comments_to_loader(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = bot0_test_config(
        tmp_path,
        comment_sync_enabled=True,
        comment_sync_max_comments=3,
    )
    store = StateStore(config.state_file)
    event = _event()
    job_key = StateStore.comment_sync_job_key(
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=event.merge_commit_sha,
    )
    store.upsert_comment_sync_job(
        job_key=job_key,
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=event.merge_commit_sha,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=456,
    )

    seen: dict[str, object] = {}

    def fake_list(*args, **kwargs):
        seen.update(kwargs)
        return []

    gitcode_ctx = MagicMock()
    gitcode_ctx.__enter__.return_value = MagicMock()
    gitcode_ctx.__exit__.return_value = None
    github_ctx = MagicMock()
    github_ctx.__enter__.return_value = MagicMock()
    github_ctx.__exit__.return_value = None

    monkeypatch.setattr(
        "bot0_gitcode_sync.comment_sync.worker.list_merge_request_comments",
        fake_list,
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.comment_sync.worker.GitCode",
        lambda *args, **kwargs: gitcode_ctx,
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.comment_sync.worker.GitHubSyncClient",
        lambda *args, **kwargs: github_ctx,
    )

    CommentSyncWorker(config).run_once()
    assert seen.get("max_comments") == 3


def test_handler_skips_comment_sync_for_mirror_mr(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bot0_gitcode_sync.handler import MergeEventHandler
    import json
    from pathlib import Path

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "merge_request_merged.json").read_text(encoding="utf-8"),
    )
    from bot0_gitcode_sync.models.events import parse_merge_event

    event = parse_merge_event(payload)
    assert event is not None

    config = bot0_test_config(tmp_path, comment_sync_enabled=True)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)

    mirror_body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 42",
            "github_repo: openJiuwen-ai/test-sync",
        ]
    )
    monkeypatch.setattr(handler, "_load_github_mirror_ref", lambda e: None)
    monkeypatch.setattr(handler, "_mirror_ref_from_api", lambda e: None)

    event = MergeEvent(
        delivery_id=event.delivery_id,
        gitcode_owner=event.gitcode_owner,
        gitcode_repo=event.gitcode_repo,
        merge_request_id=event.merge_request_id,
        target_branch=event.target_branch,
        merge_commit_sha=event.merge_commit_sha,
        pr_description=mirror_body,
    )

    from bot0_gitcode_sync.metadata import parse_github_mirror_ref

    ref = parse_github_mirror_ref(mirror_body)
    assert ref is not None
    monkeypatch.setattr(
        handler,
        "_load_github_mirror_ref",
        lambda e: handler._finalize_mirror_ref(ref, e),
    )

    result = handler.handle(event)
    assert not result.skipped

    job_key = StateStore.comment_sync_job_key(
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=event.merge_commit_sha,
    )
    assert store.get_comment_sync_job(job_key) is None


def test_handler_enqueues_comment_sync_for_native_export(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bot0_gitcode_sync.handler import MergeEventHandler
    import json
    from pathlib import Path

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "merge_request_merged.json").read_text(encoding="utf-8"),
    )
    from bot0_gitcode_sync.models.events import parse_merge_event

    event = parse_merge_event(payload)
    assert event is not None

    config = bot0_test_config(tmp_path, comment_sync_enabled=True)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)

    monkeypatch.setattr(handler, "_load_github_mirror_ref", lambda e: None)
    monkeypatch.setattr(handler, "_mirror_ref_from_api", lambda e: None)
    handler._gitcode.pulls.get = MagicMock(return_value=MagicMock(body="Native GitCode PR"))  # type: ignore[method-assign]
    handler._try_export_native_pr = MagicMock(  # type: ignore[method-assign]
        return_value=MagicMock(
            github_pr_number=88,
            github_export_branch="gitcode-mr-123-deadbee",
            export_status="merged",
            merge_method="merge",
            skipped=False,
            merge_request_id=event.merge_request_id,
        )
    )

    result = handler.handle(event)
    assert not result.skipped
    assert result.github_pr == 88

    job_key = StateStore.comment_sync_job_key(
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=event.merge_commit_sha,
    )
    job = store.get_comment_sync_job(job_key)
    assert job is not None
    assert job.github_pr == 88
