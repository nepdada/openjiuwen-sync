"""Tests for GitHub closing-issue discovery and neutral managed blocks."""

from __future__ import annotations

import json

import httpx

from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.issue_links import (
    MANAGED_BLOCK_END,
    related_issues_block_hash,
    render_related_issues_block,
)


def test_list_closing_issue_numbers_prefers_graphql() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/graphql"
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "pullRequest": {
                            "closingIssuesReferences": {
                                "nodes": [{"number": 715}, {"number": 10}]
                            }
                        }
                    }
                }
            },
        )

    transport = httpx.MockTransport(handler)
    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(base_url="https://api.github.com", transport=transport)

    assert client.list_closing_issue_numbers("o", "r", 512, pr_body="Fixes #999") == [
        715,
        10,
        999,
    ]


def test_list_closing_issue_numbers_falls_back_to_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    transport = httpx.MockTransport(handler)
    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(base_url="https://api.github.com", transport=transport)

    assert client.list_closing_issue_numbers(
        "o", "r", 512, pr_body="Closes #42\nResolves #7"
    ) == [42, 7]
    assert client.fetch_closing_issue_numbers_graphql("o", "r", 512) is None


def test_list_closing_issue_numbers_include_body_false_is_graphql_only() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "pullRequest": {
                            "closingIssuesReferences": {
                                "nodes": [{"number": 715}]
                            }
                        }
                    }
                }
            },
        )

    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    assert client.list_closing_issue_numbers(
        "o", "r", 512, pr_body="Fixes #999", include_body=False
    ) == [715]


def test_ensure_related_issues_block_materializes_fence_and_strips_only_legacy() -> None:
    current = "meta\n\nRelated issue: Fixes #20\nFixes #18\n"
    patched: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"body": current})
        if request.method == "PATCH":
            data = json.loads(request.content.decode())
            patched["body"] = data["body"]
            return httpx.Response(200, json=data)
        raise AssertionError(request.url.path)

    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    pairs, block_hash = client.ensure_related_issues_block(
        "o",
        "r",
        12,
        [(20, 200), (19, 190), (20, 200)],
        github_repo="o/r",
        gitcode_owner="gc",
        gitcode_repo="mirror",
    )

    expected_block = render_related_issues_block(
        side="github",
        github_repo="o/r",
        gitcode_owner="gc",
        gitcode_repo="mirror",
        pairs=[(19, 190), (20, 200)],
    )
    assert pairs == [(19, 190), (20, 200)]
    assert block_hash == related_issues_block_hash(expected_block)
    assert patched["body"].rstrip().endswith(MANAGED_BLOCK_END)
    assert "Related issue: Fixes #20" not in patched["body"]
    assert "Fixes #18" in patched["body"]
    assert "- Fixes #19" in expected_block
    assert "- Fixes #20" in expected_block
    assert "gitcode.com" not in expected_block


def test_ensure_related_issues_block_removes_fence_when_pairs_empty() -> None:
    current = (
        "meta\n\n<!-- bot1-related-issues -->\nLinked Closing Issues:\n"
        "- stale\n<!-- /bot1-related-issues -->\n"
    )
    patched: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"body": current})
        data = json.loads(request.content.decode())
        patched["body"] = data["body"]
        return httpx.Response(200, json=data)

    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )

    assert client.ensure_related_issues_block(
        "o",
        "r",
        12,
        [],
        github_repo="o/r",
        gitcode_owner="gc",
        gitcode_repo="mirror",
    ) == ([], None)
    assert "<!-- bot1-related-issues -->" not in patched["body"]


def test_ensure_related_issues_block_returns_none_when_empty_clear_patch_fails() -> None:
    current = (
        "meta\n\n<!-- bot1-related-issues -->\nLinked Closing Issues:\n"
        "- stale\n<!-- /bot1-related-issues -->\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"body": current})
        return httpx.Response(500, json={"message": "boom"})

    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )

    assert client.ensure_related_issues_block(
        "o",
        "r",
        12,
        [],
        github_repo="o/r",
        gitcode_owner="gc",
        gitcode_repo="mirror",
    ) is None
