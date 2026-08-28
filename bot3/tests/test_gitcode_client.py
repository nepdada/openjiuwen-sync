from __future__ import annotations

import json

import httpx
import pytest

from bot3_issue_sync.gitcode_client import GitCodeIssuesClient


def _client(handler: httpx.MockTransport) -> GitCodeIssuesClient:
    return GitCodeIssuesClient(
        "tok", transport=handler, retry_attempts=1
    )


def test_get_issue_sends_bearer() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization", "")
        seen["path"] = request.url.path
        return httpx.Response(200, json={"number": 7, "priority": 0})

    client = _client(httpx.MockTransport(handler))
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

    client = _client(httpx.MockTransport(handler))
    comments = client.list_issue_comments(
        "openJiuwen/test-sync", 7, per_page=2, max_pages=5
    )

    assert [c["id"] for c in comments] == [1, 2, 3]


def test_create_issue_posts_owner_path_and_repo_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer tok"
        assert request.url.path == "/api/v5/repos/openJiuwen/issues"
        assert json.loads(request.content) == {
            "repo": "test-sync",
            "title": "Mirror title",
            "body": "Mirror body",
        }
        return httpx.Response(201, json={"number": 12, "title": "Mirror title"})

    client = _client(httpx.MockTransport(handler))
    assert client.create_issue("openJiuwen/test-sync", "Mirror title", "Mirror body") == {
        "number": 12,
        "title": "Mirror title",
    }


def test_update_issue_maps_state_to_gitcode_state_event() -> None:
    """GitCode rejects state_event=closed/open; it requires close/reopen."""
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"number": 15, "state": "closed"})

    client = _client(httpx.MockTransport(handler))
    client.update_issue("openJiuwen/test-sync", 15, state="closed")
    client.update_issue("openJiuwen/test-sync", 15, state="open")

    assert bodies[0]["state_event"] == "close"
    assert bodies[0]["state"] == "close"
    assert bodies[1]["state_event"] == "reopen"
    assert bodies[1]["state"] == "reopen"


