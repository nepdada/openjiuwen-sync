"""Tests for GitHub closing-issue discovery."""

from __future__ import annotations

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
