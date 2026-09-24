import json
from pathlib import Path

from bot1_pr_mirror.models.events import parse_pull_request_event

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_opened_event() -> None:
    payload = json.loads((FIXTURES / "pull_request_opened.json").read_text())
    event = parse_pull_request_event(payload, delivery_id="d-1")
    assert event is not None
    assert event.action == "opened"
    assert event.github_pr == 123
    assert event.base_repo == "acme/demo"
    assert event.github_repo == "acme/demo"
    assert event.head_repo == "acme/demo"
    assert event.head_ref == "feature-x"
    assert event.head_sha.startswith("abc123")
    assert event.base_ref == "main"
    assert event.base_branch == "main"
    assert event.base_sha.startswith("111111")
    assert event.is_fork_pr is False
    assert event.github_user == "octocat"


def test_parse_fork_pr_event() -> None:
    payload = json.loads((FIXTURES / "pull_request_opened_fork.json").read_text())
    event = parse_pull_request_event(payload, delivery_id="d-fork")
    assert event is not None
    assert event.base_repo == "acme/demo"
    assert event.head_repo == "alice/demo"
    assert event.head_ref == "alice-feature"
    assert event.is_fork_pr is True
    assert event.github_user == "alice"


def test_ignores_unsupported_action() -> None:
    payload = {"action": "assigned", "pull_request": {}, "repository": {}}
    assert parse_pull_request_event(payload) is None


def test_accepts_label_actions() -> None:
    payload = json.loads((FIXTURES / "pull_request_opened.json").read_text())
    payload["action"] = "labeled"
    payload["pull_request"]["labels"] = [
        {"name": "area/ci"},
        {"name": "kind/bug"},
    ]
    event = parse_pull_request_event(payload)
    assert event is not None
    assert event.action == "labeled"
    assert event.labels == ("area/ci", "kind/bug")
