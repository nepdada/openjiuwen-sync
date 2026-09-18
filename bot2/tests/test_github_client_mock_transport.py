"""GitHubWritebackClient unit tests via httpx.MockTransport."""

from __future__ import annotations

import json

import httpx
import pytest

from bot2_ci_writeback.writeback.github_client import (
    GitHubWritebackClient,
    _as_dict_items,
    _log_github_response_error,
    _parse_link_last_page,
)


def _client(handler) -> GitHubWritebackClient:
    client = GitHubWritebackClient("tok")
    client._http.close()
    client._http = httpx.Client(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        event_hooks={"request": [client._inject_auth]},
    )
    return client


def test_parse_link_last_page_edge_cases() -> None:
    assert _parse_link_last_page('<https://api.github.com/x>; rel="next"') is None
    assert _parse_link_last_page('<https://api.github.com/x>; rel="last"') is None
    assert _parse_link_last_page('<https://api.github.com/x?page=nope>; rel="last"') is None


def test_as_dict_items_non_list() -> None:
    assert _as_dict_items({"id": 1}) == []
    assert _as_dict_items([{"id": 1}, "skip", 2]) == [{"id": 1}]


def test_log_github_response_error_ignores_non_target_status() -> None:
    request = httpx.Request("POST", "https://api.github.com/x")
    _log_github_response_error(
        httpx.Response(404, request=request),
        context="review comment",
        github_repo="a/b",
        github_pr=1,
    )


def test_log_github_response_error_json_and_text() -> None:
    request = httpx.Request("POST", "https://api.github.com/x")
    _log_github_response_error(
        httpx.Response(422, json={"message": "bad"}, request=request),
        context="review comment",
        github_repo="a/b",
        github_pr=1,
    )
    _log_github_response_error(
        httpx.Response(403, text="forbidden", request=request),
        context="review comment",
        github_repo="a/b",
        github_pr=1,
    )


def test_callable_token_and_context_manager() -> None:
    tokens: list[str] = []

    def provider() -> str:
        tokens.append("dyn")
        return "dyn"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer dyn"
        return httpx.Response(200, json={"state": "open"})

    with GitHubWritebackClient(provider) as client:
        client._http.close()
        client._http = httpx.Client(
            base_url="https://api.github.com",
            transport=httpx.MockTransport(handler),
            event_hooks={"request": [client._inject_auth]},
        )
        assert client.get_pull_request("o", "r", 1)["state"] == "open"
    assert tokens


def test_split_repo_invalid() -> None:
    with pytest.raises(ValueError, match="invalid github_repo"):
        GitHubWritebackClient.split_repo("norepo")


def test_current_head_sha_and_empty_head() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                200, json={"state": "open", "head": {"sha": "abc123def"}}
            )
        return httpx.Response(200, json={"state": "open", "head": {}})

    with _client(handler) as client:
        assert client.current_head_sha("acme/demo", 1) == "abc123def"
        assert client.current_head_sha("acme/demo", 1) is None


def test_get_pull_file_patch_finds_and_paginates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page") or "1")
        if page == 1:
            return httpx.Response(
                200,
                json=[{"filename": "other.py", "patch": "x"}] + [{"filename": f"f{i}.py"} for i in range(99)],
            )
        return httpx.Response(
            200, json=[{"filename": "target.py", "patch": "@@ -1 +1 @@\n+hi"}]
        )

    with _client(handler) as client:
        assert client.get_pull_file_patch("acme/demo", 3, "target.py") == "@@ -1 +1 @@\n+hi"


def test_get_pull_file_patch_missing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"filename": "a.py", "patch": "p"}])

    with _client(handler) as client:
        assert client.get_pull_file_patch("acme/demo", 3, "missing.py") == ""


def test_create_pull_review_comment_variants() -> None:
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content.decode()))
        return httpx.Response(201, json={"id": 42})

    with _client(handler) as client:
        assert (
            client.create_pull_review_comment(
                "acme/demo",
                1,
                "body",
                commit_id="sha",
                path="a.py",
                line=10,
                start_line=8,
                side="left",
            )
            == 42
        )
        assert (
            client.create_pull_review_comment(
                "acme/demo",
                1,
                "reply",
                commit_id="sha",
                path="a.py",
                line=10,
                in_reply_to=99,
                side="NOPE",
            )
            == 42
        )
    assert payloads[0]["side"] == "LEFT"
    assert payloads[0]["start_line"] == 8
    assert payloads[1]["in_reply_to"] == 99
    assert "path" not in payloads[1]


def test_create_pull_review_comment_logs_422() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": "Validation Failed"})

    with _client(handler) as client:
        with pytest.raises(httpx.HTTPStatusError):
            client.create_pull_review_comment(
                "acme/demo", 1, "b", commit_id="s", path="a.py", line=1
            )