def test_list_issue_types_includes_unused_catalog_types() -> None:
    """Types configured on the project but never used on an issue must still resolve."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/issue_types"):
            return httpx.Response(
                200,
                json=[
                    {"id": 1, "title": "Experience-Feedback"},
                    {"id": 2, "title": "Feature"},
                    {"id": 3, "title": "Bug-Report"},
                ],
            )
        if request.method == "GET" and request.url.path.endswith("/issues"):
            # Every mirrored issue still has the default type only.
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 14,
                        "issue_type_detail": {
                            "id": 1,
                            "title": "Experience-Feedback",
                        },
                    }
                ],
            )
        if request.method == "GET" and request.url.path.endswith("/issues/7"):
            return httpx.Response(
                200,
                json={
                    "id": 90007,
                    "number": 7,
                    "title": "Mirror",
                    "issue_type": "Feature",
                    "issue_type_detail": {"id": 2, "title": "Feature"},
                },
            )
        if request.method == "PATCH":
            return httpx.Response(
                200,
                json={
                    "id": 90007,
                    "number": 7,
                    "issue_type": "Feature",
                    "issue_type_detail": {"id": 2, "title": "Feature"},
                },
            )
        return httpx.Response(200, json={"number": 7})

    client = _client(httpx.MockTransport(handler))
    titles = [title for _, title in client.list_issue_types("openJiuwen/test-sync")]
    assert "Feature" in titles
    assert "Bug-Report" in titles
    assert client.resolve_issue_category_id("openJiuwen/test-sync", "Feature") == 2


def test_update_issue_category_uses_web_api_change_type() -> None:
    calls: list[tuple[str, str, object]] = []
    current_type = {"title": "Experience-Feedback", "id": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal current_type
        body: object = None
        if request.content:
            ctype = request.headers.get("content-type", "")
            if "application/json" in ctype:
                body = json.loads(request.content)
            else:
                body = request.content.decode()
        calls.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path.endswith("/issues"):
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 1,
                        "issue_type_detail": {"id": 11, "title": "Bug-Report"},
                    }
                ],
            )
        if request.method == "GET" and "/issues/7" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": 90007,
                    "number": 7,
                    "title": "Keep me",
                    "issue_type": current_type["title"],
                    "issue_type_detail": dict(current_type),
                    "repository": {"id": 9984653},
                },
            )
        if request.method == "PUT" and "change_type" in request.url.path:
            assert request.headers.get("Authorization") == "Bearer web-jwt"
            assert body == {"new_type_name": "Bug-Report"}
            assert "9984653" in request.url.path
            current_type = {"title": "Bug-Report", "id": 11}
            return httpx.Response(200, json={"action": "same"})
        return httpx.Response(200, json={"number": 7})

    client = GitCodeIssuesClient(
        "tok", web_token="web-jwt", transport=httpx.MockTransport(handler), retry_attempts=1
    )
    assert client.update_issue_category_priority(
        "openJiuwen/test-sync", 7, issue_category="Bug-Report"
    )["issue_type"] == "Bug-Report"
    assert any("change_type" in path for _, path, _ in calls)


def test_update_issue_category_skips_when_already_target_type() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "GET" and request.url.path.endswith("/issues"):
            return httpx.Response(
                200,
                json=[{"issue_type_detail": {"id": 11, "title": "Documentation"}}],
            )
        if request.method == "GET" and "/issues/18" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "number": 18,
                    "issue_type": "Documentation",
                    "issue_type_detail": {"id": 11, "title": "Documentation"},
                    "repository": {"id": 9984653},
                },
            )
        if request.method == "PUT" and "change_type" in request.url.path:
            return httpx.Response(
                400, json={"error_message": "修改类型不能修改自身"}
            )
        return httpx.Response(200, json={})

    client = GitCodeIssuesClient(
        "tok",
        web_token="web-jwt",
        transport=httpx.MockTransport(handler),
        retry_attempts=1,
    )
    assert client.update_issue_category_priority(
        "openJiuwen/test-sync", 18, issue_category="Documentation"
    )["issue_type"] == "Documentation"
    assert not any("change_type" in c for c in calls)


def test_update_issue_category_refreshes_web_jwt_on_401() -> None:
    calls: list[str] = []
    current_type = {"title": "Experience-Feedback", "id": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal current_type
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/token/refresh"):
            return httpx.Response(
                200, json={"access_token": "new-jwt", "refresh_token": "new-refresh"}
            )
        if request.method == "GET" and request.url.path.endswith("/issues"):
            return httpx.Response(
                200,
                json=[{"issue_type_detail": {"id": 2, "title": "Feature"}}],
            )
        if request.method == "GET" and "/issues/7" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "number": 7,
                    "issue_type": current_type["title"],
                    "issue_type_detail": dict(current_type),
                    "repository": {"id": 11},
                },
            )
        if request.method == "PUT" and "change_type" in request.url.path:
            auth = request.headers.get("Authorization", "")
            if auth == "Bearer stale-jwt":
                return httpx.Response(401, json={"error_message": "Unauthorized"})
            assert auth == "Bearer new-jwt"
            current_type = {"title": "Feature", "id": 2}
            return httpx.Response(200, json={"action": "ok"})
        return httpx.Response(200, json={})

    client = GitCodeIssuesClient(
        "tok",
        web_token="stale-jwt",
        web_refresh_token="refresh-me",
        transport=httpx.MockTransport(handler),
        retry_attempts=1,
    )
    assert client.update_issue_category_priority(
        "openJiuwen/test-sync", 7, issue_category="Feature"
    )["issue_type"] == "Feature"
    assert any(c.endswith("/token/refresh") for c in calls)
    assert client._web_token == "new-jwt"


def test_update_issue_category_raises_when_type_missing() -> None:
    """Catalog miss + failed write-by-name still surfaces LookupError."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/issues"):
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 1,
                        "issue_type_detail": {
                            "id": 10,
                            "title": "Experience-Feedback",
                        },
                    }
                ],
            )
        if request.method == "GET" and "/issues/7" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": 90007,
                    "number": 7,
                    "issue_type": "Experience-Feedback",
                    "issue_type_detail": {
                        "id": 10,
                        "title": "Experience-Feedback",
                    },
                    "repository": {"id": 9984653},
                },
            )
        if request.method == "PUT" and "change_type" in request.url.path:
            return httpx.Response(400, json={"message": "type not found"})
        return httpx.Response(404, json={"message": "no"})

    client = GitCodeIssuesClient(
        "tok", web_token="web-jwt", transport=httpx.MockTransport(handler), retry_attempts=1
    )
    try:
        client.update_issue_category_priority(
            "openJiuwen/test-sync", 7, issue_category="Feature"
        )
        assert False, "expected LookupError"
    except LookupError as exc:
        assert "Feature" in str(exc)
        assert "Experience-Feedback" in str(exc)
        assert "write-by-name failed" in str(exc)


