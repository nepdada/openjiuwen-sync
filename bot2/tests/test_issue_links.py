"""Tests for cross-platform issue/PR link rewrite via Bot3 / Bot1 mappings."""

from __future__ import annotations

import json
from pathlib import Path

from bot2_ci_writeback.sync.issue_links import (
    Bot1PrIndex,
    Bot3IssueIndex,
    Bot4MetaPrResolver,
    Bot4PrIndex,
    format_github_forward_comment,
    rewrite_gitcode_issue_links,
    rewrite_github_issue_refs,
)
from bot2_ci_writeback.writeback.github_comment_format import (
    format_github_to_gitcode_comment,
)


def _write_bot3_state(path: Path, issues: dict) -> None:
    path.write_text(json.dumps({"issues": issues, "comments": {}}), encoding="utf-8")


def _write_bot1_state(path: Path, syncs: dict) -> None:
    path.write_text(json.dumps({"syncs": syncs}), encoding="utf-8")


def test_rewrite_replaces_mapped_gitcode_issue_markdown_link(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(
        state,
        {
            "openJiuwen/test-sync#18": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_issue_number": 18,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_issue_number": 42,
            }
        },
    )
    index = Bot3IssueIndex(state)
    body = (
        "see [#18](https://gitcode.com/openJiuwen/test-sync/issues/18) please"
    )
    out = rewrite_gitcode_issue_links(
        body, github_repo="openJiuwen-ai/test-sync", lookup=index.lookup
    )
    assert out == "see #42 please"
    assert "gitcode.com" not in out


