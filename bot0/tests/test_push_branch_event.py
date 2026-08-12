"""Tests for GitCode Push Hook branch create/delete parsing."""

from __future__ import annotations

import json
from pathlib import Path

from bot0_gitcode_sync.models.events import BranchPushEvent, parse_push_branch_event
from bot0_gitcode_sync.webhook import parse_webhook_request


FIXTURES = Path(__file__).parent / "fixtures"
ZERO = "0" * 40


def test_parse_push_branch_create() -> None:
    payload = json.loads((FIXTURES / "push_branch_create.json").read_text(encoding="utf-8"))
    event = parse_push_branch_event(payload, delivery_id="c34e71ed-4a8a-4166-8b8c-f7c3ee973820")
    assert event is not None
    assert isinstance(event, BranchPushEvent)
    assert event.action == "create"
    assert event.gitcode_owner == "openJiuwen"
    assert event.gitcode_repo == "test-sync"
    assert event.branch == "test-branch"
    assert event.commit_sha == "1832867dfe4093b3550d8b3a2983e62ef28970b9"
    # No tip SHA in key — recreate after delete must not stick on already_processed.
    assert event.dedup_key == "push:openJiuwen/test-sync:test-branch:create"


def test_parse_push_branch_delete() -> None:
    payload = json.loads((FIXTURES / "push_branch_delete.json").read_text(encoding="utf-8"))
    event = parse_push_branch_event(payload, delivery_id="e1b1fe3c")
    assert event is not None
    assert event.action == "delete"
    assert event.branch == "test-branch"
    assert event.commit_sha == "2d221923a7d9a2b433a0aeea1ae7395431265b3d"
    assert event.dedup_key == "push:openJiuwen/test-sync:test-branch:delete"


def test_parse_push_ignores_normal_commit_push() -> None:
    payload = json.loads((FIXTURES / "push_branch_create.json").read_text(encoding="utf-8"))
    payload["before"] = "1111111111111111111111111111111111111111"
    payload["after"] = "2222222222222222222222222222222222222222"
    assert parse_push_branch_event(payload) is None


def test_parse_push_ignores_tag_ref() -> None:
    payload = json.loads((FIXTURES / "push_branch_create.json").read_text(encoding="utf-8"))
    payload["ref"] = "refs/tags/v1.0.0"
    payload["git_branch"] = "v1.0.0"
    assert parse_push_branch_event(payload) is None


def test_parse_push_ignores_default_branch_create_and_delete() -> None:
    create = json.loads((FIXTURES / "push_branch_create.json").read_text(encoding="utf-8"))
    create["ref"] = "refs/heads/develop"
    create["git_branch"] = "develop"
    assert parse_push_branch_event(create) is None

    delete = json.loads((FIXTURES / "push_branch_delete.json").read_text(encoding="utf-8"))
    delete["ref"] = "refs/heads/develop"
    delete["git_branch"] = "develop"
    assert parse_push_branch_event(delete) is None


def test_parse_webhook_request_dispatches_push_create() -> None:
    body = (FIXTURES / "push_branch_create.json").read_bytes()
    event = parse_webhook_request(body, delivery_id="d1", token_header="s", secret="s")
    assert isinstance(event, BranchPushEvent)
    assert event.action == "create"


def test_parse_webhook_request_ignores_normal_push() -> None:
    payload = json.loads((FIXTURES / "push_branch_create.json").read_text(encoding="utf-8"))
    payload["before"] = "a" * 40
    payload["after"] = "b" * 40
    body = json.dumps(payload).encode("utf-8")
    assert parse_webhook_request(body, token_header="s", secret="s") is None


def test_zero_sha_constant_matches_gitcode() -> None:
    assert ZERO == "0000000000000000000000000000000000000000"
