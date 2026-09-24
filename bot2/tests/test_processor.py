from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.models.ci_state import CIResult, CIStatus, MirrorPRSnapshot
from bot2_ci_writeback.metadata import MirrorMetadata
from bot2_ci_writeback.models.writeback import WritebackPayload
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.state.store import StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget

FIXTURE = Path(__file__).parent / "fixtures" / "gitcode_ci_comment.html"


def _config(tmp_path) -> Bot2Config:
    target = MirrorTarget(gitcode_owner="org", gitcode_repo="mirror")
    return Bot2Config(
        github_token="gh",
        gitcode_token="gc",
        gitcode_branch_token="gc",
        mirror_map=MirrorMap(entries={"acme/demo": target}, default=target),
        state_file=tmp_path / "state.json",
        poll_interval_seconds=60,
        writeback_retry_attempts=1,
        pending_max_attempts=10,
        enable_check_run=False,
        enable_cleanup=False,
        bot1_state_file=None,
        bot3_state_file=None,
        bot4_state_file=None,
        listen_host="127.0.0.1",
        listen_port=8081,
        webhook_secret="",
        enable_gitcode_to_github_sync=True,
    )


def _snapshot(status: CIStatus, *, comment_id: str = "99") -> MirrorPRSnapshot:
    ci = CIResult(
        status=status,
        comment_body=FIXTURE.read_text(encoding="utf-8"),
        labels=(status.value,),
        gitcode_comment_id=comment_id,
    )
    return MirrorPRSnapshot(
        gitcode_pr_number=10,
        source_branch="github-pr-1-abc1234",
        title="[mirror] acme/demo#1",
        body="",
        metadata=MirrorMetadata(
            github_pr=1,
            github_repo="acme/demo",
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            base_branch="main",
        ),
        gitcode_owner="org",
        gitcode_repo="mirror",
        labels=[status.value],
        ci_results=[ci],
        ci_result=ci,
    )