def test_rewrite_keeps_unmapped_link_unchanged(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(state, {})
    index = Bot3IssueIndex(state)
    link = "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"
    body = f"see {link}"
    out = rewrite_gitcode_issue_links(
        body, github_repo="openJiuwen-ai/test-sync", lookup=index.lookup
    )
    assert out == body


def test_rewrite_uses_qualified_ref_when_github_repos_differ(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(
        state,
        {
            "openJiuwen/test-sync#18": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_issue_number": 18,
                "github_repo": "openJiuwen-ai/other",
                "github_issue_number": 7,
            }
        },
    )
    index = Bot3IssueIndex(state)
    body = "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"
    out = rewrite_gitcode_issue_links(
        body, github_repo="openJiuwen-ai/test-sync", lookup=index.lookup
    )
    assert out == "openJiuwen-ai/other#7"


def test_rewrite_noop_without_lookup() -> None:
    body = "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"
    assert rewrite_gitcode_issue_links(body, github_repo="x/y", lookup=None) == body


def test_rewrite_missing_state_file_is_noop(tmp_path: Path) -> None:
    index = Bot3IssueIndex(tmp_path / "missing.json")
    body = "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"
    assert (
        rewrite_gitcode_issue_links(
            body, github_repo="openJiuwen-ai/test-sync", lookup=index.lookup
        )
        == body
    )


def test_rewrite_github_bare_hash_to_gitcode_link(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(
        state,
        {
            "openJiuwen/test-sync#18": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_issue_number": 18,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_issue_number": 42,
            }
        },
    )
    index = Bot3IssueIndex(state)
    out = rewrite_github_issue_refs(
        "please see #42 thanks",
        github_repo="openJiuwen-ai/test-sync",
        lookup=index.lookup_by_github,
    )
    assert out == (
        "please see [#18](https://gitcode.com/openJiuwen/test-sync/issues/18) thanks"
    )


def test_rewrite_github_unmapped_bare_hash_unchanged(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(state, {})
    index = Bot3IssueIndex(state)
    body = "please see #99 thanks"
    assert (
        rewrite_github_issue_refs(
            body,
            github_repo="openJiuwen-ai/test-sync",
            lookup=index.lookup_by_github,
        )
        == body
    )


def test_rewrite_github_qualified_ref(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(
        state,
        {
            "openJiuwen/other#3": {
                "gitcode_repo": "openJiuwen/other",
                "gitcode_issue_number": 3,
                "github_repo": "openJiuwen-ai/other",
                "github_issue_number": 7,
            }
        },
    )
    index = Bot3IssueIndex(state)
    out = rewrite_github_issue_refs(
        "see openJiuwen-ai/other#7",
        github_repo="openJiuwen-ai/test-sync",
        lookup=index.lookup_by_github,
    )
    assert out == "see [#3](https://gitcode.com/openJiuwen/other/issues/3)"


def test_rewrite_github_skips_code_spans(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(
        state,
        {
            "openJiuwen/test-sync#18": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_issue_number": 18,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_issue_number": 42,
            }
        },
    )
    index = Bot3IssueIndex(state)
    body = "code `#42` and real #42"
    out = rewrite_github_issue_refs(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=index.lookup_by_github,
    )
    assert "`#42`" in out
    assert "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)" in out


def test_rewrite_github_falls_back_to_bot1_pr_mapping(tmp_path: Path) -> None:
    bot3 = tmp_path / "bot3-issue-state.json"
    bot1 = tmp_path / "bot1-state.json"
    _write_bot3_state(bot3, {})
    _write_bot1_state(
        bot1,
        {
            "openJiuwen-ai/test-sync#42": {
                "status": "active",
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 42,
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 55,
            }
        },
    )
    out = rewrite_github_issue_refs(
        "see #42",
        github_repo="openJiuwen-ai/test-sync",
        lookup=Bot3IssueIndex(bot3).lookup_by_github,
        pr_lookup=Bot1PrIndex(bot1).lookup,
    )
    assert out == (
        "see [!55](https://gitcode.com/openJiuwen/test-sync/merge_requests/55)"
    )


def test_rewrite_github_prefers_bot3_issue_over_bot1_pr(tmp_path: Path) -> None:
    bot3 = tmp_path / "bot3-issue-state.json"
    bot1 = tmp_path / "bot1-state.json"
    _write_bot3_state(
        bot3,
        {
            "openJiuwen/test-sync#18": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_issue_number": 18,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_issue_number": 42,
            }
        },
    )
    _write_bot1_state(
        bot1,
        {
            "openJiuwen-ai/test-sync#42": {
                "status": "active",
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 42,
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 99,
            }
        },
    )
    out = rewrite_github_issue_refs(
        "see #42",
        github_repo="openJiuwen-ai/test-sync",
        lookup=Bot3IssueIndex(bot3).lookup_by_github,
        pr_lookup=Bot1PrIndex(bot1).lookup,
    )
    assert "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)" in out
    assert "merge_requests/99" not in out


def test_rewrite_github_pull_url_via_bot1(tmp_path: Path) -> None:
    bot1 = tmp_path / "bot1-state.json"
    _write_bot1_state(
        bot1,
        {
            "openJiuwen-ai/test-sync#7": {
                "status": "active",
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 7,
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 70,
            }
        },
    )
    out = rewrite_github_issue_refs(
        "see https://github.com/openJiuwen-ai/test-sync/pull/7",
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=Bot1PrIndex(bot1).lookup,
    )
    assert out == (
        "see [!70](https://gitcode.com/openJiuwen/test-sync/merge_requests/70)"
    )


def test_rewrite_github_pull_via_bot4(tmp_path: Path) -> None:
    bot4 = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        bot4,
        {
            "openJiuwen/test-sync#9": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 9,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 99,
                "github_branch": "sync/pr-9",
            }
        },
    )
    out = rewrite_github_issue_refs(
        "see #99 and https://github.com/openJiuwen-ai/test-sync/pull/99",
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=Bot4PrIndex(bot4).lookup_by_github,
    )
    assert "[!9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)" in out
    assert "#99" not in out.replace("[!9]", "")
    assert "github.com" not in out


def test_format_github_to_gitcode_rewrites_bot4_pr(tmp_path: Path) -> None:
    bot4 = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        bot4,
        {
            "openJiuwen/test-sync#9": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 9,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 99,
                "github_branch": "sync/pr-9",
            }
        },
    )
    out = format_github_to_gitcode_comment(
        author="alice",
        body="related #99",
        github_repo="openJiuwen-ai/test-sync",
        bot4_pr_index=Bot4PrIndex(bot4),
    )
    assert "[!9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)" in out


def test_rewrite_github_pull_via_bot4_meta_body_when_state_missing() -> None:
    from shared.bot4_pr_sync import format_bot4_meta

    meta_body = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=99,
        github_branch="sync/pr-9",
    )
    resolver = Bot4MetaPrResolver(
        fetch_github_pr_body=lambda repo, num: meta_body if num == 99 else None,
    )
    out = rewrite_github_issue_refs(
        "see #99",
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=resolver.lookup_by_github,
    )
    assert out == "see [!9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)"


def test_rewrite_gitcode_mr_via_bot4_meta_body_when_state_missing() -> None:
    from shared.bot4_pr_sync import format_bot4_meta

    meta_body = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=99,
        github_branch="sync/pr-9",
    )
    resolver = Bot4MetaPrResolver(
        fetch_gitcode_pr_body=lambda repo, num: meta_body if num == 9 else None,
    )
    out = rewrite_gitcode_issue_links(
        "see [!9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)",
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=resolver.lookup,
    )
    assert out == "see #99"


