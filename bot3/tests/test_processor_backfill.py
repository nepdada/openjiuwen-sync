from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bot3_issue_sync.config import Bot3Config
from bot3_issue_sync.events import IssueOpened
from bot3_issue_sync.metadata import parse_comment_meta
from bot3_issue_sync.processor import IssueSyncProcessor
from bot3_issue_sync.state import StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


class FakeGH:
    def __init__(self) -> None:
        self.created: list[tuple[str, str, str]] = []
        self.updated: list[tuple[str, int, dict[str, Any]]] = []
        self.comments: list[tuple[str, int, str]] = []

    def create_issue(self, repo: str, title: str, body: str) -> dict[str, Any]:
        number = len(self.created) + 1
        self.created.append((repo, title, body))
        return {"number": number, "node_id": f"I_{number}"}

    def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
        self.updated.append((repo, number, kwargs))
        return {"number": number, **kwargs}

    def close_issue(self, repo: str, number: int) -> dict[str, Any]:
        return self.update_issue(repo, number, state="closed")

    def reopen_issue(self, repo: str, number: int) -> dict[str, Any]:
        return self.update_issue(repo, number, state="open")

    def list_issues(self, repo: str, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    def list_issue_comments(
        self, repo: str, number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        return []

    def create_comment(
        self, repo: str, issue_number: int, body: str
    ) -> dict[str, Any]:
        cid = len(self.comments) + 1000
        self.comments.append((repo, issue_number, body))
        return {"id": cid}


class FakeGitCode:
    def __init__(
        self,
        detail: dict[str, Any] | None = None,
        comments: list[dict[str, Any]] | None = None,
        *,
        detail_error: Exception | None = None,
        comments_error: Exception | None = None,
    ) -> None:
        self._detail = detail or {}
        self._comments = comments or []
        self._detail_error = detail_error
        self._comments_error = comments_error
        self.get_issue_calls = 0

    def get_issue(self, repo: str, number: int) -> dict[str, Any]:
        self.get_issue_calls += 1
        if self._detail_error:
            raise self._detail_error
        return self._detail

    def list_issue_comments(
        self, repo: str, number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        if self._comments_error:
            raise self._comments_error
        return self._comments


@pytest.fixture
def cfg(tmp_path: Path) -> Bot3Config:
    return Bot3Config(
        github_app=None,  # type: ignore[arg-type]
        mirror_map=MirrorMap(entries={"gh/repo": MirrorTarget("gc", "repo")}),
        data_dir=tmp_path,
        state_file=tmp_path / "state.json",
        host="127.0.0.1",
        port=8080,
        webhook_secret="",
        enable_reopen_sync=True,
        api_retry_attempts=1,
        api_timeout_seconds=1,
    )


def opened_event(**overrides: Any) -> IssueOpened:
    values = {
        "gitcode_repo": "gc/repo",
        "gitcode_issue_number": 7,
        "gitcode_issue_id": "77",
        "title": "GitCode title",
        "body": "GitCode body",
        "html_url": "https://gitcode.example/gc/repo/issues/7",
        "delivery_id": None,
        "gitcode_closed": False,
    }
    values.update(overrides)
    return IssueOpened(**values)


def test_enriches_fields_from_gitcode_when_webhook_had_none(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    gh = FakeGH()
    gitcode = FakeGitCode(
        detail={
            "labels": [{"name": "sig/jiuwenswarm"}],
            # GitCode numeric code 4 = 「一般」 → priority/normal
            "priority": 4,
            "issue_type": "需求",
            "state": "open",
        }
    )
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), gh, gitcode)

    assert processor.process(opened_event()) == "created"
    # Last field update should carry API-derived labels/type (webhook had none).
    field_updates = [kw for _, _, kw in gh.updated if "labels" in kw]
    assert field_updates
    assert field_updates[-1]["labels"] == ["sig/jiuwenswarm", "priority/normal"]
    assert field_updates[-1]["type"] == "需求"
    # Prefetch for skip+enrich shares one get_issue.
    assert gitcode.get_issue_calls == 1


def test_enriches_maps_all_gitcode_priority_codes(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    cases = {
        1: "priority/unspecified",
        2: "priority/major",
        3: "priority/hint",
        4: "priority/normal",
        5: "priority/critical",
    }
    for code, expected in cases.items():
        gh = FakeGH()
        gitcode = FakeGitCode(detail={"labels": [], "priority": code})
        processor = IssueSyncProcessor(
            cfg, StateStore(tmp_path / f"state-{code}.json"), gh, gitcode
        )
        assert processor.process(opened_event()) == "created"
        field_updates = [kw for _, _, kw in gh.updated if "labels" in kw]
        assert expected in field_updates[-1]["labels"], code


def test_enriches_ignores_unknown_numeric_priority(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    gh = FakeGH()
    gitcode = FakeGitCode(
        detail={
            "labels": [{"name": "api"}],
            "priority": 9,
            "issue_type": "需求",
        }
    )
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), gh, gitcode)

    assert processor.process(opened_event()) == "created"
    field_updates = [kw for _, _, kw in gh.updated if "labels" in kw]
    assert field_updates[-1]["labels"] == ["api"]
    assert "priority/9" not in field_updates[-1]["labels"]


def test_backfills_historical_comments_with_comment_author(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    cfg = Bot3Config(
        github_app=cfg.github_app,
        mirror_map=cfg.mirror_map,
        data_dir=cfg.data_dir,
        state_file=cfg.state_file,
        host=cfg.host,
        port=cfg.port,
        webhook_secret=cfg.webhook_secret,
        enable_reopen_sync=cfg.enable_reopen_sync,
        api_retry_attempts=cfg.api_retry_attempts,
        api_timeout_seconds=cfg.api_timeout_seconds,
        gitcode_token=cfg.gitcode_token,
        enable_comment_backfill=True,
    )
    gh = FakeGH()
    gitcode = FakeGitCode(
        comments=[
            {
                "id": 202,
                "body": "second",
                "created_at": "2026-07-01T10:00:00+08:00",
                "user": {"login": "bob"},
            },
            {
                "id": 201,
                "body": "first",
                "created_at": "2026-07-01T09:00:00+08:00",
                "user": {"login": "alice"},
            },
            {
                "id": 203,
                "body": "欢迎来到 openJiuwen 社区，请遵守社区行为规范。",
                "created_at": "2026-07-01T11:00:00+08:00",
                "user": {"login": "welcome-bot"},
            },
        ]
    )
    state = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(cfg, state, gh, gitcode)

    assert processor.process(opened_event()) == "created"
    # Denylisted welcome comment is skipped; two real comments in chronological order.
    bodies = [body for _, _, body in gh.comments]
    assert len(bodies) == 2
    assert "first" in bodies[0] and "second" in bodies[1]
    assert parse_comment_meta(bodies[0])["gitcode_author"] == "@alice"
    assert parse_comment_meta(bodies[1])["gitcode_author"] == "@bob"
    assert state.get_comment("gc/repo", 7, "201") is not None
    assert state.get_comment("gc/repo", 7, "202") is not None


def test_comment_backfill_disabled_by_default(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    gh = FakeGH()
    gitcode = FakeGitCode(
        detail={"labels": [{"name": "api"}], "priority": 1, "issue_type": "需求"},
        comments=[
            {
                "id": 201,
                "body": "should not sync",
                "created_at": "2026-07-01T09:00:00+08:00",
                "user": {"login": "alice"},
            },
        ],
    )
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), gh, gitcode)

    assert processor.process(opened_event()) == "created"
    assert gh.comments == []
    # Field enrichment still runs.
    field_updates = [kw for _, _, kw in gh.updated if "labels" in kw]
    assert field_updates[-1]["labels"] == ["api", "priority/unspecified"]
    assert field_updates[-1]["type"] == "需求"

def test_backfill_failure_does_not_break_issue_creation(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    gh = FakeGH()
    gitcode = FakeGitCode(
        detail_error=RuntimeError("boom"),
        comments_error=RuntimeError("boom"),
    )
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), gh, gitcode)

    # Webhook already carries a non-skip type, so a detail-fetch failure must
    # not block create (unlike the no-type fail-closed path).
    assert processor.process(opened_event(issue_type="需求")) == "created"
    assert len(gh.created) == 1
    assert gh.comments == []


def test_no_gitcode_client_skips_enrichment(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    gh = FakeGH()
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), gh, None)

    assert processor.process(opened_event()) == "created"
    assert gh.comments == []


def test_closed_gitcode_detail_closes_github_issue(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    gh = FakeGH()
    gitcode = FakeGitCode(detail={"state": "closed", "labels": []})
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), gh, gitcode)

    assert processor.process(opened_event()) == "created"
    assert any(kw.get("state") == "closed" for _, _, kw in gh.updated)
