"""Tests for the Bot3 GitHub Issues REST client."""

from __future__ import annotations

import json

import httpx

from bot3_issue_sync.github_client import GitHubIssuesClient


def _client(handler: httpx.MockTransport) -> GitHubIssuesClient:
    return GitHubIssuesClient(
        lambda: "test-installation-token",
        transport=handler,
        retry_attempts=1,
    )


def test_create_issue_posts_expected_payload_and_returns_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/repos/octo/example/issues"
        assert request.headers["Authorization"] == "Bearer test-installation-token"
        assert json.loads(request.content) == {"title": "Mirror this", "body": "Issue body"}
        return httpx.Response(201, json={"number": 42, "title": "Mirror this"})

    client = _client(httpx.MockTransport(handler))
    try:
        assert client.create_issue("octo/example", "Mirror this", "Issue body") == {
            "number": 42,
            "title": "Mirror this",
        }
    finally:
        client.close()


def test_update_issue_sends_labels_and_type() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.headers["X-GitHub-Api-Version"] == "2026-03-10"
        assert json.loads(request.content) == {
            "title": "t",
            "labels": ["api", "priority/major"],
            "type": "缺陷",
        }
        return httpx.Response(200, json={"number": 7, "type": {"name": "缺陷"}})

    client = _client(httpx.MockTransport(handler))
    try:
        assert client.update_issue(
            "octo/example",
            7,
            title="t",
            labels=["api", "priority/major"],
            type="缺陷",
        )["number"] == 7
    finally:
        client.close()

    pages_requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        pages_requested.append(request.url.params["page"])
        page = int(request.url.params["page"])
        return httpx.Response(200, json=[{"number": page * 100 + index} for index in range(100)])

    client = _client(httpx.MockTransport(handler))
    try:
        issues = client.list_issues("octo/example", max_pages=2)
    finally:
        client.close()

    assert pages_requested == ["1", "2"]
    assert len(issues) == 200