def test_writes_back_stale_result_without_touching_labels(tmp_path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    github = MagicMock()
    github.current_head_sha.return_value = "ffffffffffffffffffffffffffffffffffffffff"
    github.is_pr_open.return_value = True

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock()
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes = processor.process_snapshot(_snapshot(CIStatus.SUCCESSFUL))

    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.stale is True
    assert outcome.writeback_ok is True
    assert outcome.skipped is False
    payload = mock_svc.return_value.writeback.call_args.args[0]
    assert payload.stale is True


def test_reverse_sync_hook_only_when_enabled(tmp_path) -> None:
    store = StateStore(_config(tmp_path).state_file)
    github = MagicMock()
    github.current_head_sha.return_value = "abc1234567890abcdef1234567890abcdef12345678"
    github.is_pr_open.return_value = True
    github.list_issue_comments.return_value = []
    github.list_review_comments.return_value = []

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock()
        disabled = _config(tmp_path)
        with CIResultProcessor(disabled, store, github_client=github) as processor:
            processor.process_snapshot(_snapshot(CIStatus.SUCCESSFUL))
        github.list_issue_comments.assert_not_called()

        enabled = replace(disabled, enable_github_comment_sync=True)
        with CIResultProcessor(enabled, store, github_client=github) as processor:
            processor.process_snapshot(_snapshot(CIStatus.SUCCESSFUL))
        github.list_issue_comments.assert_called()


def test_writeback_does_not_cleanup_gitcode_pr(tmp_path) -> None:
    config = replace(_config(tmp_path), enable_cleanup=True)
    store = StateStore(config.state_file)
    github = MagicMock()
    github.current_head_sha.return_value = "abc1234567890abcdef1234567890abcdef12345678"
    github.is_pr_open.return_value = True
    gitcode = MagicMock()

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock()
        with CIResultProcessor(config, store, github_client=github, gitcode_client=gitcode) as processor:
            outcomes = processor.process_snapshot(_snapshot(CIStatus.SUCCESSFUL))

    assert outcomes[0].writeback_ok is True
    assert outcomes[0].cleaned_up is False
    gitcode.pulls.update.assert_not_called()


def test_writeback_success(tmp_path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sha = "abc1234567890abcdef1234567890abcdef12345678"
    github = MagicMock()
    github.current_head_sha.return_value = sha
    github.is_pr_open.return_value = True

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock()
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes = processor.process_snapshot(_snapshot(CIStatus.SUCCESSFUL))

    assert outcomes[0].writeback_ok is True
    payload = WritebackPayload(
        github_repo="acme/demo",
        github_pr=1,
        head_sha=sha,
        status=CIStatus.SUCCESSFUL,
        comment_body=FIXTURE.read_text(encoding="utf-8"),
        labels=(CIStatus.SUCCESSFUL.value,),
        gitcode_comment_id="99",
    )
    assert store.is_duplicate(payload) is True
    assert "99" in store.get_synced_comment_ids("org/mirror#10")


def test_incremental_comment_sync(tmp_path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sha = "abc1234567890abcdef1234567890abcdef12345678"
    github = MagicMock()
    github.current_head_sha.return_value = sha
    github.is_pr_open.return_value = True

    snap = _snapshot(CIStatus.SUCCESSFUL, comment_id="100")
    snap.labels = [CIStatus.FAILED.value]
    snap.ci_results.append(
        CIResult(
            status=CIStatus.FAILED,
            comment_body=FIXTURE.read_text(encoding="utf-8").replace("SUCCESS", "FAILED", 1),
            labels=(CIStatus.FAILED.value,),
            gitcode_comment_id="101",
        )
    )

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock()
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes = processor.process_snapshot(snap)

    comment_outcomes = [o for o in outcomes if o.reason != "label_sync"]
    assert len(comment_outcomes) == 2
    assert all(item.writeback_ok for item in comment_outcomes)
    synced = store.get_synced_comment_ids("org/mirror#10")
    assert synced == {"100", "101"}


def test_deferred_cleanup_on_merged_gitcode_pr(tmp_path) -> None:
    config = replace(_config(tmp_path), enable_cleanup=True)
    store = StateStore(config.state_file)
    github = MagicMock()
    github.is_pr_open.return_value = True
    gitcode = MagicMock()

    merged = _snapshot(CIStatus.SUCCESSFUL)
    merged.gitcode_state = "merged"
    merged.ci_results = []
    merged.ci_result = None

    with CIResultProcessor(config, store, github_client=github, gitcode_client=gitcode) as processor:
        outcome = processor._process_cleanup(merged)

    assert outcome.cleaned_up is True
    assert outcome.reason == "gitcode_merged"
    gitcode.pulls.update.assert_not_called()
    assert store.is_cleaned_up("org/mirror#10")


def test_process_snapshot_posts_review_comment_thread(tmp_path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    github = MagicMock()
    github.current_head_sha.return_value = "abc1234567890abcdef1234567890abcdef12345678"
    github.is_pr_open.return_value = True

    parent = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="ReActAgent 并行执行工具后",
        gitcode_comment_id="178700992",
        file_path="openjiuwen/harness/subagents/browser_agent.py",
        line=274,
        use_review_comment=True,
        note_type="diff_comment",
        source="pulls:diff_comment",
        force_sync=True,
    )
    reply = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="这两个工具本身不应该并行跑",
        gitcode_comment_id="178729877",
        parent_gitcode_comment_id="178700992",
        file_path="openjiuwen/harness/subagents/browser_agent.py",
        line=274,
        note_type="DiffNote",
        source="discussions-v4",
        force_sync=True,
    )
    snapshot = replace(
        _snapshot(CIStatus.UNKNOWN, comment_id="178700992"),
        ci_results=[parent, reply],
        ci_result=reply,
    )

    writeback_results = [
        MagicMock(comment_id=9001, comment_kind="review"),
        MagicMock(comment_id=9002, comment_kind="review"),
    ]

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.side_effect = writeback_results
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes = processor.process_snapshot(snapshot)

    assert len(outcomes) == 2
    assert all(item.writeback_ok for item in outcomes)

    parent_payload = mock_svc.return_value.writeback.call_args_list[0].args[0]
    reply_payload = mock_svc.return_value.writeback.call_args_list[1].args[0]

    assert parent_payload.use_review_comment is True
    assert parent_payload.review_path.endswith("browser_agent.py")
    assert parent_payload.review_line == 274
    assert parent_payload.in_reply_to is None

    assert reply_payload.use_review_comment is True
    assert reply_payload.in_reply_to == 9001


def test_incremental_sync_writes_reply_under_existing_parent(tmp_path) -> None:
    """Poll 1 writes parent; poll 2 writes only the late reply (no parent rewrite)."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    github = MagicMock()
    github.current_head_sha.return_value = "abc1234567890abcdef1234567890abcdef12345678"
    github.is_pr_open.return_value = True

    parent = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="parent review",
        gitcode_comment_id="100",
        force_sync=True,
    )
    between = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="other discussion",
        gitcode_comment_id="101",
        force_sync=True,
    )
    reply = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="child reply",
        gitcode_comment_id="102",
        parent_gitcode_comment_id="100",
        force_sync=True,
    )
    snapshot_poll1 = replace(
        _snapshot(CIStatus.UNKNOWN, comment_id="100"),
        ci_results=[parent, between],
        ci_result=between,
    )

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.side_effect = [
            MagicMock(comment_id=5001, comment_kind="issue"),
            MagicMock(comment_id=5002, comment_kind="issue"),
        ]
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes1 = processor.process_snapshot(snapshot_poll1)

    assert len(outcomes1) == 2
    assert mock_svc.return_value.writeback.call_count == 2
    store.mark_github_comment_id(sync_key, "100", 5001)

    snapshot_poll2 = replace(
        _snapshot(CIStatus.UNKNOWN, comment_id="102"),
        ci_results=[reply],
        ci_result=reply,
    )

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock(
            comment_id=5003,
            comment_kind="issue",
        )
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes2 = processor.process_snapshot(snapshot_poll2)

    assert len(outcomes2) == 1
    assert outcomes2[0].writeback_ok is True
    assert outcomes2[0].gitcode_comment_id == "102"
    assert mock_svc.return_value.writeback.call_count == 1
    reply_payload = mock_svc.return_value.writeback.call_args.args[0]
    assert reply_payload.in_reply_to == 5001
    assert reply_payload.gitcode_comment_id == "102"


def test_reply_without_parent_mapping_uses_attribution_fallback(tmp_path) -> None:
    """When parent is not on GitHub yet, still post as conversation with attribution."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    # Parent already counted as synced on GitCode→GitHub, but no GH comment id mapped.
    store.mark_comment_synced(sync_key, "180231595")
    github = MagicMock()
    github.current_head_sha.return_value = "abc1234567890abcdef1234567890abcdef12345678"
    github.is_pr_open.return_value = True

    parent = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="original parent body about the line",
        gitcode_comment_id="180231595",
        author="danchengGao",
        force_sync=True,
    )
    reply = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="child reply body",
        gitcode_comment_id="180234823",
        parent_gitcode_comment_id="180231595",
        author="openjiuwen-sync",
        file_path="test.md",
        line=2,
        note_type="DiffNote",
        source="discussions-v4",
        force_sync=True,
    )
    snapshot = replace(
        _snapshot(CIStatus.UNKNOWN, comment_id="180234823"),
        ci_results=[parent, reply],
        ci_result=reply,
    )

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock(
            comment_id=6002,
            comment_kind="issue",
        )
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes = processor.process_snapshot(snapshot)

    synced_outcomes = [o for o in outcomes if o.writeback_ok]
    assert len(synced_outcomes) == 1
    assert synced_outcomes[0].gitcode_comment_id == "180234823"
    payload = mock_svc.return_value.writeback.call_args.args[0]
    assert payload.in_reply_to is None
    assert payload.use_review_comment is False
    assert "> 回复 @danchengGao" in payload.comment_body
    assert "原评论摘要" in payload.comment_body
    assert "child reply body" in payload.comment_body


