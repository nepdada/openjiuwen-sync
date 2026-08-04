"""Additional GitHubReleaseClient unit tests (mocked HTTP)."""

from __future__ import annotations

import httpx

from bot5_release_sync.github_client import GitHubReleaseClient


def _client(handler) -> GitHubReleaseClient:
    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://api.github.com")
    return GitHubReleaseClient("tok", http_client=http)


def test_list_releases_paginates() -> None:
    pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page") or "1")
        pages.append(page)
        if page == 1:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "tag_name": "v1",
                        "name": "v1",
                        "body": "",
                        "prerelease": False,
                        "draft": False,
                        "assets": [],
                    }
                ]
                * 2,
            )
        return httpx.Response(200, json=[])

    with _client(handler) as client:
        releases = client.list_releases("o", "r", page_size=2)
    assert [r.tag_name for r in releases] == ["v1", "v1"]
    assert pages == [1, 2]


def test_get_tag_commit_sha_variants() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        tag = str(request.url).rsplit("/", 1)[-1]
        if tag == "missing":
            return httpx.Response(404)
        if tag == "nocommit":
            return httpx.Response(422, json={"message": "No commit found for SHA"})
        if tag == "ok":
            return httpx.Response(200, json={"sha": "abc123"})
        return httpx.Response(500, json={"message": "fail"})

    with _client(handler) as client:
        assert client.get_tag_commit_sha("o", "r", "missing") is None
        assert client.get_tag_commit_sha("o", "r", "nocommit") is None
        assert client.get_tag_commit_sha("o", "r", "ok") == "abc123"


def test_commit_exists() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        sha = str(request.url).rsplit("/", 1)[-1]
        if sha == "dead":
            return httpx.Response(404)
        return httpx.Response(200, json={"sha": sha})

    with _client(handler) as client:
        assert client.commit_exists("o", "r", "") is False
        assert client.commit_exists("o", "r", "dead") is False
        assert client.commit_exists("o", "r", "alive") is True


def test_create_and_update_release() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                201,
                json={
                    "id": 11,
                    "tag_name": "v2",
                    "name": "n",
                    "body": "b",
                    "prerelease": True,
                    "draft": False,
                    "assets": [],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": 11,
                "tag_name": "v2",
                "name": "n2",
                "body": "b2",
                "prerelease": False,
                "draft": False,
                "assets": [],
            },
        )

    with _client(handler) as client:
        created = client.create_release(
            "o",
            "r",
            tag_name="v2",
            name="n",
            body="b",
            target_commitish="main",
            prerelease=True,
        )
        assert created.id == 11
        updated = client.update_release(
            "o", "r", 11, name="n2", body="b2", prerelease=False
        )
        assert updated.name == "n2"
