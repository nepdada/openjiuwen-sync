from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bot3_issue_sync.config import Bot3Config
from bot3_issue_sync.events import (
    IssueCommentCreated,
    IssueCommentDeleted,
    IssueCommentUpdated,
)
from bot3_issue_sync.echo import hash_user_body
from bot3_issue_sync.metadata import (
    format_github_comment_body,
    format_gitcode_comment_body,
    format_gitcode_issue_body,
)
from bot3_issue_sync.processor import IssueSyncProcessor
from bot3_issue_sync.state import CommentMapping, IssueMapping, StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


class FakeGH:
    def __init__(self) -> None:
        self.created_issues: list[tuple[str, str, str]] = []
        self.created_comments: list[tuple[str, int, str]] = []
        self.updated_comments: list[tuple[str, int, str]] = []
        self.deleted_comments: list[tuple[str, int]] = []
        self.issues: list[dict[str, Any]] = []
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.comment_list_calls: list[tuple[str, int]] = []
        self.update_comment_errors: dict[int, Exception] = {}

    def create_issue(self, repo: str, title: str, body: str) -> dict[str, Any]:
        number = len(self.created_issues) + 1
        self.created_issues.append((repo, title, body))
        return {"number": number, "node_id": f"I_{number}"}

    def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
        return {"number": number, **kwargs}

    def list_issues(self, repo: str, **kwargs: Any) -> list[dict[str, Any]]:
        return list(self.issues)

    def create_comment(
        self, repo: str, issue_number: int, body: str
    ) -> dict[str, Any]:
        comment_id = len(self.created_comments) + 100
        self.created_comments.append((repo, issue_number, body))
        return {"id": comment_id}

    def update_comment(self, repo: str, comment_id: int, body: str) -> dict[str, Any]:
        err = self.update_comment_errors.get(comment_id)
        if err is not None:
            raise err
        self.updated_comments.append((repo, comment_id, body))
        return {"id": comment_id, "body": body}

    def delete_comment(self, repo: str, comment_id: int) -> None:
        self.deleted_comments.append((repo, comment_id))

    def list_issue_comments(
        self, repo: str, issue_number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        self.comment_list_calls.append((repo, issue_number))
        return list(self.comments.get(issue_number, []))


@pytest.fixture
def fake_gh() -> FakeGH:
    return FakeGH()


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


def comment_event(**overrides: Any) -> IssueCommentCreated:
    values = {
        "gitcode_repo": "gc/repo",
        "gitcode_issue_number": 7,
        "gitcode_issue_id": "77",
        "title": "GitCode title",
        "body": "GitCode issue body",
        "html_url": "https://gitcode.example/gc/repo/issues/7",
        "delivery_id": None,
        "gitcode_comment_id": "700",
        "comment_body": "GitCode comment body",
        "comment_html_url": "https://gitcode.example/gc/repo/issues/7#note_700",
    }
    values.update(overrides)
    return IssueCommentCreated(**values)


def test_duplicate_comment_created_does_not_create_twice(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(comment_event()) == "created"
    assert processor.process(comment_event()) == "commented"
    assert len(fake_gh.created_comments) == 1


def test_comment_updated_updates_existing_mapping(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    state.put_comment(CommentMapping("gc/repo", 7, "700", "gh/repo", 21, 101))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueCommentUpdated(**comment_event().__dict__)

    assert processor.process(event) == "updated"
    assert fake_gh.created_comments == []
    assert fake_gh.updated_comments == [
        (
            "gh/repo",
            101,
            format_github_comment_body(
                body=event.comment_body,
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_comment_id=event.gitcode_comment_id,
                gitcode_comment_url=event.comment_html_url,
            ),
        )
    ]
    mapping = state.get_comment("gc/repo", 7, "700")
    assert mapping is not None
    assert mapping.body_hash == hash_user_body(event.comment_body)
    assert mapping.last_write_source == "github"
    assert mapping.last_write_at


def test_comment_updated_creates_when_mapping_is_missing(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueCommentUpdated(**comment_event().__dict__)

    assert processor.process(event) == "created"
    assert len(fake_gh.created_comments) == 1
    mapping = state.get_comment("gc/repo", 7, "700")
    assert mapping is not None
    assert mapping.github_issue_number == 21


def test_comment_before_parent_creates_parent_then_comment(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(comment_event()) == "created"
    assert len(fake_gh.created_issues) == 1
    assert len(fake_gh.created_comments) == 1
    parent = state.get_issue("gc/repo", 7)
    comment = state.get_comment("gc/repo", 7, "700")
    assert parent is not None
    assert comment is not None
    assert fake_gh.created_comments[0][1] == parent.github_issue_number


def test_comment_before_title_only_parent_creates_parent_then_comment(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)

    assert processor.process(comment_event(body="")) == "created"
    assert fake_gh.created_issues[0][1] == "GitCode title"
    assert len(fake_gh.created_comments) == 1


def test_github_sourced_comment_create_recovers_mappings_without_github_write(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = comment_event(
        body=format_gitcode_issue_body(
            body="GitHub issue body",
            github_repo="gh/repo",
            github_issue_number=21,
            gitcode_repo="gc/repo",
            gitcode_issue_id="77",
            gitcode_issue_number=7,
            gitcode_issue_url="https://gitcode.example/gc/repo/issues/7",
        ),
        comment_body=format_gitcode_comment_body(
            body="GitHub comment body",
            github_repo="gh/repo",
            github_issue_number=21,
            github_comment_id="101",
            gitcode_repo="gc/repo",
            gitcode_issue_number=7,
            gitcode_comment_id="700",
            gitcode_comment_url="https://gitcode.example/gc/repo/issues/7#note_700",
        ),
    )
    state = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(event) == "recovered"
    assert fake_gh.created_issues == []
    assert fake_gh.created_comments == []
    assert state.get_issue("gc/repo", 7) is not None
    mapping = state.get_comment("gc/repo", 7, "700")
    assert mapping is not None
    assert mapping.github_comment_id == 101


def test_forward_comment_create_seeds_github_write_sync_meta(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = comment_event()
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(event) == "created"
    mapping = state.get_comment("gc/repo", 7, "700")
    assert mapping is not None
    assert mapping.body_hash == hash_user_body(event.comment_body)
    assert mapping.last_write_source == "github"
    assert mapping.last_write_at


def test_comment_recovery_scans_only_parent_issue(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = comment_event()
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    fake_gh.comments[21] = [
        {
            "id": 101,
            "body": format_github_comment_body(
                body=event.comment_body,
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_comment_id=event.gitcode_comment_id,
                gitcode_comment_url=event.comment_html_url,
            ),
        }
    ]
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(event) == "commented"
    assert fake_gh.created_comments == []
    assert fake_gh.comment_list_calls == [("gh/repo", 21)]
    assert state.get_comment("gc/repo", 7, "700").github_comment_id == 101  # type: ignore[union-attr]


def test_comment_without_complete_parent_skips(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)

    assert processor.process(comment_event(title="", body="")) == "skipped"
    assert fake_gh.created_issues == []
    assert fake_gh.created_comments == []


def test_denylisted_welcome_comment_is_skipped(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Reuse Bot2 shared denylist so community welcome bots are not mirrored."""
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = comment_event(
        comment_body=(
            "欢迎来到 openJiuwen 社区\n\n"
            "Hey @someone , 感谢你对社区的贡献.\n\n机器人使用手册"
        )
    )

    assert processor.process(event) == "skipped"
    assert fake_gh.created_comments == []
    assert state.get_comment("gc/repo", 7, "700") is None


def test_comment_deleted_removes_github_comment_and_mapping(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    state.put_comment(CommentMapping("gc/repo", 7, "700", "gh/repo", 21, 101))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueCommentDeleted(
        **{**comment_event(comment_body="").__dict__, "comment_body": ""}
    )

    assert processor.process(event) == "deleted"
    assert fake_gh.deleted_comments == [("gh/repo", 101)]
    assert state.get_comment("gc/repo", 7, "700") is None
    assert state.get_comment_by_github("gh/repo", 101) is None


def test_comment_deleted_without_mapping_is_skipped(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueCommentDeleted(**{**comment_event().__dict__, "comment_body": ""})

    assert processor.process(event) == "skipped"
    assert fake_gh.deleted_comments == []


def test_comment_updated_recreates_when_github_comment_404(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    import httpx

    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    state.put_comment(CommentMapping("gc/repo", 7, "700", "gh/repo", 21, 101))
    request = httpx.Request("PATCH", "https://api.github.com/issues/comments/101")
    response = httpx.Response(404, request=request)
    fake_gh.update_comment_errors[101] = httpx.HTTPStatusError(
        "Not Found", request=request, response=response
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueCommentUpdated(**comment_event(comment_body="Edited after delete").__dict__)

    assert processor.process(event) == "updated"
    assert fake_gh.updated_comments == []
    assert len(fake_gh.created_comments) == 1
    mapping = state.get_comment("gc/repo", 7, "700")
    assert mapping is not None
    assert mapping.github_comment_id == 100
    assert mapping.body_hash == hash_user_body(event.comment_body)


def test_comment_defers_when_parent_type_lookup_fails(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    class FailingGitCode:
        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            raise RuntimeError("gitcode unavailable")

    store = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(
        cfg, store, fake_gh, gitcode_client=FailingGitCode()
    )
    event = comment_event(issue_type=None, delivery_id="d-comment-defer")
    assert processor.process(event) == "deferred"
    assert fake_gh.created_issues == []
    assert fake_gh.created_comments == []
    assert store.seen_delivery("d-comment-defer") is False


def test_comment_raises_when_parent_type_lookup_is_rate_limited(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    import httpx

    request = httpx.Request("GET", "https://api.gitcode.com/api/v5/repos/gc/repo/issues/7")
    payload = {
        "error_code": 429,
        "error_message": "429 The number of times the user invokes this API is too large.",
    }
    response = httpx.Response(500, json=payload, request=request)
    quota = httpx.HTTPStatusError(
        f"500 body={payload!r}", request=request, response=response
    )

    class QuotaGitCode:
        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            raise quota

    processor = IssueSyncProcessor(
        cfg, StateStore(tmp_path / "state.json"), fake_gh, gitcode_client=QuotaGitCode()
    )
    with pytest.raises(httpx.HTTPStatusError):
        processor.process(comment_event(issue_type=None, delivery_id="d-comment-quota"))
    assert fake_gh.created_issues == []
    assert fake_gh.created_comments == []
