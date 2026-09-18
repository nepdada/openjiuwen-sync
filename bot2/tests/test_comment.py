from bot2_ci_writeback.writeback.comment import (
    META_START,
    format_writeback_comment,
    neutralize_github_hash_autolinks,
)


def test_neutralize_github_hash_autolinks_breaks_list_markers() -> None:
    escaped = neutralize_github_hash_autolinks("关于 #1 的问题，以及 #2 和 #10")
    assert escaped == "关于 #\u200b1 的问题，以及 #\u200b2 和 #\u200b10"
    # Visually identical when rendered, but GitHub will not autolink to PR #1.


def test_neutralize_skips_fenced_and_inline_code() -> None:
    body = "see `#1` and\n```python\n#1 = True\n```\nitem #2"
    escaped = neutralize_github_hash_autolinks(body)
    assert "`#1`" in escaped
    assert "#1 = True" in escaped
    assert "#\u200b2" in escaped


def test_neutralize_preserves_html_numeric_entities() -> None:
    body = "<td>&#9989;SUCCESS</td><td>&#10060;FAILED</td><td>&#x2705;OK</td>"
    assert neutralize_github_hash_autolinks(body) == body
    mixed = "状态 &#9989;SUCCESS，第 #1 点"
    escaped = neutralize_github_hash_autolinks(mixed)
    assert "&#9989;SUCCESS" in escaped
    assert "#\u200b1" in escaped
    assert "&#\u200b9989" not in escaped


def test_neutralize_cjk_adjacent_bare_hash() -> None:
    escaped = neutralize_github_hash_autolinks("参见这个#1958")
    assert escaped == "参见这个#\u200b1958"
    assert "#1958" not in escaped.replace("#\u200b1958", "")


def test_neutralize_preserves_hash_fragment_on_cjk_url() -> None:
    url = "https://example.com/对话#1958"
    body = f"见 {url} 以及这个#9"
    escaped = neutralize_github_hash_autolinks(body)
    assert url in escaped
    assert "#\u200b9" in escaped
    assert "对话#\u200b1958" not in escaped


def test_neutralize_preserves_gitcode_issue_markdown_links() -> None:
    link = "[#1246](https://gitcode.com/openJiuwen/agent-core/issues/1246)"
    body = f"参见 {link}，以及纯文本 #1"
    escaped = neutralize_github_hash_autolinks(body)
    assert link in escaped
    assert "#\u200b1" in escaped
    assert "[#\u200b1246]" not in escaped


def test_format_writeback_comment_neutralizes_hash_in_body() -> None:
    body = format_writeback_comment(
        head_sha="abc123",
        body="第 #1 点：需要补充测试",
        stale=False,
    )
    assert "#\u200b1" in body
    assert "需要补充测试" in body


def test_format_writeback_comment_omits_gitcode_author_metadata() -> None:
    body = format_writeback_comment(
        head_sha="abc123",
        body="review feedback",
        stale=False,
    )
    assert "gitcode_author" not in body
    assert "gitcode_user_id" not in body
    assert "gitcode_created_at" not in body
    assert "review feedback" in body


def test_format_writeback_comment_includes_head_sha() -> None:
    body = format_writeback_comment(head_sha="abc123", body="ci output", stale=False)
    assert META_START in body
    assert "head_sha: `abc123`" in body
    assert "ci output" in body
    assert "Stale" not in body


def test_format_writeback_comment_marks_stale() -> None:
    body = format_writeback_comment(head_sha="abc123", body="ci output", stale=True)
    assert "head_sha: `abc123`" in body
    assert "ci-pipeline-running" in body
    assert "ci output" in body
