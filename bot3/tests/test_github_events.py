import pytest

from bot3_issue_sync.github_events import (
    GitHubCommentCreated,
    GitHubCommentDeleted,
    GitHubCommentEdited,
    GitHubIssueEdited,
    GitHubIssueLabeled,
    GitHubIssueOpened,
    GitHubIssueTyped,
    parse_github_webhook,
)


def _issue_payload(action: str, *, pull_request: dict | None = None) -> dict[str, object]:
    issue: dict[str, object] = {
        "number": 7,
        "title": "Widget is broken",
        "body": "Steps to reproduce",
        "html_url": "https://github.com/acme/widgets/issues/7",
        "state": "open",
        "labels": [{"name": "bug"}, {"name": "priority/major"}],
        "type": {"name": "Bug"},
    }
    if pull_request is not None:
        issue["pull_request"] = pull_request
    return {
        "action": action,
        "repository": {"full_name": "acme/widgets"},
        "issue": issue,
        "sender": {"login": "alice"},
    }


def _headers(delivery: str = "gh-delivery-1") -> dict[str, str]:
    return {
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": delivery,
    }


def test_parses_issue_opened() -> None:
    event = parse_github_webhook(
        "issues",
        _issue_payload("opened"),
        headers=_headers(),
    )

    assert isinstance(event, GitHubIssueOpened)
    assert event.github_repo == "acme/widgets"
    assert event.github_issue_number == 7
    assert event.title == "Widget is broken"
    assert event.body == "Steps to reproduce"
    assert event.html_url == "https://github.com/acme/widgets/issues/7"
    assert event.actor_login == "alice"
    assert event.delivery_id == "gh-delivery-1"
    assert event.labels == ("bug", "priority/major")
    assert event.issue_type == "Bug"
    assert event.state == "open"
    assert event.is_pull_request is False


def test_parses_issue_labeled_changed_name() -> None:
    payload = _issue_payload("labeled")
    payload["label"] = {"name": "documentation"}
    event = parse_github_webhook("issues", payload, headers=_headers())

    assert isinstance(event, GitHubIssueLabeled)
    assert event.changed_label == "documentation"
    assert event.removed is False


def test_parses_issue_unlabeled_changed_name() -> None:
    payload = _issue_payload("unlabeled")
    payload["label"] = {"name": "bug"}
    event = parse_github_webhook("issues", payload, headers=_headers())

    assert isinstance(event, GitHubIssueLabeled)
    assert event.changed_label == "bug"
    assert event.removed is True


def test_parses_issue_edited() -> None:
    event = parse_github_webhook(
        "issues",
        _issue_payload("edited"),
        headers={"X-GitHub-Delivery": "gh-delivery-2"},
    )

    assert isinstance(event, GitHubIssueEdited)
    assert event.github_issue_number == 7
    assert event.actor_login == "alice"
    assert event.delivery_id == "gh-delivery-2"


def test_parses_issue_comment_created() -> None:
    payload = _issue_payload("created")
    payload["comment"] = {
        "id": 9001,
        "body": "Looks like a regression",
        "html_url": "https://github.com/acme/widgets/issues/7#issuecomment-9001",
    }

    event = parse_github_webhook(
        "issue_comment",
        payload,
        headers={
            "X-GitHub-Event": "issue_comment",
            "X-GitHub-Delivery": "gh-delivery-3",
        },
    )

    assert isinstance(event, GitHubCommentCreated)
    assert event.github_repo == "acme/widgets"
    assert event.github_issue_number == 7
    assert event.github_comment_id == 9001
    assert event.comment_body == "Looks like a regression"
    assert event.comment_html_url.endswith("#issuecomment-9001")
    assert event.actor_login == "alice"
    assert event.delivery_id == "gh-delivery-3"
    assert event.is_pull_request is False


def test_parses_issue_comment_edited() -> None:
    payload = _issue_payload("edited")
    payload["comment"] = {
        "id": 9001,
        "body": "Updated diagnosis",
        "html_url": "https://github.com/acme/widgets/issues/7#issuecomment-9001",
    }

    event = parse_github_webhook("issue_comment", payload, headers=None)

    assert isinstance(event, GitHubCommentEdited)
    assert event.github_comment_id == 9001
    assert event.comment_body == "Updated diagnosis"


def test_parses_issue_comment_deleted() -> None:
    payload = _issue_payload("deleted")
    payload["comment"] = {
        "id": 9001,
        "body": "Gone",
        "html_url": "https://github.com/acme/widgets/issues/7#issuecomment-9001",
    }
    event = parse_github_webhook("issue_comment", payload, headers=_headers())
    assert isinstance(event, GitHubCommentDeleted)
    assert event.github_comment_id == 9001


def test_skips_pr_backed_issue() -> None:
    payload = _issue_payload("opened", pull_request={"url": "https://api.github.com/..."})

    assert parse_github_webhook("issues", payload, headers=_headers()) is None


def test_skips_pr_backed_issue_comment() -> None:
    payload = _issue_payload("created", pull_request={"url": "https://api.github.com/..."})
    payload["comment"] = {
        "id": 1,
        "body": "on a PR",
        "html_url": "https://github.com/acme/widgets/pull/7#issuecomment-1",
    }

    assert parse_github_webhook("issue_comment", payload, headers=None) is None


def test_parses_issue_typed() -> None:
    event = parse_github_webhook(
        "issues",
        _issue_payload("typed"),
        headers=_headers("gh-delivery-typed"),
    )
    assert isinstance(event, GitHubIssueTyped)
    assert event.issue_type == "Bug"
    assert event.delivery_id == "gh-delivery-typed"


def test_omitted_labels_field_is_none() -> None:
    """Missing ``issue.labels`` must not be treated as an explicit empty set."""
    payload = _issue_payload("typed")
    del payload["issue"]["labels"]  # type: ignore[index]
    event = parse_github_webhook("issues", payload, headers=_headers())
    assert isinstance(event, GitHubIssueTyped)
    assert event.labels is None


def test_parses_issue_untyped() -> None:
    payload = _issue_payload("untyped")
    payload["issue"] = {**payload["issue"], "type": None}  # type: ignore[index]
    event = parse_github_webhook("issues", payload, headers=_headers())
    assert isinstance(event, GitHubIssueTyped)
    assert event.issue_type is None


@pytest.mark.parametrize("action", ["deleted", "milestoned"])
def test_returns_none_for_unsupported_actions(action: str) -> None:
    assert parse_github_webhook("issues", _issue_payload(action), headers=None) is None
