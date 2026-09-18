from pathlib import Path

from bot2_ci_writeback.scanner.ci_comment import (
    SYNC_MODE_ALLOWLIST,
    SYNC_MODE_DENYLIST,
    GitCodeComment,
    find_latest_ci_comment,
    find_unsynced_comments,
    is_ci_result_comment,
    is_denylisted_comment,
    is_openlibing_ci_author,
    normalize_sync_mode,
    should_sync_comment,
)


FIXTURE = Path(__file__).parent / "fixtures" / "gitcode_ci_comment.html"


def test_is_ci_result_comment_matches_pipeline_html() -> None:
    body = FIXTURE.read_text(encoding="utf-8")
    assert is_ci_result_comment(body) is True


def test_ignores_non_ci_comments() -> None:
    assert is_ci_result_comment("Thanks for the PR!") is False
    assert is_ci_result_comment("<!-- bot1-mirror-meta -->") is False
    assert is_ci_result_comment("Please review the changes.") is False


def test_picks_latest_ci_comment() -> None:
    older = GitCodeComment(
        comment_id="1",
        body="Looks good to me.",
        created_at="2026-01-01T00:00:00Z",
    )
    ci_old = GitCodeComment(
        comment_id="2",
        body=FIXTURE.read_text(encoding="utf-8").replace("SUCCESS", "FAILED", 1),
        created_at="2026-01-01T01:00:00Z",
    )
    ci_new = GitCodeComment(
        comment_id="3",
        body=FIXTURE.read_text(encoding="utf-8"),
        created_at="2026-01-02T00:00:00Z",
    )
    found = find_latest_ci_comment([older, ci_old, ci_new])
    assert found is not None
    assert found.comment_id == "3"


def test_accepts_unicode_success_markers() -> None:
    body = "<table><tr><td>CodeCheck</td><td>✅SUCCESS</td><td>点此跳转</td></tr></table>"
    assert is_ci_result_comment(body) is True


def test_accepts_pulls_api_comment_body() -> None:
    body = (
        "<table><tr><td>SCA</td><td>&#9989;SUCCESS</td>"
        "<td><a href='https://openjiuwen-ci.obs.cn-north-4.myhuaweicloud.com/x'>点此跳转</a></td></tr></table>"
    )
    assert is_ci_result_comment(body) is True


def test_openlibing_ci_author_always_syncable() -> None:
    comment = GitCodeComment(
        comment_id="42",
        body="Pipeline check summary without HTML markers.",
        author="openLiBingCI",
    )
    assert is_openlibing_ci_author(comment.author) is True
    assert should_sync_comment(comment) is True


def test_find_unsynced_comments_skips_known_ids() -> None:
    ci = GitCodeComment(
        comment_id="3",
        body=FIXTURE.read_text(encoding="utf-8"),
        created_at="2026-01-02T00:00:00Z",
    )
    found = find_unsynced_comments([ci], {"3"})
    assert found == []
    found = find_unsynced_comments([ci], set())
    assert len(found) == 1
    assert found[0].comment_id == "3"


# --- Denylist (blacklist) mode ---------------------------------------------


def test_normalize_sync_mode_aliases() -> None:
    assert normalize_sync_mode("whitelist") == SYNC_MODE_ALLOWLIST
    assert normalize_sync_mode("allowlist") == SYNC_MODE_ALLOWLIST
    assert normalize_sync_mode("blacklist") == SYNC_MODE_DENYLIST
    assert normalize_sync_mode("denylist") == SYNC_MODE_DENYLIST
    # Unknown / empty defaults to denylist (the new default).
    assert normalize_sync_mode("") == SYNC_MODE_DENYLIST
    assert normalize_sync_mode(None) == SYNC_MODE_DENYLIST


def test_denylist_blocks_bot1_metadata() -> None:
    assert is_denylisted_comment("<!-- bot1-mirror-meta -->\ngithub_pr: 5") is True


def test_denylist_blocks_openjiuwen_welcome() -> None:
    body = (
        "欢迎来到 openJiuwen 社区\n\nHey @openjiuwen-sync , 感谢你对社区的贡献.\n\n机器人使用手册"
    )
    assert is_denylisted_comment(body) is True


def test_denylist_blocks_atomgit_guide() -> None:
    body = "AtomGit AI 助手使用指南\n\n在 PR 评论中使用命令即可触发。"
    assert is_denylisted_comment(body) is True