def test_reply_under_reverse_synced_github_review_uses_in_reply_to(tmp_path) -> None:
    """GitCode reply under a GH→GC reverse-synced review must thread on GitHub."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    # Parent arrived from GitHub → GitCode (reverse map only — no forward github_comment_ids).
    store.mark_gitcode_comment_from_github(sync_key, 3590181680, "180239006", kind="review")
    github = MagicMock()
    github.current_head_sha.return_value = "abc1234567890abcdef1234567890abcdef12345678"
    github.is_pr_open.return_value = True

    reply = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="reply on gitcode under github review",
        gitcode_comment_id="180239013",
        parent_gitcode_comment_id="180239006",
        author="openjiuwen-sync",
        file_path="test_bot2_comment.txt",
        line=1,
        note_type="DiffNote",
        source="discussions-v4",
        force_sync=True,
    )
    snapshot = replace(
        _snapshot(CIStatus.UNKNOWN, comment_id="180239013"),
        ci_results=[reply],
        ci_result=reply,
    )

    with patch("bot2_ci_writeback.processor.GitHubWritebackService") as mock_svc:
        mock_svc.return_value.writeback.return_value = MagicMock(
            comment_id=7001,
            comment_kind="review",
        )
        with CIResultProcessor(config, store, github_client=github) as processor:
            outcomes = processor.process_snapshot(snapshot)

    assert len(outcomes) == 1
    assert outcomes[0].writeback_ok is True
    payload = mock_svc.return_value.writeback.call_args.args[0]
    assert payload.in_reply_to == 3590181680
    assert payload.use_review_comment is True
    assert "回复 @" not in payload.comment_body


def test_deferred_cleanup_on_closed_github_pr(tmp_path) -> None:
    config = replace(_config(tmp_path), enable_cleanup=True)
    store = StateStore(config.state_file)
    github = MagicMock()
    github.is_pr_open.return_value = False
    gitcode = MagicMock()

    closed = _snapshot(CIStatus.SUCCESSFUL)
    closed.github_pr_open = False
    closed.ci_results = []
    closed.ci_result = None

    with CIResultProcessor(config, store, github_client=github, gitcode_client=gitcode) as processor:
        outcome = processor._process_cleanup(closed)

    assert outcome.cleaned_up is True
    assert outcome.reason == "github_pr_closed"
    gitcode.pulls.update.assert_called_once()
    sync_key = StateStore.gitcode_pr_key("org", "mirror", closed.gitcode_pr_number)
    assert store.is_cleaned_up(sync_key)


def test_deferred_cleanup_marks_cleaned_when_branch_delete_forbidden(tmp_path) -> None:
    """Already-closed mirror MR + 403 on branch delete must still mark cleaned_up."""
    from gitcode_api._exceptions import GitCodeHTTPStatusError

    config = replace(_config(tmp_path), enable_cleanup=True)
    store = StateStore(config.state_file)
    github = MagicMock()
    gitcode = MagicMock()
    gitcode.request.side_effect = GitCodeHTTPStatusError(
        '{"error_message":"403 Forbidden - Unauthorized access"}',
        status_code=403,
    )

    closed = _snapshot(CIStatus.SUCCESSFUL)
    closed.github_pr_open = False
    closed.gitcode_state = "closed"
    closed.ci_results = []
    closed.ci_result = None

    with CIResultProcessor(config, store, github_client=github, gitcode_client=gitcode) as processor:
        outcome = processor._process_cleanup(closed)

    assert outcome.cleaned_up is True
    gitcode.pulls.update.assert_not_called()
    sync_key = StateStore.gitcode_pr_key("org", "mirror", closed.gitcode_pr_number)
    assert store.is_cleaned_up(sync_key)


def test_process_snapshot_syncs_running_label_even_with_synced_ci_comments(tmp_path) -> None:
    """GitCode ci-pipeline-running must reach GitHub even when CI comments are already synced."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_comment_synced(sync_key, "99")

    snapshot = _snapshot(CIStatus.RUNNING, comment_id="99")
    # Labels say running; comment may still carry an older status in fixtures.
    snapshot.labels = ["ci-pipeline-running", "stat/needs-squash"]
    snapshot.ci_results[0] = replace(
        snapshot.ci_results[0],
        status=CIStatus.RUNNING,
        labels=("ci-pipeline-running",),
    )
    snapshot.ci_result = snapshot.ci_results[0]

    github = MagicMock()
    github.current_head_sha.return_value = snapshot.metadata.head_sha
    github.is_pr_open.return_value = True
    # GitHub still carries the stale terminal labels; align_labels must clear them.
    github.list_labels.return_value = [
        "ci-pipeline-passed",
        "ci-pipeline-failed",
        "stat/needs-squash",
    ]
    github.add_labels.return_value = ["ci-pipeline-running"]

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(snapshot)

    reasons = [o.reason for o in outcomes]
    assert "label_sync" in reasons
    assert any(o.reason == "label_sync" and o.writeback_ok for o in outcomes)
    github.add_labels.assert_called()
    added = [c.args[2] for c in github.add_labels.call_args_list]
    assert CIStatus.RUNNING.value in added[0]
    removed = [c.args[2] for c in github.remove_label.call_args_list]
    assert CIStatus.SUCCESSFUL.value in removed
    assert CIStatus.FAILED.value in removed
    assert store.get_last_synced_labels(sync_key) == (
        "ci-pipeline-running",
        "stat/needs-squash",
    )