def test_update_issue_category_write_by_name_when_catalog_incomplete() -> None:
    """UI may expose a type that OpenAPI catalogs omit — still PUT by name."""
    calls: list[tuple[str, str, object]] = []
    current_type = {"title": "Experience-Feedback", "id": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal current_type
        body: object = None
        if request.content:
            ctype = request.headers.get("content-type", "")
            if "application/json" in ctype:
                body = json.loads(request.content)
        calls.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path.endswith("/issues"):
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 1,
                        "issue_type_detail": {
                            "id": 1,
                            "title": "Experience-Feedback",
                        },
                    }
                ],
            )
        if request.method == "GET" and "/issues/89" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": 90089,
                    "number": 89,
                    "issue_type": current_type["title"],
                    "issue_type_detail": dict(current_type),
                    "repository": {"id": 9984653},
                },
            )
        if request.method == "PUT" and "change_type" in request.url.path:
            assert body == {"new_type_name": "Competition-Feedback"}
            current_type = {"title": "Competition-Feedback", "id": 99}
            return httpx.Response(200, json={"action": "ok"})
        return httpx.Response(404, json={"message": "no catalog"})

    client = GitCodeIssuesClient(
        "tok", web_token="web-jwt", transport=httpx.MockTransport(handler), retry_attempts=1
    )
    out = client.update_issue_category_priority(
        "openJiuwen/test-sync", 89, issue_category="Competition-Feedback"
    )
    assert out["issue_type"] == "Competition-Feedback"
    assert any("change_type" in path for _, path, _ in calls)


def test_normalize_type_key_matches_github_and_gitcode_titles() -> None:
    from bot3_issue_sync.gitcode_client import _normalize_type_key

    assert _normalize_type_key("Bug-Report") == _normalize_type_key("bug_report")
    assert _normalize_type_key("Bug Report") == _normalize_type_key("bugreport")
    assert _normalize_type_key("Experience-Feedback") == _normalize_type_key(
        "Experience Feedback"
    )


def test_update_issue_sends_labels_via_put_and_web_type() -> None:
    calls: list[tuple[str, str]] = []
    priority_bodies: list[object] = []
    current_type = {"title": "Experience-Feedback", "id": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal current_type
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path.endswith("/issues"):
            return httpx.Response(
                200,
                json=[{"issue_type_detail": {"id": 11, "title": "Bug"}}],
            )
        if request.method == "GET" and "/issues/7" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": 90007,
                    "number": 7,
                    "title": "Updated",
                    "issue_type": current_type["title"],
                    "issue_type_detail": dict(current_type),
                    "repository": {"id": 9984653},
                },
            )
        if request.method == "PUT" and "change_type" in request.url.path:
            current_type = {"title": "Bug", "id": 11}
            return httpx.Response(200, content=b"")
        if request.method == "PUT" and "change_priority" in request.url.path:
            priority_bodies.append(json.loads(request.content))
            return httpx.Response(200, content=b"")
        if request.method == "PUT":
            return httpx.Response(200, content=b"")
        return httpx.Response(200, json={"number": 7})

    client = GitCodeIssuesClient(
        "tok",
        web_token="web-jwt",
        transport=httpx.MockTransport(handler),
        retry_attempts=1,
    )
    assert client.update_issue(
        "openJiuwen/test-sync",
        7,
        title="Updated",
        labels=["api", "bug"],
        priority="一般",
        issue_type="Bug",
    )["number"] == 7
    assert ("PUT", "/api/v5/repos/openJiuwen/test-sync/issues/7/labels") in calls
    assert any(method == "PATCH" for method, _ in calls)
    assert any("change_type" in path for _, path in calls)
    assert priority_bodies == [{"priority": "一般"}]


def test_replace_issue_labels_accepts_empty_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        return httpx.Response(200, content=b"")

    client = _client(httpx.MockTransport(handler))
    assert client.replace_issue_labels("openJiuwen/test-sync", 7, ["feat"]) == []


def test_replace_issue_labels_puts_json_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == (
            "/api/v5/repos/openJiuwen/test-sync/issues/7/labels"
        )
        assert json.loads(request.content) == ["feat", "bug"]
        return httpx.Response(200, json=[{"name": "feat"}, {"name": "bug"}])

    client = _client(httpx.MockTransport(handler))
    assert client.replace_issue_labels("openJiuwen/test-sync", 7, ["feat", "bug"]) == [
        {"name": "feat"},
        {"name": "bug"},
    ]