def test_denylist_blocks_command_only_comments() -> None:
    assert is_denylisted_comment("/lgtm") is True
    assert is_denylisted_comment("/lgtm\n/approve") is True
    assert is_denylisted_comment("/check-pr") is True
    assert is_denylisted_comment("/ai review") is True


def test_denylist_blocks_review_feedback_and_notification() -> None:
    review = (
        "Review Code Feedback\n\nThe label lgtm-zepinzhang was added to this "
        "pull request."
    )
    notification = (
        "Notification\n\nThis pull request has been changed(code update) or "
        "closed, so removes the following label(s): ci-pipeline-passed."
    )
    assert is_denylisted_comment(review) is True
    assert is_denylisted_comment(notification) is True


def test_denylist_blocks_cla_messages() -> None:
    success = "CLA 签署成功\n\nKevinLLLove, 感谢您的代码贡献。"
    guide = "CLA 签署引导\n\n@openjiuwen-sync , 感谢您的代码贡献。"
    handbook = (
        "CLA 签署指导手册\n"
        "\n"
        "添加 CLA 标签失败，请通过评论 /check-cla 再次检查。 🙏"
    )
    assert is_denylisted_comment(success) is True
    assert is_denylisted_comment(guide) is True
    assert is_denylisted_comment(handbook) is True


def test_denylist_blocks_reverse_sync_marker() -> None:
    body = (
        "<!-- bot2-github-comment-sync -->\n"
        "@alice on GitHub:\n"
        "\n"
        "looks good"
    )
    assert is_denylisted_comment(body) is True
    assert should_sync_comment(
        GitCodeComment(comment_id="1", body=body),
        mode=SYNC_MODE_DENYLIST,
    ) is False


def test_denylist_allows_quoting_reverse_sync_marker() -> None:
    body = (
        "> @alice on GitHub:\n"
        "> \n"
        "> looks good\n"
        "> <!-- bot2-github-comment-sync -->\n"
        "\n"
        "I agree with the above"
    )
    assert is_denylisted_comment(body) is False
    assert should_sync_comment(
        GitCodeComment(comment_id="1", body=body),
        mode=SYNC_MODE_DENYLIST,
    ) is True


def test_denylist_blocks_pipeline_running_notice() -> None:
    body = (
        "The pipeline(pipeline number:3931) is running. Please wait a moment..."
    )
    assert is_denylisted_comment(body) is True
    assert should_sync_comment(
        GitCodeComment(comment_id="1", body=body),
        mode=SYNC_MODE_DENYLIST,
    ) is False


def test_denylist_blocks_bare_ci_pipeline_command() -> None:
    """Bare CI pipeline triggers must not bounce GitCode→GitHub after reverse posts."""
    for body in (
        "ci-pipeline",
        "CI-Pipeline",
        "ci-pipeline\n",
        "ci-pipeline-enterprise",
        "CI-Pipeline-Enterprise",
        "ci-pipeline-enterprise\n",
    ):
        assert is_denylisted_comment(body) is True
        assert should_sync_comment(
            GitCodeComment(comment_id="1", body=body),
            mode=SYNC_MODE_DENYLIST,
        ) is False


def test_denylist_allows_regular_and_ci_comments() -> None:
    # A normal human discussion comment IS synced in denylist mode.
    human = GitCodeComment(comment_id="1", body="这个改动看起来不错，麻烦补个测试。")
    assert is_denylisted_comment(human.body) is False
    assert should_sync_comment(human, mode=SYNC_MODE_DENYLIST) is True
    # CI output still syncs.
    ci = GitCodeComment(comment_id="2", body=FIXTURE.read_text(encoding="utf-8"))
    assert should_sync_comment(ci, mode=SYNC_MODE_DENYLIST) is True


def test_denylist_mixed_command_and_text_is_synced() -> None:
    # Only pure command comments are blocked; commands mixed with real text sync.
    body = "/lgtm\n这个 PR 我已经 review 过了，逻辑没问题。"
    assert is_denylisted_comment(body) is False


def test_allowlist_mode_unchanged() -> None:
    # Legacy whitelist still only syncs CI output / openLiBingCI comments.
    human = GitCodeComment(comment_id="1", body="这个改动看起来不错。")
    assert should_sync_comment(human, mode=SYNC_MODE_ALLOWLIST) is False
    ci = GitCodeComment(comment_id="2", body=FIXTURE.read_text(encoding="utf-8"))
    assert should_sync_comment(ci, mode=SYNC_MODE_ALLOWLIST) is True
