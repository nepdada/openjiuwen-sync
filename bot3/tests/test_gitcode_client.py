from __future__ import annotations

import httpx

from bot3_issue_sync.gitcode_client import GitCodeIssuesClient


def test_get_issue_sends_bearer_and_returns_detail() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization", "")
        seen["path"] = request.url.path
        return httpx.Response(200, json={"number": 7, "priority": 0})

    client = GitCodeIssuesClient(
        "tok", transport=httpx.MockTransport(handler), retry_attempts=1
    )
    detail = client.get_issue("openJiuwen/test-sync", 7)

    assert detail == {"number": 7, "priority": 0}
    assert seen["auth"] == "Bearer tok"
    assert seen["path"] == "/api/v5/repos/openJiuwen/test-sync/issues/7"


def test_list_issue_comments_paginates() -> None:
    pages = {
        "1": [{"id": 1}, {"id": 2}],
        "2": [{"id": 3}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "1")
        return httpx.Response(200, json=pages.get(page, []))

    client = GitCodeIssuesClient(
        "tok", transport=httpx.MockTransport(handler), retry_attempts=1
    )
    comments = client.list_issue_comments(
        "openJiuwen/test-sync", 7, per_page=2, max_pages=5
    )

    assert [c["id"] for c in comments] == [1, 2, 3]