def test_add_issue_labels_posts_json_array_without_replacing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == (
            "/api/v5/repos/openJiuwen/test-sync/issues/7/labels"
        )
        assert json.loads(request.content) == ["feat", "bug"]
        return httpx.Response(200, json=[{"name": "feat"}, {"name": "bug"}])

    client = _client(httpx.MockTransport(handler))
    assert client.add_issue_labels("openJiuwen/test-sync", 7, ["feat", "bug"]) == [
        {"name": "feat"},
        {"name": "bug"},
    ]


def test_add_issue_labels_skips_empty_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected {request.method} {request.url.path}")

    client = _client(httpx.MockTransport(handler))
    assert client.add_issue_labels("openJiuwen/test-sync", 7, []) == []


def test_remove_issue_label_deletes_encoded_name() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.raw_path == (
            b"/api/v5/repos/openJiuwen/test-sync/issues/7/labels/sig%2Fsig-agent-core"
        )
        return httpx.Response(204, content=b"")

    client = _client(httpx.MockTransport(handler))
    client.remove_issue_label("openJiuwen/test-sync", 7, "sig/sig-agent-core")


def test_remove_issue_label_treats_404_as_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "not found"})

    client = _client(httpx.MockTransport(handler))
    client.remove_issue_label("openJiuwen/test-sync", 7, "bug")


def test_update_issue_labels_only_skips_empty_patch() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, content=b"")

    client = _client(httpx.MockTransport(handler))
    assert client.update_issue("openJiuwen/test-sync", 7, labels=["bug"]) == {}
    assert calls == ["PUT /api/v5/repos/openJiuwen/test-sync/issues/7/labels"]


def test_create_issue_comment_posts_expected_path() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == (
            "/api/v5/repos/openJiuwen/test-sync/issues/7/comments"
        )
        assert json.loads(request.content) == {"body": "hello"}
        return httpx.Response(201, json={"id": 99, "body": "hello"})

    client = _client(httpx.MockTransport(handler))
    assert client.create_issue_comment("openJiuwen/test-sync", 7, "hello") == {
        "id": 99,
        "body": "hello",
    }


def test_update_issue_comment_patches_comment_path() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == (
            "/api/v5/repos/openJiuwen/test-sync/issues/comments/55"
        )
        assert json.loads(request.content) == {"body": "edited"}
        return httpx.Response(200, json={"id": 55, "body": "edited"})

    client = _client(httpx.MockTransport(handler))
    assert client.update_issue_comment("openJiuwen/test-sync", 55, "edited") == {
        "id": 55,
        "body": "edited",
    }


def test_ensure_label_returns_true_on_create_and_conflict() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if len(calls) == 1:
            assert json.loads(request.content) == {
                "name": "api",
                "color": "#428BCA",
            }
            return httpx.Response(201, json={"name": "api"})
        if len(calls) == 2:
            return httpx.Response(422, json={"message": "already exists"})
        return httpx.Response(409, json={"message": "conflict"})

    client = _client(httpx.MockTransport(handler))
    assert client.ensure_label("openJiuwen/test-sync", "api") is True
    assert client.ensure_label("openJiuwen/test-sync", "api") is True
    assert client.ensure_label("openJiuwen/test-sync", "api") is True
    assert calls == [
        "/api/v5/repos/openJiuwen/test-sync/labels",
        "/api/v5/repos/openJiuwen/test-sync/labels",
        "/api/v5/repos/openJiuwen/test-sync/labels",
    ]


def test_ensure_label_returns_false_on_hard_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    client = _client(httpx.MockTransport(handler))
    assert client.ensure_label("openJiuwen/test-sync", "api") is False


_WRAPPED_429_BODY = {
    "error_code": 429,
    "error_code_name": "FAIL",
    "error_message": (
        "429 The number of times the user invokes this API is too large. "
        "Threshold: 4K times per user per hour."
    ),
}


def _status_error(status: int, payload: dict) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.gitcode.com/api/v5/repos/openJiuwen/issues")
    response = httpx.Response(status, json=payload, request=request)
    return httpx.HTTPStatusError(
        f"{status} body={json.dumps(payload)!r}",
        request=request,
        response=response,
    )


def test_wrapped_http_500_429_is_rate_limited() -> None:
    from bot3_issue_sync.gitcode_client import (
        _is_transient_gitcode_error,
        is_gitcode_rate_limited,
    )

    wrapped = _status_error(500, _WRAPPED_429_BODY)
    assert is_gitcode_rate_limited(wrapped) is True
    assert _is_transient_gitcode_error(wrapped) is False

    real_429 = _status_error(429, _WRAPPED_429_BODY)
    assert is_gitcode_rate_limited(real_429) is True
    assert _is_transient_gitcode_error(real_429) is False

    server_error = _status_error(500, {"error_message": "internal"})
    assert is_gitcode_rate_limited(server_error) is False
    assert _is_transient_gitcode_error(server_error) is True