def test_delete_and_update_comments() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(f"{request.method}:{request.url.path}")
        if request.url.path.endswith("/999"):
            return httpx.Response(404)
        if request.method in {"DELETE", "PATCH"}:
            return httpx.Response(200, json={})
        return httpx.Response(500)

    with _client(handler) as client:
        client.delete_pull_review_comment("acme/demo", 1)
        client.delete_pull_review_comment("acme/demo", 999)
        client.delete_issue_comment(2)
        client.delete_issue_comment(999)
        client.update_issue_comment("acme/demo", 3, "new")
        client.update_pull_review_comment("acme/demo", 4, "rev")
        client.delete_issue_comment_in_repo("acme/demo", 5)
        client.delete_issue_comment_in_repo("acme/demo", 999)
    assert any(m.startswith("DELETE:") for m in methods)
    assert any(m.startswith("PATCH:") for m in methods)


def test_labels_and_check_run() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/labels"):
            return httpx.Response(
                200, json=[{"name": "ci-pipeline-running"}, {"name": ""}]
            )
        if request.method == "DELETE" and "/labels/" in request.url.path:
            if request.url.path.endswith("/missing"):
                return httpx.Response(404)
            return httpx.Response(200)
        if request.url.path.endswith("/check-runs"):
            body = json.loads(request.content.decode())
            assert body["conclusion"] == "success"
            return httpx.Response(201, json={"id": 77})
        return httpx.Response(500)

    with _client(handler) as client:
        assert client.add_labels("acme/demo", 1, []) == []
        assert client.add_labels("acme/demo", 1, ["ci-pipeline-running"]) == ["ci-pipeline-running"]
        client.remove_label("acme/demo", 1, "")
        client.remove_label("acme/demo", 1, "ci-pipeline-failed")
        client.remove_label("acme/demo", 1, "missing")
        assert (
            client.create_check_run(
                "acme/demo",
                name="bot2",
                head_sha="abc",
                status="completed",
                conclusion="success",
                output_title="ok",
                output_summary="done",
            )
            == 77
        )


def test_list_reviews_and_review_comments_for_review() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page") or "1")
        if "/reviews/" in request.url.path and request.url.path.endswith("/comments"):
            if page == 1:
                return httpx.Response(200, json=[{"id": 1}] * 100)
            return httpx.Response(200, json=[{"id": 2}])
        if request.url.path.endswith("/reviews"):
            if page == 1:
                return httpx.Response(200, json=[{"id": 10}] * 100)
            return httpx.Response(200, json=[{"id": 11}, "skip"])
        return httpx.Response(404)

    with _client(handler) as client:
        reviews = client.list_reviews("acme/demo", 9)
        assert [r["id"] for r in reviews] == [10] * 100 + [11]
        comments = client.list_review_comments_for_review("acme/demo", 9, 10)
        assert len(comments) == 101


def test_graphql_and_review_thread_helpers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        query = body.get("query") or ""
        if query == "ERR":
            return httpx.Response(200, json={"errors": [{"message": "boom"}]})
        if query == "BAD":
            return httpx.Response(200, json=["not-a-dict"])
        if query == "NODATA":
            return httpx.Response(200, json={"data": None})
        if "resolveReviewThread" in query or "unresolveReviewThread" in query:
            return httpx.Response(200, json={"data": {"ok": True}})
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "nodes": [
                                    "skip",
                                    {
                                        "id": "PRRT_1",
                                        "comments": {
                                            "nodes": [
                                                {"databaseId": "bad"},
                                                {"databaseId": 55},
                                            ]
                                        },
                                    },
                                    {
                                        "id": "PRRT_2",
                                        "comments": {"nodes": [{"databaseId": 99}]},
                                    },
                                ]
                            }
                        }
                    }
                }
            },
        )

    with _client(handler) as client:
        assert client.find_review_thread_id_for_comment("acme/demo", 1, 99) == "PRRT_2"
        assert client.find_review_thread_id_for_comment("acme/demo", 1, 404) is None
        client.set_review_thread_resolved("PRRT_2", resolved=True)
        client.set_review_thread_resolved("PRRT_2", resolved=False)
        with pytest.raises(RuntimeError, match="graphql errors"):
            client.graphql("ERR")
        with pytest.raises(RuntimeError, match="invalid response"):
            client.graphql("BAD")
        with pytest.raises(RuntimeError, match="missing data"):
            client.graphql("NODATA")


def test_list_all_comment_pages_and_empty_newest() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page") or "1")
        if "issues" in request.url.path:
            if page == 1:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[])
        if page == 1:
            return httpx.Response(200, json=[{"id": i} for i in range(1, 101)])
        return httpx.Response(200, json=[{"id": 101}])

    with _client(handler) as client:
        assert client.list_issue_comments("acme/demo", 1, newest_limit=5) == []
        all_items = client.list_review_comments("acme/demo", 1, newest_limit=0)
        assert len(all_items) == 101


def test_newest_via_last_pages_full_page_without_link() -> None:
    """Full first page with no Link header falls back to walking forward."""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page") or "1")
        if page == 1:
            return httpx.Response(200, json=[{"id": i} for i in range(1, 101)])
        return httpx.Response(200, json=[{"id": i} for i in range(101, 105)])

    with _client(handler) as client:
        got = client.list_issue_comments("acme/demo", 1, newest_limit=3)
        assert [item["id"] for item in got] == [102, 103, 104]
