"""Tests for GitHub closing-issue discovery and body write path."""

from __future__ import annotations

import json

import httpx

from bot1_pr_mirror.github_client import GitHubPRClient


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

    assert client.list_closing_issue_numbers("o", "r", 512, pr_body="Fixes #999") == [715, 10]


def test_list_closing_issue_numbers_falls_back_to_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    transport = httpx.MockTransport(handler)
    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(base_url="https://api.github.com", transport=transport)

    assert client.list_closing_issue_numbers(
        "o", "r", 512, pr_body="Closes #42\nResolves #7"
    ) == [42, 7]


def test_ensure_closing_issue_links_patches_labeled_fixes_lines() -> None:
    bodies = {
        "get": "meta only\n",
        "patched": None,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/repos/o/r/pulls/12":
            return httpx.Response(200, json={"body": bodies["get"]})
        if request.method == "PATCH" and request.url.path == "/repos/o/r/pulls/12":
            data = json.loads(request.content.decode())
            bodies["patched"] = data["body"]
            return httpx.Response(200, json={"body": data["body"]})
        raise AssertionError(f"unexpected {request.method} {request.url.path}")

    transport = httpx.MockTransport(handler)
    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(base_url="https://api.github.com", transport=transport)

    linked = client.ensure_closing_issue_links("o", "r", 12, [20, 20, 19])
    assert linked == [20, 19]
    assert bodies["patched"] is not None
    assert "Related issue: Fixes #20" in bodies["patched"]
    assert "Related issue: Fixes #19" in bodies["patched"]


def test_ensure_closing_issue_links_removes_unwanted_managed_lines() -> None:
    current = (
        "meta\n\n"
        "Related issue: Fixes #20\n"
        "Related issue: Fixes #19\n"
        "Fixes #18\n"
    )
    patched: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"body": current})
        if request.method == "PATCH":
            data = json.loads(request.content.decode())
            patched["body"] = data["body"]
            return httpx.Response(200, json=data)
        raise AssertionError(request.url.path)

    transport = httpx.MockTransport(handler)
    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(base_url="https://api.github.com", transport=transport)

    linked = client.ensure_closing_issue_links("o", "r", 12, [19])
    assert linked == [19]
    assert "Related issue: Fixes #20" not in patched["body"]
    assert "Related issue: Fixes #19" in patched["body"]
    assert "Fixes #18" in patched["body"]


def test_ensure_closing_issue_links_skips_patch_when_already_linked() -> None:
    current = "Related issue: Fixes #20\n"
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"body": current})
        raise AssertionError("PATCH should not be called")

    transport = httpx.MockTransport(handler)
    client = GitHubPRClient.__new__(GitHubPRClient)
    client._http = httpx.Client(base_url="https://api.github.com", transport=transport)

    assert client.ensure_closing_issue_links("o", "r", 12, [20]) == [20]
    assert calls == ["GET"]