def test_list_issue_types_does_not_cache_empty_catalog_on_quota() -> None:
    """A quota window must not poison the process-lifetime type cache."""
    quota = {"on": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if quota["on"]:
            return httpx.Response(500, json=_WRAPPED_429_BODY)
        if request.url.path.endswith("/issue_types"):
            return httpx.Response(200, json=[{"id": 2, "title": "Feature"}])
        return httpx.Response(200, json=[])

    client = _client(httpx.MockTransport(handler))
    assert client.list_issue_types("openJiuwen/test-sync") == []

    quota["on"] = False
    titles = [title for _, title in client.list_issue_types("openJiuwen/test-sync")]
    assert titles == ["Feature"]


def test_github_http_429_is_not_gitcode_rate_limited() -> None:
    from bot3_issue_sync.gitcode_client import is_gitcode_rate_limited

    request = httpx.Request("GET", "https://api.github.com/repos/gh/repo/issues/1")
    response = httpx.Response(429, json={"message": "API rate limit exceeded"}, request=request)
    github_429 = httpx.HTTPStatusError("429", request=request, response=response)
    assert is_gitcode_rate_limited(github_429) is False

    # GitHub wording must not trip the GitCode text fallbacks either.
    wordy = httpx.Response(
        429,
        json={"message": "429 too many requests, please slow down"},
        request=request,
    )
    assert (
        is_gitcode_rate_limited(
            httpx.HTTPStatusError("429", request=request, response=wordy)
        )
        is False
    )


def test_create_issue_does_not_inner_retry_wrapped_429() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(500, json=_WRAPPED_429_BODY)

    client = GitCodeIssuesClient("tok", transport=httpx.MockTransport(handler), retry_attempts=3)
    try:
        client.create_issue("openJiuwen/test-sync", "t", "b")
    except httpx.HTTPStatusError:
        pass
    else:
        raise AssertionError("expected HTTPStatusError")
    assert calls["n"] == 1


def test_create_issue_does_not_retry_plain_500() -> None:
    """GitCode may have created the issue before answering 500.

    Replaying a non-idempotent POST is how one GitHub issue turned into a
    pile of GitCode mirrors (agent-core#809).
    """
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(500, json={"message": "internal error"})

    client = GitCodeIssuesClient("tok", transport=httpx.MockTransport(handler), retry_attempts=3)
    with pytest.raises(httpx.HTTPStatusError):
        client.create_issue("openJiuwen/test-sync", "t", "b")
    assert calls["n"] == 1


def test_create_issue_comment_does_not_retry_read_timeout() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out", request=request)

    client = GitCodeIssuesClient("tok", transport=httpx.MockTransport(handler), retry_attempts=3)
    with pytest.raises(httpx.ReadTimeout):
        client.create_issue_comment("openJiuwen/test-sync", 7, "body")
    assert calls["n"] == 1


def test_create_issue_still_retries_connect_error() -> None:
    """A connection that never opened cannot have created anything."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(201, json={"number": 12})

    client = GitCodeIssuesClient("tok", transport=httpx.MockTransport(handler), retry_attempts=3)
    assert client.create_issue("openJiuwen/test-sync", "t", "b") == {"number": 12}
    assert calls["n"] == 2


def test_get_issue_still_retries_500() -> None:
    """Idempotent reads keep the old transient retry behaviour."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(500, json={"message": "internal error"})
        return httpx.Response(200, json={"number": 7})

    client = GitCodeIssuesClient("tok", transport=httpx.MockTransport(handler), retry_attempts=3)
    assert client.get_issue("openJiuwen/test-sync", 7) == {"number": 7}
    assert calls["n"] == 3


def test_list_issues_paginates_with_state_all() -> None:
    pages = {"1": [{"number": 3}, {"number": 2}], "2": [{"number": 1}]}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get("state", ""))
        assert request.url.path == "/api/v5/repos/openJiuwen/test-sync/issues"
        page = request.url.params.get("page", "1")
        return httpx.Response(200, json=pages.get(page, []))

    client = _client(httpx.MockTransport(handler))
    issues = client.list_issues("openJiuwen/test-sync", per_page=2, max_pages=5)

    assert [item["number"] for item in issues] == [3, 2, 1]
    assert seen == ["all", "all"]
