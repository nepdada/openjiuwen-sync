"""Tests for merge webhook parsing."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest

from bot0_gitcode_sync.__main__ import cmd_handle
from bot0_gitcode_sync.models.events import parse_merge_event
from bot0_gitcode_sync.webhook import parse_webhook_request


FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_gitlab_style_merge_event() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload, delivery_id="test-1")
    assert event is not None
    assert event.gitcode_owner == "openJiuwen"
    assert event.gitcode_repo == "test-sync"
    assert event.merge_request_id == 123
    assert event.target_branch == "develop"
    assert event.source_branch == "github-pr-42-abc1234"
    assert event.merge_commit_sha == "abc123def4567890abcdef1234567890abcdef12"


def test_parse_gitcode_commit_object_merge_sha() -> None:
    payload = json.loads(
        (FIXTURES / "merge_request_merged_gitcode_commit_object.json").read_text(encoding="utf-8")
    )
    event = parse_merge_event(payload)
    assert event is not None
    assert event.merge_request_id == 24
    assert event.merge_commit_sha == "a2dc4c4637bb6ff94277cf73a85ff8e80b225c30"
    assert event.dedup_key == (
        "openJiuwen/test-sync:24:a2dc4c4637bb6ff94277cf73a85ff8e80b225c30"
    )


def test_ignores_non_merge_events() -> None:
    payload = {
        "object_kind": "merge_request",
        "object_attributes": {"action": "open", "state": "opened"},
        "project": {"path_with_namespace": "org/repo"},
    }
    assert parse_merge_event(payload) is None


def test_cli_handle_skips_unsupported_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in (
        "ENV_FILE",
        "GITHUB_APP_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_PRIVATE_KEY_FILE",
        "GITHUB_APP_INSTALLATION_ID",
        "GITHUB_APP_ACCOUNT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("BOT_MIRROR_MAP", "org/repo:org/repo")
    monkeypatch.setenv("BOT0_DATA_DIR", str(tmp_path / "data"))

    payload_file = tmp_path / "merge_request_open.json"
    payload_file.write_text(
        json.dumps(
            {
                "object_kind": "merge_request",
                "object_attributes": {"action": "open", "state": "opened"},
                "project": {"path_with_namespace": "org/repo"},
            }
        ),
        encoding="utf-8",
    )

    assert cmd_handle(Namespace(event_file=str(payload_file), delivery_id="test")) == 0

    out = json.loads(capsys.readouterr().out)
    assert out == {
        "ok": True,
        "action": "skipped",
        "reason": "unsupported_event",
    }


def test_webhook_token_verification() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    body = json.dumps(payload).encode("utf-8")
    event = parse_webhook_request(body, token_header="secret", secret="secret")
    assert event is not None

    with pytest.raises(ValueError, match="invalid"):
        parse_webhook_request(body, token_header="wrong", secret="secret")


def test_parse_form_urlencoded_payload() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    body = f"payload={json.dumps(payload)}".encode("utf-8")
    event = parse_webhook_request(
        body,
        content_type="application/x-www-form-urlencoded",
        token_header="secret",
        secret="secret",
    )
    assert event is not None
    assert event.merge_request_id == 123


def test_empty_body_returns_400() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_webhook_request(b"", token_header="secret", secret="secret")