def test_terminal_writeback_not_undone_by_stale_running_labels(tmp_path) -> None:
    """Same-pass stale ci-pipeline-running must not flip GitHub back after ci-pipeline-failed writeback."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)

    snapshot = _snapshot(CIStatus.FAILED, comment_id="101")
    # Scan-time labels still show running (stale), but the CI HTML is FAILED.
    snapshot.labels = ["ci-pipeline-running", "stat/needs-squash"]
    snapshot.ci_results[0] = replace(
        snapshot.ci_results[0],
        status=CIStatus.FAILED,
        labels=("ci-pipeline-failed",),
        comment_body=FIXTURE.read_text(encoding="utf-8"),
    )
    snapshot.ci_result = snapshot.ci_results[0]

    github = MagicMock()
    github.current_head_sha.return_value = snapshot.metadata.head_sha
    github.is_pr_open.return_value = True
    github.add_labels.return_value = ["ci-pipeline-failed"]
    github.create_pr_comment.return_value = 555

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(snapshot)

    assert any(o.writeback_ok and o.ci_status == "ci-pipeline-failed" for o in outcomes)
    assert all(o.reason != "label_sync" or o.ci_status != "ci-pipeline-running" for o in outcomes)
    # Final GitHub label ops must not re-add ci-pipeline-running after terminal writeback.
    added = []
    for call in github.add_labels.call_args_list:
        added.extend(call.args[2] if len(call.args) > 2 else call.kwargs.get("labels") or [])
    assert "ci-pipeline-running" not in added
    assert store.get_last_synced_labels(sync_key) == ("ci-pipeline-failed",)


def test_running_after_terminal_requires_fresh_gitcode_labels(tmp_path) -> None:
    """Do not regress last_synced ci-pipeline-failed → ci-pipeline-running on a stale snapshot."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_labels_synced(sync_key, ("ci-pipeline-failed",))
    store.mark_comment_synced(sync_key, "99")

    snapshot = _snapshot(CIStatus.RUNNING, comment_id="99")
    snapshot.labels = ["ci-pipeline-running"]
    snapshot.ci_results = []
    snapshot.ci_result = None

    github = MagicMock()
    github.current_head_sha.return_value = snapshot.metadata.head_sha
    github.is_pr_open.return_value = True
    github.add_labels.return_value = ["ci-pipeline-running"]

    with CIResultProcessor(config, store, github_client=github) as processor:
        # Stale snapshot said running, but a fresh read still shows failed.
        with patch.object(
            processor,
            "_fresh_gitcode_ci_labels",
            return_value=["ci-pipeline-failed"],
        ):
            processor.process_snapshot(snapshot)

    assert store.get_last_synced_labels(sync_key) == ("ci-pipeline-failed",)
    for call in github.add_labels.call_args_list:
        labels = call.args[2] if len(call.args) > 2 else call.kwargs.get("labels") or []
        assert "ci-pipeline-running" not in labels

    # Genuine re-run: fresh labels confirm only ci-pipeline-running → allow sync.
    github.reset_mock()
    with CIResultProcessor(config, store, github_client=github) as processor:
        with patch.object(
            processor,
            "_fresh_gitcode_ci_labels",
            return_value=["ci-pipeline-running"],
        ):
            outcomes = processor.process_snapshot(snapshot)

    assert any(o.reason == "label_sync" and o.ci_status == "ci-pipeline-running" for o in outcomes)
    assert store.get_last_synced_labels(sync_key) == ("ci-pipeline-running",)