def test_bot4_meta_resolver_keeps_original_without_meta() -> None:
    resolver = Bot4MetaPrResolver(
        fetch_github_pr_body=lambda repo, num: "plain body without meta",
    )
    out = rewrite_github_issue_refs(
        "see #99",
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=resolver.lookup_by_github,
    )
    assert out == "see #99"


def test_format_github_to_gitcode_rewrites_mapped_issue(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(
        state,
        {
            "openJiuwen/test-sync#18": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_issue_number": 18,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_issue_number": 42,
            }
        },
    )
    index = Bot3IssueIndex(state)
    out = format_github_to_gitcode_comment(
        author="alice",
        body="fixes #42",
        github_repo="openJiuwen-ai/test-sync",
        issue_index=index,
    )
    assert "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)" in out
    assert "#42" not in out.replace("[#18]", "")


def test_format_github_to_gitcode_falls_back_to_bot1_pr(tmp_path: Path) -> None:
    bot1 = tmp_path / "bot1-state.json"
    _write_bot1_state(
        bot1,
        {
            "openJiuwen-ai/test-sync#3": {
                "status": "active",
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 3,
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 30,
            }
        },
    )
    out = format_github_to_gitcode_comment(
        author="alice",
        body="related #3",
        github_repo="openJiuwen-ai/test-sync",
        issue_index=Bot3IssueIndex(tmp_path / "missing.json"),
        pr_index=Bot1PrIndex(bot1),
    )
    assert "[!30](https://gitcode.com/openJiuwen/test-sync/merge_requests/30)" in out


def test_format_github_forward_comment_rewrites_then_neutralizes(
    tmp_path: Path,
) -> None:
    state = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(
        state,
        {
            "openJiuwen/test-sync#18": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_issue_number": 18,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_issue_number": 42,
            }
        },
    )
    index = Bot3IssueIndex(state)
    body = (
        "fix [#18](https://gitcode.com/openJiuwen/test-sync/issues/18) "
        "and also bare #9"
    )
    out = format_github_forward_comment(
        head_sha="abc",
        body=body,
        stale=False,
        github_repo="openJiuwen-ai/test-sync",
        issue_index=index,
    )
    assert "#42" in out
    assert "gitcode.com" not in out
    # Unmapped bare hash still neutralized (no autolink to wrong PR).
    assert "#\u200b9" in out


def _write_bot4_state(path: Path, mappings: dict) -> None:
    path.write_text(json.dumps({"mappings": mappings}), encoding="utf-8")


def test_rewrite_gitcode_mr_link_via_bot1(tmp_path: Path) -> None:
    bot1 = tmp_path / "bot1-state.json"
    _write_bot1_state(
        bot1,
        {
            "openJiuwen-ai/test-sync#7": {
                "status": "active",
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 7,
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 70,
            }
        },
    )
    body = "see [!70](https://gitcode.com/openJiuwen/test-sync/merge_requests/70)"
    out = rewrite_gitcode_issue_links(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=Bot1PrIndex(bot1).lookup_by_gitcode,
    )
    assert out == "see #7"
    assert "gitcode.com" not in out


def test_rewrite_gitcode_pulls_url_via_bot4(tmp_path: Path) -> None:
    bot4 = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        bot4,
        {
            "openJiuwen/test-sync#9": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 9,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 99,
                "github_branch": "sync/pr-9",
            }
        },
    )
    body = "see https://gitcode.com/openJiuwen/test-sync/pulls/9"
    out = rewrite_gitcode_issue_links(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=Bot4PrIndex(bot4).lookup,
    )
    assert out == "see #99"


def test_rewrite_gitcode_pr_unmapped_keeps_original(tmp_path: Path) -> None:
    bot1 = tmp_path / "bot1-state.json"
    _write_bot1_state(bot1, {})
    link = "[!70](https://gitcode.com/openJiuwen/test-sync/merge_requests/70)"
    body = f"see {link}"
    out = rewrite_gitcode_issue_links(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=Bot1PrIndex(bot1).lookup_by_gitcode,
    )
    assert out == body


def test_format_github_forward_rewrites_gitcode_pr(
    tmp_path: Path,
) -> None:
    bot4 = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        bot4,
        {
            "openJiuwen/test-sync#9": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 9,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 99,
                "github_branch": "sync/pr-9",
            }
        },
    )
    out = format_github_forward_comment(
        head_sha="abc",
        body="related [!9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)",
        stale=False,
        github_repo="openJiuwen-ai/test-sync",
        bot4_pr_index=Bot4PrIndex(bot4),
    )
    assert "#99" in out
    assert "gitcode.com" not in out
