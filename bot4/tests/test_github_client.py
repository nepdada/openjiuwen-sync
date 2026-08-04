"""GitHubSyncClient unit tests with MockTransport."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from bot4_pr_sync.github_client import GitHubSyncClient


def _client(handler) -> GitHubSyncClient:
    client = GitHubSyncClient("static-tok", timeout=5.0)
    client._http.close()
    client._http = httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="https://api.github.com",
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        event_hooks={"request": [client._inject_auth]},
    )
    return client


def test_context_manager_and_token_provider() -> None:
    calls: list[str] = []

    def provider() -> str:
        calls.append("x")
        return "prov"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer prov"
        return httpx.Response(200, json={"ok": True})

    with _client(handler) as client:
        client._token_provider = provider
        client.get_repo("o/r")
    assert calls == ["x"]


def test_split_repo_and_http_error_detail() -> None:
    assert GitHubSyncClient.split_repo("o/r") == ("o", "r")
    with pytest.raises(ValueError, match="invalid"):
        GitHubSyncClient.split_repo("norepo")

    req = httpx.Request("GET", "https://api.github.com/x")
    exc = httpx.HTTPStatusError(
        "fail",
        request=req,
        response=httpx.Response(422, request=req, json={"message": "bad", "errors": ["e1"]}),
    )
    assert "errors=" in GitHubSyncClient.http_error_detail(exc)

    exc2 = httpx.HTTPStatusError(
        "fail",
        request=req,
        response=httpx.Response(500, request=req, text="plain"),
    )
    assert "plain" in GitHubSyncClient.http_error_detail(exc2)

    exc3 = httpx.HTTPStatusError("fail", request=req, response=None)  # type: ignore[arg-type]
    # response=None is unusual; construct via object without response attr path
    class _NoResp(httpx.HTTPStatusError):
        def __init__(self) -> None:
            Exception.__init__(self, "noresp")
            self.response = None  # type: ignore[assignment]

    assert "noresp" in GitHubSyncClient.http_error_detail(_NoResp())


def test_repo_helpers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/missing"):
            return httpx.Response(404)
        if path.endswith("/noparent"):
            return httpx.Response(
                200,
                json={"owner": {"login": "o"}, "parent": {}},
            )
        if path.endswith("/nologin"):
            return httpx.Response(200, json={"owner": {}})
        return httpx.Response(
            200,
            json={
                "owner": {"login": "Owner"},
                "parent": {"full_name": "up/stream"},
            },
        )

    with _client(handler) as client:
        assert client.repo_exists("o/r") is True
        assert client.repo_exists("o/missing") is False
        assert client.repo_owner_login("o/r") == "Owner"
        assert client.repo_parent_full_name("o/r") == "up/stream"
        assert client.repo_parent_full_name("o/noparent") == ""
        with pytest.raises(ValueError, match="owner login"):
            client.repo_owner_login("o/nologin")


def test_create_fork_and_branch_sha() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/forks"):
            return httpx.Response(202, json={"full_name": "fork/r"})
        if "/branches/" in request.url.path:
            branch = request.url.path.rsplit("/", 1)[-1]
            if branch == "gone":
                return httpx.Response(404)
            if branch == "empty":
                return httpx.Response(200, json={"commit": {}})
            return httpx.Response(
                200,
                json={"commit": {"sha": "abc123def4567890abcdef1234567890abcdef12"}},
            )
        return httpx.Response(500)

    with _client(handler) as client:
        assert client.create_fork("up/r", organization="org", name="n")["full_name"] == "fork/r"
        assert (
            client.get_branch_sha("o/r", "main")
            == "abc123def4567890abcdef1234567890abcdef12"
        )
        assert client.get_branch_sha("o/r", "gone") is None
        assert client.get_branch_sha("o/r", "empty") is None


def test_wait_for_branch_sha() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 2:
            return httpx.Response(
                200,
                json={"commit": {"sha": "0000000000000000000000000000000000000000"}},
            )
        return httpx.Response(
            200,
            json={"commit": {"sha": "abc123def4567890abcdef1234567890abcdef12"}},
        )

    with _client(handler) as client, patch("bot4_pr_sync.github_client.time.sleep"):
        assert (
            client.wait_for_branch_sha(
                "o/r",
                "main",
                "abc123def4567890abcdef1234567890abcdef12",
                attempts=3,
                delay_seconds=0,
            )
            is True
        )
        assert (
            client.wait_for_branch_sha(
                "o/r",
                "main",
                "ffffffffffffffffffffffffffffffffffffffff",
                attempts=1,
                delay_seconds=0,
            )
            is False
        )


def test_pull_request_crud() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/pulls"):
            head = request.url.params.get("head")
            if head == "empty":
                return httpx.Response(200, json=[])
            if head == "nonumber":
                return httpx.Response(200, json=[{"title": "x"}])
            return httpx.Response(200, json=[{"number": 7}])
        if request.method == "GET" and "/pulls/" in path:
            return httpx.Response(200, json={"number": 7, "state": "Open", "body": "b"})
        if request.method == "POST" and path.endswith("/pulls"):
            import json

            body = json.loads(request.content)
            if body.get("title") == "dup":
                return httpx.Response(
                    422,
                    json={"message": "Validation Failed", "errors": ["already"]},
                )
            return httpx.Response(201, json={"number": 42})
        if request.method == "PATCH":
            return httpx.Response(200, json={})
        return httpx.Response(500)

    with _client(handler) as client:
        assert client.find_pull_request_by_head("o/r", "owner:branch") == 7
        assert client.find_pull_request_by_head("o/r", "empty") is None
        assert client.find_pull_request_by_head("o/r", "nonumber") is None
        assert client.get_pr_state("o/r", 7) == "open"
        assert client.create_pull_request(
            "o/r", title="t", body="b", head="h", base="main"
        ) == 42
        with pytest.raises(httpx.HTTPStatusError) as ei:
            client.create_pull_request("o/r", title="dup", body="b", head="h", base="main")
        assert "Validation Failed" in str(ei.value)
        client.update_pull_request("o/r", 7)  # no-op empty payload
        client.update_pull_request("o/r", 7, title="n", body="bb", state="open")
        client.close_pull_request("o/r", 7)


def test_delete_branch_and_labels() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "DELETE":
            branch = path.rsplit("/", 1)[-1]
            if branch == "ok":
                return httpx.Response(204)
            if branch == "missing":
                return httpx.Response(404)
            if branch == "gone-ref":
                return httpx.Response(
                    422, json={"message": "Reference does not exist"}
                )
            if branch == "bad-json":
                return httpx.Response(422, text="not-json")
            return httpx.Response(422, json={"message": "Cannot delete default"})
        if request.method == "POST" and path.endswith("/labels"):
            return httpx.Response(200, json=[{"name": "a"}, {"name": "b"}, {}])
        if request.method == "GET" and path.endswith("/labels"):
            if "bad" in path:
                return httpx.Response(200, json={"not": "list"})
            return httpx.Response(200, json=[{"name": "x"}, {"name": ""}])
        return httpx.Response(500)

    with _client(handler) as client:
        assert client.delete_branch("o/r", "ok") is True
        assert client.delete_branch("o/r", "missing") is True
        assert client.delete_branch("o/r", "gone-ref") is True
        with pytest.raises(httpx.HTTPStatusError):
            client.delete_branch("o/r", "bad-json")
        with pytest.raises(httpx.HTTPStatusError):
            client.delete_branch("o/r", "blocked")
        assert client.add_labels("o/r", 1, []) == []
        assert client.add_labels("o/r", 1, ["a", "b"]) == ["a", "b"]
        assert client.list_issue_labels("o/r", 1) == ["x"]
        # force non-list path via repo name that still hits labels endpoint
        assert client.list_issue_labels("o/bad", 1) == []


def test_closing_issues_graphql() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        num = body["variables"]["number"]
        if num == 1:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "closingIssuesReferences": {
                                    "nodes": [
                                        {"number": 10},
                                        {"number": 10},
                                        {"number": "x"},
                                        "skip",
                                        {"number": 11},
                                    ]
                                }
                            }
                        }
                    }
                },
            )
        if num == 2:
            return httpx.Response(200, json={"errors": [{"message": "x"}]})
        if num == 3:
            return httpx.Response(200, json={"data": {}})
        if num == 4:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "closingIssuesReferences": {"nodes": "bad"}
                            }
                        }
                    }
                },
            )
        return httpx.Response(500, json={"message": "boom"})

    with _client(handler) as client:
        assert client.fetch_closing_issue_numbers_graphql("o/r", 1) == [10, 11]
        assert client.fetch_closing_issue_numbers_graphql("o/r", 2) is None
        assert client.fetch_closing_issue_numbers_graphql("o/r", 3) is None
        assert client.fetch_closing_issue_numbers_graphql("o/r", 4) is None
        assert client.fetch_closing_issue_numbers_graphql("o/r", 5) is None