def test_label_sync_no_whitelist_non_ci_labels_sync(tmp_path) -> None:
    """非 CI 标签（旧白名单只放行 ci-pipeline-*）也必须同步到 GitHub。"""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)

    snapshot = _snapshot(CIStatus.UNKNOWN, comment_id="201")
    snapshot.labels = ["priority/high", "type/bug", "area/ci"]
    snapshot.ci_results = []
    snapshot.ci_result = None

    github = MagicMock()
    github.current_head_sha.return_value = snapshot.metadata.head_sha
    github.is_pr_open.return_value = True
    github.list_labels.return_value = []
    github.add_labels.return_value = list(snapshot.labels)

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(snapshot)

    assert any(o.reason == "label_sync" and o.writeback_ok for o in outcomes)
    github.add_labels.assert_called_once_with(
        "acme/demo", 1, ["priority/high", "type/bug", "area/ci"]
    )
    assert store.get_last_synced_labels(sync_key) == (
        "priority/high",
        "type/bug",
        "area/ci",
    )


def test_label_sync_removes_github_labels_gone_from_gitcode(tmp_path) -> None:
    """GitCode 删掉的标签，GitHub 侧也要移除（集合对齐）。"""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_labels_synced(sync_key, ("stale-label", "priority/high"))

    snapshot = _snapshot(CIStatus.UNKNOWN, comment_id="202")
    snapshot.labels = ["priority/high"]
    snapshot.ci_results = []
    snapshot.ci_result = None

    github = MagicMock()
    github.current_head_sha.return_value = snapshot.metadata.head_sha
    github.is_pr_open.return_value = True
    github.list_labels.return_value = ["stale-label", "priority/high"]

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(snapshot)

    assert any(o.reason == "label_sync" and o.writeback_ok for o in outcomes)
    github.remove_label.assert_called_once_with("acme/demo", 1, "stale-label")
    github.add_labels.assert_not_called()
    assert store.get_last_synced_labels(sync_key) == ("priority/high",)


def test_label_sync_skips_when_set_unchanged(tmp_path) -> None:
    """标签集合没变化时不得反复打标签。"""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_labels_synced(sync_key, ("priority/high",))

    snapshot = _snapshot(CIStatus.UNKNOWN, comment_id="203")
    snapshot.labels = ["priority/high"]
    snapshot.ci_results = []
    snapshot.ci_result = None

    github = MagicMock()

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(snapshot)

    assert all(o.reason != "label_sync" for o in outcomes)
    github.add_labels.assert_not_called()
    github.remove_label.assert_not_called()


def test_label_sync_excludes_cla_labels(tmp_path) -> None:
    """mindspore-cla/* 是 GitCode 门控状态，不得同步到 GitHub。"""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)

    snapshot = _snapshot(CIStatus.UNKNOWN, comment_id="204")
    snapshot.labels = [
        "mindspore-cla/no",
        "mindspore-cla/yes",
        "priority/high",
    ]
    snapshot.ci_results = []
    snapshot.ci_result = None

    github = MagicMock()
    github.current_head_sha.return_value = snapshot.metadata.head_sha
    github.is_pr_open.return_value = True
    github.list_labels.return_value = []
    github.add_labels.return_value = ["priority/high"]

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(snapshot)

    assert any(o.reason == "label_sync" and o.writeback_ok for o in outcomes)
    github.add_labels.assert_called_once_with("acme/demo", 1, ["priority/high"])
    assert store.get_last_synced_labels(sync_key) == ("priority/high",)


def test_label_sync_leaves_cla_labels_on_github_untouched(tmp_path) -> None:
    """GitHub 上已存在的 cla 标签保持不动（既不加也不删）。"""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    sync_key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_labels_synced(sync_key, ("priority/high",))

    snapshot = _snapshot(CIStatus.UNKNOWN, comment_id="205")
    snapshot.labels = ["priority/high"]
    snapshot.ci_results = []
    snapshot.ci_result = None

    github = MagicMock()
    github.current_head_sha.return_value = snapshot.metadata.head_sha
    github.is_pr_open.return_value = True
    github.list_labels.return_value = ["priority/high", "mindspore-cla/yes"]

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(snapshot)

    # 集合未变化（cla 被排除在 desired 外），label_sync 完全跳过
    assert all(o.reason != "label_sync" for o in outcomes)
    github.remove_label.assert_not_called()
    github.add_labels.assert_not_called()


def test_one_way_mode_never_writes_gitcode_snapshot_back_to_github(tmp_path) -> None:
    config = replace(
        _config(tmp_path),
        enable_gitcode_to_github_sync=False,
        enable_github_comment_sync=False,
    )
    store = StateStore(config.state_file)
    github = MagicMock()

    with CIResultProcessor(config, store, github_client=github) as processor:
        outcomes = processor.process_snapshot(_snapshot(CIStatus.SUCCESSFUL))

    assert [outcome.reason for outcome in outcomes] == ["no_new_ci_comments"]
    github.current_head_sha.assert_not_called()
    github.create_pr_comment.assert_not_called()
    github.add_labels.assert_not_called()
    github.remove_label.assert_not_called()
