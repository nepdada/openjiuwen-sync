from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from bot3_issue_sync.config import Bot3Config
from bot3_issue_sync.echo import hash_user_body
from bot3_issue_sync.github_events import (
    GitHubCommentCreated,
    GitHubCommentDeleted,
    GitHubCommentEdited,
    GitHubIssueClosed,
    GitHubIssueEdited,
    GitHubIssueOpened,
)
from bot3_issue_sync.metadata import (
    format_github_comment_body,
    format_github_issue_body,
    format_gitcode_issue_body,
)
from bot3_issue_sync.reverse_processor import ReverseIssueSyncProcessor
from bot3_issue_sync.state import CommentMapping, IssueMapping, StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


class FakeGitCode:
    def __init__(self) -> None:
        self.created: list[tuple[str, str, str]] = []
        self.updated: list[tuple[str, int, dict[str, Any]]] = []
        self.added_labels: list[tuple[str, int, list[str]]] = []
        self.removed_labels: list[tuple[str, int, str]] = []
        self.labels: list[tuple[str, str]] = []
        self.comments: list[tuple[str, int, str]] = []
        self.updated_comments: list[tuple[str, int, str]] = []
        self.deleted_comments: list[tuple[str, int]] = []

    def create_issue(
        self, repo: str, title: str, body: str, **kwargs: Any
    ) -> dict[str, Any]:
        number = len(self.created) + 1
        self.created.append((repo, title, body))
        return {"number": number, "id": f"gc-{number}"}

    def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
        self.updated.append((repo, number, kwargs))
        return {}

    def add_issue_labels(
        self, repo: str, number: int, labels: list[str]
    ) -> list[str]:
        self.added_labels.append((repo, number, list(labels)))
        return list(labels)

    def remove_issue_label(self, repo: str, number: int, name: str) -> None:
        self.removed_labels.append((repo, number, name))

    def ensure_label(self, repo: str, name: str) -> bool:
        self.labels.append((repo, name))
        return True

    def create_issue_comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        self.comments.append((repo, number, body))
        return {"id": len(self.comments)}

    def update_issue_comment(self, repo: str, comment_id: int, body: str) -> dict[str, Any]:
        self.updated_comments.append((repo, comment_id, body))
        return {"id": comment_id}

    def delete_issue_comment(self, repo: str, comment_id: int) -> None:
        self.deleted_comments.append((repo, comment_id))


class FieldUpdateFailingGitCode(FakeGitCode):
    def add_issue_labels(
        self, repo: str, number: int, labels: list[str]
    ) -> list[str]:
        self.added_labels.append((repo, number, list(labels)))
        raise RuntimeError("field enrichment failed")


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


def opened_event(**overrides: Any) -> GitHubIssueOpened:
    values = {
        "github_repo": "gh/repo",
        "github_issue_number": 7,
        "title": "GitHub title",
        "body": "GitHub body",
        "html_url": "https://github.com/gh/repo/issues/7",
        "actor_login": "alice",
        "delivery_id": None,
        "labels": ("bug", "priority/major"),
        "issue_type": "Bug",
        "state": "open",
    }
    values.update(overrides)
    return GitHubIssueOpened(**values)


def edited_event(**overrides: Any) -> GitHubIssueEdited:
    return GitHubIssueEdited(**opened_event(**overrides).__dict__)


def labeled_event(
    changed_label: str,
    *,
    removed: bool = False,
    **overrides: Any,
) -> Any:
    from bot3_issue_sync.github_events import GitHubIssueLabeled

    values = dict(opened_event(**overrides).__dict__)
    values["changed_label"] = changed_label
    values["removed"] = removed
    return GitHubIssueLabeled(**values)


def closed_event(**overrides: Any) -> GitHubIssueClosed:
    values = dict(opened_event(**overrides).__dict__)
    values["state"] = "closed"
    return GitHubIssueClosed(**values)


def comment_created_event(**overrides: Any) -> GitHubCommentCreated:
    values = dict(opened_event().__dict__)
    values.update(
        github_comment_id=11,
        comment_body="GitHub comment",
        comment_html_url="https://github.com/gh/repo/issues/7#issuecomment-11",
    )
    values.update(overrides)
    return GitHubCommentCreated(**values)


def comment_edited_event(**overrides: Any) -> GitHubCommentEdited:
    return GitHubCommentEdited(**comment_created_event(**overrides).__dict__)


def comment_deleted_event(**overrides: Any) -> GitHubCommentDeleted:
    return GitHubCommentDeleted(**comment_created_event(**overrides).__dict__)


def mapped_state(tmp_path: Path, *, body_hash: str = "", last_write_source: str = "") -> StateStore:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            gitcode_repo="gc/repo",
            gitcode_issue_number=3,
            gitcode_issue_id="gc-3",
            github_repo="gh/repo",
            github_issue_number=7,
            body_hash=body_hash,
            last_write_source=last_write_source,
        )
    )
    return state


def test_native_github_open_creates_gitcode_issue_once(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(opened_event()) == "created"
    assert processor.process(opened_event()) == "skipped"
    assert gitcode.created == [("gc/repo", "GitHub title", gitcode.created[0][2])]
    assert "source: github" in gitcode.created[0][2]
    assert state.get_issue_by_github("gh/repo", 7).gitcode_issue_number == 1  # type: ignore[union-attr]


def test_reverse_create_persists_mapping_before_enrichment_failure(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """GitCode create can succeed, then label/body enrichment hits quota.

    Regression guard on the local checkpoint: the mapping must be on disk
    before enrichment so the pending retry sees the issue as already mirrored.
    """

    class CreateThenFailGitCode(FakeGitCode):
        def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
            self.updated.append((repo, number, kwargs))
            raise RuntimeError("quota after create")

    state = StateStore(tmp_path / "state.json")
    gitcode = CreateThenFailGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    with pytest.raises(RuntimeError, match="quota after create"):
        processor.process(opened_event())
    assert len(gitcode.created) == 1
    assert state.get_issue_by_github("gh/repo", 7) is not None

    # Reload from disk the way a CrashLoop / pending retry would.
    retried = ReverseIssueSyncProcessor(
        cfg, StateStore(tmp_path / "state.json"), gitcode
    )
    assert retried.process(opened_event()) == "skipped"
    assert len(gitcode.created) == 1


class ListingGitCode(FakeGitCode):
    """GitCode side that already holds mirrors from earlier failed attempts."""

    def __init__(self, existing: list[dict[str, Any]]) -> None:
        super().__init__()
        self.existing = existing
        self.list_calls = 0

    def list_issues(self, repo: str, **kwargs: Any) -> list[dict[str, Any]]:
        self.list_calls += 1
        return list(self.existing)


def orphan_mirror(number: int, *, github_issue_number: int = 7) -> dict[str, Any]:
    """A GitCode mirror left behind before the mapping could be persisted.

    ``gitcode_issue_number`` is 0 because the follow-up ``update_issue`` that
    stamps the real number never ran.
    """
    return {
        "number": number,
        "id": f"gc-{number}",
        "body": format_gitcode_issue_body(
            body="GitHub body",
            github_repo="gh/repo",
            github_issue_number=github_issue_number,
            gitcode_repo="gc/repo",
            gitcode_issue_number=0,
        ),
    }


def test_reverse_create_does_not_list_issues_on_first_success(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """A routine new GitHub issue must not spend list quota before POST."""
    state = StateStore(tmp_path / "state.json")
    gitcode = ListingGitCode([])
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(opened_event()) == "created"
    assert gitcode.list_calls == 0
    assert len(gitcode.created) == 1


class TimeoutAfterWriteGitCode(ListingGitCode):
    """GitCode accepted the POST, then the response was lost."""

    def create_issue(
        self, repo: str, title: str, body: str, **kwargs: Any
    ) -> dict[str, Any]:
        self.created.append((repo, title, body))
        if not self.existing:
            self.existing = [orphan_mirror(1597)]
        request = httpx.Request("POST", "https://api.gitcode.com/api/v5/repos/gc/issues")
        raise httpx.ReadTimeout("timed out", request=request)


def test_reverse_create_recovers_orphan_after_lost_create_response(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Scan only after a POST that may have written (agent-core#809)."""
    state = StateStore(tmp_path / "state.json")
    gitcode = TimeoutAfterWriteGitCode([])
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(opened_event()) == "recovered"
    assert len(gitcode.created) == 1
    assert gitcode.list_calls == 1
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.gitcode_issue_number == 1597


def test_reverse_create_keeps_inflight_when_scan_cannot_see_new_mirror(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """A lost create response plus a lagging list must not create a second issue.

    GitCode can answer the list from an index that does not yet include the
    issue the timed-out POST just wrote. Dropping the in-flight mark there lets
    the pending retry POST again, which is how agent-core#809 multiplied.
    """

    class LaggingListGitCode(ListingGitCode):
        def create_issue(
            self, repo: str, title: str, body: str, **kwargs: Any
        ) -> dict[str, Any]:
            self.created.append((repo, title, body))
            self.existing = [orphan_mirror(1597)]
            request = httpx.Request(
                "POST", "https://api.gitcode.com/api/v5/repos/gc/issues"
            )
            raise httpx.ReadTimeout("timed out", request=request)

        def list_issues(self, repo: str, **kwargs: Any) -> list[dict[str, Any]]:
            self.list_calls += 1
            # The write is only visible from the second scan onwards.
            return [] if self.list_calls == 1 else list(self.existing)

    path = tmp_path / "state.json"
    gitcode = LaggingListGitCode([])

    with pytest.raises(httpx.ReadTimeout):
        ReverseIssueSyncProcessor(cfg, StateStore(path), gitcode).process(
            opened_event()
        )
    assert StateStore(path).has_reverse_create_inflight("gh/repo", 7) is True

    retried = ReverseIssueSyncProcessor(cfg, StateStore(path), gitcode)
    assert retried.process(opened_event()) == "recovered"
    assert len(gitcode.created) == 1
    mapping = StateStore(path).get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.gitcode_issue_number == 1597


def test_reverse_create_ignores_mirrors_of_other_github_issues(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = ListingGitCode([orphan_mirror(1597, github_issue_number=808)])
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(opened_event()) == "created"
    assert gitcode.list_calls == 0
    assert len(gitcode.created) == 1


def test_reverse_create_adopts_earliest_mirror_when_duplicated(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """A lost response on top of an earlier storm still adopts one issue."""
    state = StateStore(tmp_path / "state.json")
    gitcode = TimeoutAfterWriteGitCode(
        [orphan_mirror(1643), orphan_mirror(1621), orphan_mirror(1597)]
    )
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(opened_event()) == "recovered"
    assert gitcode.list_calls == 1
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.gitcode_issue_number == 1597


def test_reverse_create_adopts_after_oom_between_create_and_mapping(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """OOM after GitCode accepted POST must not open a second issue on retry.

    The in-flight mark is on disk before POST. A restarted process seeing that
    mark lists and adopts instead of creating (agent-core#809).
    """

    class OomAfterCreateState(StateStore):
        def put_issue(self, mapping: IssueMapping) -> None:
            super().put_issue(mapping)
            raise RuntimeError("oom after create")

    class CreateWritesOrphanGitCode(ListingGitCode):
        def create_issue(
            self, repo: str, title: str, body: str, **kwargs: Any
        ) -> dict[str, Any]:
            self.created.append((repo, title, body))
            self.existing = [orphan_mirror(1597)]
            return {"number": 1597, "id": "gc-1597"}

    path = tmp_path / "state.json"
    gitcode = CreateWritesOrphanGitCode([])
    with pytest.raises(RuntimeError, match="oom after create"):
        ReverseIssueSyncProcessor(cfg, OomAfterCreateState(path), gitcode).process(
            opened_event()
        )
    assert len(gitcode.created) == 1
    assert gitcode.list_calls == 0
    assert StateStore(path).get_issue_by_github("gh/repo", 7) is None

    retried = ReverseIssueSyncProcessor(cfg, StateStore(path), gitcode)
    assert retried.process(opened_event()) == "recovered"
    assert len(gitcode.created) == 1
    assert gitcode.list_calls == 1
    mapping = StateStore(path).get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.gitcode_issue_number == 1597


def test_reverse_recover_reports_failure_when_mirror_owned_by_another_issue(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Create-echo recovery must not claim success when the rebind is refused."""
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            gitcode_repo="gc/repo",
            gitcode_issue_number=12,
            github_repo="gh/repo",
            github_issue_number=809,
        )
    )
    gitcode = FakeGitCode()
    body = format_github_issue_body(
        body="GitCode body",
        gitcode_repo="gc/repo",
        gitcode_issue_id="gc-12",
        gitcode_issue_number=12,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/12",
        github_repo="gh/repo",
        github_issue_number=7,
    )

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(opened_event(body=body))
        == "skipped"
    )
    assert gitcode.created == []
    assert state.get_issue("gc/repo", 12).github_issue_number == 809


def test_reverse_create_does_not_claim_mirror_owned_by_another_issue(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """An orphan already bound to another GitHub issue is not ours to adopt.

    Reporting "recovered" without persisting would leave this issue unmapped
    forever, re-triggering create on every later event.
    """
    path = tmp_path / "state.json"
    state = StateStore(path)
    state.put_issue(
        IssueMapping(
            gitcode_repo="gc/repo",
            gitcode_issue_number=1597,
            github_repo="gh/repo",
            github_issue_number=810,
        )
    )
    state.mark_reverse_create_inflight("gh/repo", 7)
    state.save()

    gitcode = ListingGitCode([orphan_mirror(1597)])
    processor = ReverseIssueSyncProcessor(cfg, StateStore(path), gitcode)

    assert processor.process(opened_event()) == "created"
    assert len(gitcode.created) == 1
    reloaded = StateStore(path)
    assert reloaded.get_issue("gc/repo", 1597).github_issue_number == 810
    assert reloaded.get_issue_by_github("gh/repo", 7) is not None


def test_reverse_create_inflight_cleared_when_post_never_reached(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """A connect failure created nothing, so the retry must not list."""

    class ConnectFailGitCode(ListingGitCode):
        def create_issue(
            self, repo: str, title: str, body: str, **kwargs: Any
        ) -> dict[str, Any]:
            request = httpx.Request(
                "POST", "https://api.gitcode.com/api/v5/repos/gc/issues"
            )
            raise httpx.ConnectError("connection refused", request=request)

    path = tmp_path / "state.json"
    gitcode = ConnectFailGitCode([])
    for _ in range(2):
        with pytest.raises(httpx.ConnectError):
            ReverseIssueSyncProcessor(cfg, StateStore(path), gitcode).process(
                opened_event()
            )
    assert gitcode.list_calls == 0
    assert StateStore(path).has_reverse_create_inflight("gh/repo", 7) is False


def test_reverse_create_inflight_cleared_when_quota_rejected(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Quota rejections create nothing; retries must not spend list quota."""

    class QuotaGitCode(ListingGitCode):
        def create_issue(
            self, repo: str, title: str, body: str, **kwargs: Any
        ) -> dict[str, Any]:
            request = httpx.Request(
                "POST", "https://api.gitcode.com/api/v5/repos/gc/issues"
            )
            payload = {
                "error_code": 429,
                "error_message": (
                    "429 The number of times the user invokes this API is too large."
                ),
            }
            response = httpx.Response(500, json=payload, request=request)
            raise httpx.HTTPStatusError("500", request=request, response=response)

    path = tmp_path / "state.json"
    gitcode = QuotaGitCode([])
    for _ in range(3):
        with pytest.raises(httpx.HTTPStatusError):
            ReverseIssueSyncProcessor(cfg, StateStore(path), gitcode).process(
                opened_event()
            )
    assert gitcode.list_calls == 0
    assert StateStore(path).has_reverse_create_inflight("gh/repo", 7) is False


def test_reverse_create_lists_once_per_ambiguous_create(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """One list per attempt, not two: the pre-POST scan replaces the post-POST one.

    The mark deliberately survives an ambiguous create so the next attempt scans
    before it POSTs; the list budget stays at one call per attempt either way.
    """

    class TimeoutNoOrphanGitCode(ListingGitCode):
        def create_issue(
            self, repo: str, title: str, body: str, **kwargs: Any
        ) -> dict[str, Any]:
            request = httpx.Request(
                "POST", "https://api.gitcode.com/api/v5/repos/gc/issues"
            )
            raise httpx.ReadTimeout("timed out", request=request)

    path = tmp_path / "state.json"
    gitcode = TimeoutNoOrphanGitCode([])
    for _ in range(3):
        with pytest.raises(httpx.ReadTimeout):
            ReverseIssueSyncProcessor(cfg, StateStore(path), gitcode).process(
                opened_event()
            )
    assert gitcode.list_calls == 3
    assert StateStore(path).has_reverse_create_inflight("gh/repo", 7) is True


def test_reverse_create_does_not_list_after_connect_error(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    class ConnectFailGitCode(ListingGitCode):
        def create_issue(
            self, repo: str, title: str, body: str, **kwargs: Any
        ) -> dict[str, Any]:
            request = httpx.Request(
                "POST", "https://api.gitcode.com/api/v5/repos/gc/issues"
            )
            raise httpx.ConnectError("connection refused", request=request)

    state = StateStore(tmp_path / "state.json")
    gitcode = ConnectFailGitCode([orphan_mirror(1597)])
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    with pytest.raises(httpx.ConnectError):
        processor.process(opened_event())
    assert gitcode.list_calls == 0
    assert state.get_issue_by_github("gh/repo", 7) is None


def test_reverse_create_recovers_when_create_response_has_no_number(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """A 2xx create whose body we cannot parse still created a GitCode issue."""

    class NumberlessCreateGitCode(ListingGitCode):
        def create_issue(
            self, repo: str, title: str, body: str, **kwargs: Any
        ) -> dict[str, Any]:
            self.created.append((repo, title, body))
            self.existing = [orphan_mirror(1700)]
            return {"id": "gc-1700"}

    state = StateStore(tmp_path / "state.json")
    gitcode = NumberlessCreateGitCode([])
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(opened_event()) == "recovered"
    assert len(gitcode.created) == 1
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.gitcode_issue_number == 1700


def test_gitcode_create_echo_recovers_missing_mapping(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    body = format_github_issue_body(
        body="GitCode body",
        gitcode_repo="gc/repo",
        gitcode_issue_id="gc-12",
        gitcode_issue_number=12,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/12",
        github_repo="gh/repo",
        github_issue_number=7,
    )

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            opened_event(body=body)
        )
        == "recovered"
    )
    assert gitcode.created == []
    mapping = StateStore(tmp_path / "state.json").get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert (
        mapping.gitcode_repo,
        mapping.gitcode_issue_number,
        mapping.gitcode_issue_id,
        mapping.github_repo,
        mapping.github_issue_number,
    ) == ("gc/repo", 12, "gc-12", "gh/repo", 7)


@pytest.mark.parametrize("source", ["github", "typo"])
def test_github_or_unknown_source_open_is_a_native_create(
    tmp_path: Path, cfg: Bot3Config, source: str
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    body = format_github_issue_body(
        body="GitHub body",
        gitcode_repo="gc/repo",
        gitcode_issue_id="gc-12",
        gitcode_issue_number=12,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/12",
        github_repo="gh/repo",
        github_issue_number=7,
        source=source,
    )

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(opened_event(body=body)) == "created"
    assert len(gitcode.created) == 1


def test_existing_create_echo_mapping_is_not_overwritten(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            gitcode_repo="gc/repo",
            gitcode_issue_number=1,
            gitcode_issue_id="gc-1",
            github_repo="gh/repo",
            github_issue_number=7,
        )
    )
    gitcode = FakeGitCode()
    body = format_github_issue_body(
        body="GitCode body",
        gitcode_repo="gc/repo",
        gitcode_issue_id="gc-12",
        gitcode_issue_number=12,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/12",
        github_repo="gh/repo",
        github_issue_number=7,
    )

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(opened_event(body=body)) == "skipped"
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert (mapping.gitcode_issue_number, mapping.gitcode_issue_id) == (1, "gc-1")


@pytest.mark.parametrize(
    ("meta_github_repo", "meta_github_issue_number", "meta_gitcode_repo"),
    [
        ("gh/other", 7, "gc/repo"),
        ("gh/repo", 8, "gc/repo"),
        ("gh/repo", 7, "gc/other"),
    ],
)
def test_create_echo_recovery_rejects_metadata_for_a_different_issue_or_target(
    tmp_path: Path,
    cfg: Bot3Config,
    meta_github_repo: str,
    meta_github_issue_number: int,
    meta_gitcode_repo: str,
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    body = format_github_issue_body(
        body="GitCode body",
        gitcode_repo=meta_gitcode_repo,
        gitcode_issue_id="gc-12",
        gitcode_issue_number=12,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/12",
        github_repo=meta_github_repo,
        github_issue_number=meta_github_issue_number,
    )

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(opened_event(body=body)) == "skipped"
    assert state.get_issue_by_github("gh/repo", 7) is None
    assert gitcode.created == []


def test_create_echo_recovery_accepts_former_repo_names(
    tmp_path: Path,
) -> None:
    from shared.config.repo_aliases import build_repo_aliases

    entries = {"gh/new": MirrorTarget("gc", "new")}
    cfg = Bot3Config(
        github_app=None,  # type: ignore[arg-type]
        mirror_map=MirrorMap(
            entries=entries,
            aliases=build_repo_aliases(
                entries=entries,
                default=None,
                raw="gh/old=gh/new gc/old=gc/new",
            ),
        ),
        data_dir=tmp_path,
        state_file=tmp_path / "state.json",
        host="127.0.0.1",
        port=8080,
        webhook_secret="",
        enable_reopen_sync=True,
        api_retry_attempts=1,
        api_timeout_seconds=1,
    )
    state = StateStore(tmp_path / "state.json", mirror_map=cfg.mirror_map)
    gitcode = FakeGitCode()
    body = format_github_issue_body(
        body="GitCode body",
        gitcode_repo="gc/old",
        gitcode_issue_id="gc-12",
        gitcode_issue_number=12,
        gitcode_issue_url="https://gitcode.example/gc/old/issues/12",
        github_repo="gh/old",
        github_issue_number=7,
    )
    event = opened_event(github_repo="gh/new", body=body)
    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(event) == "recovered"
    mapping = state.get_issue_by_github("gh/new", 7)
    assert mapping is not None
    assert mapping.gitcode_repo == "gc/new"
    assert mapping.github_repo == "gh/new"
    assert mapping.gitcode_issue_number == 12
    assert gitcode.created == []


def test_identity_metadata_is_rewritten_before_optional_field_enrichment(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FieldUpdateFailingGitCode()

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(opened_event()) == "created"
    # body rewrite, then additive labels (fails), then type/priority best-effort
    assert len(gitcode.updated) == 2
    identity_update = gitcode.updated[0][2]
    assert set(identity_update) == {"body"}
    assert "gitcode_issue_number: 1" in identity_update["body"]
    assert "gitcode_issue_number: 0" not in identity_update["body"]
    assert gitcode.added_labels == [("gc/repo", 1, ["bug"])]
    assert gitcode.updated[1][2] == {"issue_type": "Bug", "priority": "严重"}


def test_unmapped_github_repo_is_skipped(tmp_path: Path, cfg: Bot3Config) -> None:
    gitcode = FakeGitCode()
    state = StateStore(tmp_path / "state.json")
    event = opened_event(github_repo="gh/unmapped", delivery_id="d-unmapped-1")

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(event) == "skipped"
    assert gitcode.created == []
    # Shared state with studio/prod: do not consume delivery for unmapped repos.
    assert state.seen_delivery("d-unmapped-1") is False


def test_unmapped_delivery_can_be_handled_by_mapped_instance(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    event = opened_event(github_repo="gh/repo", delivery_id="d-shared-1")

    unmapped_cfg = replace(
        cfg,
        mirror_map=MirrorMap(entries={"gh/other": MirrorTarget("gc", "other")}),
    )

    assert (
        ReverseIssueSyncProcessor(unmapped_cfg, state, gitcode).process(event)
        == "skipped"
    )
    assert state.seen_delivery("d-shared-1") is False
    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(event) == "created"
    assert state.seen_delivery("d-shared-1") is True
    assert len(gitcode.created) == 1


def test_human_issue_edit_updates_body_and_fields(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            edited_event(title="Edited title", body="Edited body", labels=("feature", "priority/critical"), issue_type="Feature")
        )
        == "updated"
    )
    assert gitcode.labels == []
    assert gitcode.added_labels == []
    assert gitcode.updated[0][0:2] == ("gc/repo", 3)
    assert gitcode.updated[0][2]["title"] == "Edited title"
    assert "Edited body" in gitcode.updated[0][2]["body"]
    assert "source: github" in gitcode.updated[0][2]["body"]
    assert "labels" not in gitcode.updated[0][2]
    assert "issue_type" not in gitcode.updated[0][2]
    assert "priority" not in gitcode.updated[0][2]
    assert gitcode.updated[1][2] == {"issue_type": "Feature", "priority": "致命"}
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert (mapping.body_hash, mapping.last_write_source) == (
        hash_user_body("Edited body"),
        "gitcode",
    )


def test_type_priority_failure_does_not_block_label_sync(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Undocumented type/priority fields must not poison the labels PATCH."""

    class TypePriorityFailingGitCode(FakeGitCode):
        def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
            self.updated.append((repo, number, kwargs))
            if "issue_type" in kwargs or "priority" in kwargs:
                raise RuntimeError("400 Bad Request: unknown field")
            return {}

    state = StateStore(tmp_path / "state.json")
    gitcode = TypePriorityFailingGitCode()

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(opened_event()) == "created"
    assert gitcode.added_labels == [("gc/repo", 1, ["bug"])]
    assert state.get_issue_by_github("gh/repo", 7) is not None


def test_edit_echo_is_skipped(tmp_path: Path, cfg: Bot3Config) -> None:
    from bot3_issue_sync.echo import hash_title

    body = "Our prior update"
    title = "GitHub title"
    state = mapped_state(
        tmp_path,
        body_hash=hash_user_body(body),
        last_write_source="github",
    )
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    mapping.github_body_hash = hash_user_body(body)
    mapping.title_hash = hash_title(title)
    state.save()
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            edited_event(body=body, title=title)
        )
        == "skipped"
    )
    assert gitcode.updated == []


def test_reverse_title_only_syncs_on_full_echo_side(tmp_path: Path, cfg: Bot3Config) -> None:
    from bot3_issue_sync.echo import hash_title

    body = "Unchanged body"
    state = mapped_state(tmp_path)
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    mapping.body_hash = hash_user_body(body)
    mapping.github_body_hash = hash_user_body(body)
    mapping.gitcode_body_hash = hash_user_body(body)
    mapping.title_hash = hash_title("Old title")
    mapping.last_write_source = "github"
    state.save()
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            edited_event(
                body=body,
                title="New title",
                labels=None,
                issue_type=None,
            )
        )
        == "updated"
    )
    assert len(gitcode.updated) == 1
    assert gitcode.updated[0][2] == {"title": "New title"}
    assert "body" not in gitcode.updated[0][2]


def test_reverse_body_only_one_write_then_echo_skipped(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    from bot3_issue_sync.echo import hash_title

    title = "Same title"
    state = mapped_state(tmp_path)
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    mapping.body_hash = hash_user_body("old")
    mapping.github_body_hash = hash_user_body("old")
    mapping.title_hash = hash_title(title)
    mapping.last_write_source = "gitcode"
    state.save()
    gitcode = FakeGitCode()
    proc = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert (
        proc.process(
            edited_event(
                body="new body",
                title=title,
                labels=None,
                issue_type=None,
            )
        )
        == "updated"
    )
    body_updates = [u for u in gitcode.updated if "body" in u[2]]
    assert len(body_updates) == 1
    assert body_updates[0][2]["title"] == title
    assert (
        proc.process(
            edited_event(
                body="new body",
                title=title,
                labels=None,
                issue_type=None,
            )
        )
        == "skipped"
    )
    assert len([u for u in gitcode.updated if "body" in u[2]]) == 1


def test_label_event_without_mapping_creates_then_updates(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """GitHub often delivers ``labeled`` before ``opened`` finishes mapping."""
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    labeled = labeled_event("bug", labels=("bug",))

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(labeled) == "updated"
    assert len(gitcode.created) == 1
    assert state.get_issue_by_github("gh/repo", 7) is not None
    assert gitcode.added_labels == [("gc/repo", 1, ["bug"])]
    assert _label_puts(gitcode) == []


def test_create_from_closed_github_issue_closes_gitcode_mirror(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Auto-create must preserve GitHub closed state on the new GitCode issue."""
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    labeled = labeled_event("bug", labels=("bug",), state="closed")

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(labeled) == "updated"
    assert len(gitcode.created) == 1
    assert any(u[2].get("state") == "closed" for u in gitcode.updated)


def test_closed_event_without_mapping_creates_then_closes(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    cfg = replace(cfg, enable_reverse_state_sync=True)

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(closed_event())
        == "updated"
    )
    assert len(gitcode.created) == 1
    assert state.get_issue_by_github("gh/repo", 7) is not None
    assert ("gc/repo", 1, {"state": "closed"}) in [
        (repo, number, kwargs)
        for repo, number, kwargs in gitcode.updated
        if kwargs.get("state") == "closed"
    ]


def test_label_only_event_syncs_fields_even_when_body_hash_matches(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """A GitHub labeled event must reach GitCode even though the body is unchanged.

    Regression for I2: body-hash echo detection silently dropped human label
    changes because a ``labeled`` payload carries an unchanged body.
    """
    state = mapped_state(
        tmp_path,
        body_hash=hash_user_body("Unchanged body"),
        last_write_source="github",
    )
    gitcode = FakeGitCode()
    labeled = labeled_event(
        "bug",
        body="Unchanged body",
        labels=("bug", "priority/critical"),
    )

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(labeled) == "updated"
    assert gitcode.added_labels == [("gc/repo", 3, ["bug"])]
    assert _label_puts(gitcode) == []
    assert gitcode.updated[0][2] == {"issue_type": "Bug", "priority": "致命"}
    # Field-only change must not rewrite the body/title.
    assert all("body" not in u[2] for u in gitcode.updated)
    assert all("title" not in u[2] for u in gitcode.updated)
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    # Preserve prior body sync meta so forward edit-echo still matches after
    # link rewrite (do not flip last_write_source to gitcode).
    assert mapping.last_write_source == "github"
    assert mapping.body_hash == hash_user_body("Unchanged body")


def test_priority_only_labeled_does_not_clear_ordinary_labels(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Out-of-order ``priority/*`` labeled webhooks must not PUT [] on GitCode.

    Collaboration bots often apply ``priority/unspecified`` in a separate
    labeled event whose snapshot has no ordinary labels yet (or arrives after
    a fuller labeled event). A replacing PUT of that snapshot wiped ``sig/...``.
    """
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()
    # First: ordinary label added (snapshot may also carry priority).
    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            labeled_event(
                "sig/jiuwenswarm",
                labels=("sig/jiuwenswarm", "priority/unspecified"),
                issue_type=None,
            )
        )
        == "updated"
    )
    assert gitcode.added_labels == [("gc/repo", 3, ["sig/jiuwenswarm"])]
    assert _label_puts(gitcode) == []
    assert gitcode.updated[0][2].get("priority") == "未指定"
    before = len(gitcode.updated)
    adds_before = len(gitcode.added_labels)

    # Later/out-of-order: priority-only labeled must update priority only.
    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            labeled_event(
                "priority/unspecified",
                labels=("priority/unspecified",),
                issue_type=None,
                delivery_id="gh-delivery-priority-only",
            )
        )
        == "updated"
    )
    assert gitcode.added_labels[adds_before:] == []
    label_puts = [
        kwargs.get("labels")
        for _, _, kwargs in gitcode.updated[before:]
        if "labels" in kwargs
    ]
    assert label_puts == []
    assert any(
        kwargs.get("priority") == "未指定"
        for _, _, kwargs in gitcode.updated[before:]
    )


def _label_puts(gitcode: FakeGitCode, start: int = 0) -> list[Any]:
    return [
        kwargs["labels"]
        for _, _, kwargs in gitcode.updated[start:]
        if "labels" in kwargs
    ]


def test_reverse_create_does_not_clear_labels_for_unlabelled_github_issue(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """GitCode #1651: an empty GitHub snapshot must not wipe GitCode labels.

    GH #853 never had a label, so every webhook carries ``labels: []``. The
    reverse create PUT that empty set one second after their SIG bot added
    sig/sig-agent-core, deleting it — so it never synced back to GH #853.
    A fresh mirror has nothing of ours to clear.
    """
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()

    action = ReverseIssueSyncProcessor(cfg, state, gitcode).process(
        opened_event(labels=(), issue_type="RFC")
    )

    assert action == "created"
    assert _label_puts(gitcode) == []
    assert gitcode.added_labels == []
    # Type still syncs; only the destructive empty label PUT is dropped.
    assert any(kwargs.get("issue_type") == "RFC" for _, _, kwargs in gitcode.updated)


def test_reverse_edit_does_not_clear_labels_for_unlabelled_github_issue(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Any later edit resends the snapshot; an empty one must stay harmless."""
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()

    action = ReverseIssueSyncProcessor(cfg, state, gitcode).process(
        edited_event(title="Edited title", body="Edited body", labels=())
    )

    assert action == "updated"
    assert _label_puts(gitcode) == []
    assert gitcode.added_labels == []


def test_reverse_create_adds_github_labels_without_replacing(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """GitHub opened with documentation/bug must add those names, not PUT-replace.

    SIG bot may already have attached sig/sig-agent-core between create and
    enrichment. A replacing PUT would delete it; POST /labels keeps it.
    """
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()

    action = ReverseIssueSyncProcessor(cfg, state, gitcode).process(
        opened_event(labels=("documentation", "bug"), issue_type="Bug")
    )

    assert action == "created"
    assert gitcode.added_labels == [("gc/repo", 1, ["documentation", "bug"])]
    assert _label_puts(gitcode) == []


def test_reverse_skips_create_time_labeled_burst_but_adds_new_names(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """GitHub emits labeled for each create-time name; do not POST them again."""
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(
        opened_event(labels=("documentation", "bug"), issue_type="Bug")
    ) == "created"
    assert gitcode.added_labels == [("gc/repo", 1, ["documentation", "bug"])]

    assert (
        processor.process(
            labeled_event(
                "documentation",
                labels=("documentation", "bug"),
                delivery_id="gh-lab-doc",
            )
        )
        == "skipped"
    )
    assert (
        processor.process(
            labeled_event(
                "bug",
                labels=("documentation", "bug"),
                delivery_id="gh-lab-bug",
            )
        )
        == "skipped"
    )
    assert gitcode.added_labels == [("gc/repo", 1, ["documentation", "bug"])]

    assert (
        processor.process(
            labeled_event(
                "enhancement",
                labels=("documentation", "bug", "enhancement"),
                delivery_id="gh-lab-enh",
            )
        )
        == "updated"
    )
    assert gitcode.added_labels[-1] == ("gc/repo", 1, ["enhancement"])
    assert _label_puts(gitcode) == []


def test_reverse_seed_labeled_does_not_rewrite_type_priority_or_field_write(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Create-time labeled echoes must not spend type/priority quota or slide the window."""
    from bot3_issue_sync.field_sync import issue_field_fingerprint

    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)
    processor.process(opened_event(labels=("documentation", "bug"), issue_type="Bug"))
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    created_hash = mapping.field_hash
    created_write_at = mapping.field_write_at
    assert created_hash == issue_field_fingerprint(
        labels=["documentation", "bug"], priority=None, issue_type="Bug"
    )
    type_priority_after_create = [
        update
        for update in gitcode.updated
        if "issue_type" in update[2] or "priority" in update[2]
    ]

    assert (
        processor.process(
            labeled_event(
                "documentation",
                labels=("documentation", "bug"),
                issue_type="Bug",
                delivery_id="gh-lab-doc",
            )
        )
        == "skipped"
    )
    assert [
        update
        for update in gitcode.updated
        if "issue_type" in update[2] or "priority" in update[2]
    ] == type_priority_after_create
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.field_hash == created_hash
    assert mapping.field_write_at == created_write_at


def test_reverse_labeled_field_hash_includes_ordinary_github_names(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    from bot3_issue_sync.field_sync import issue_field_fingerprint

    state = mapped_state(tmp_path)
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    mapping.field_hash = issue_field_fingerprint(
        labels=["documentation"], priority=None, issue_type="Bug"
    )
    state.save()
    gitcode = FakeGitCode()

    ReverseIssueSyncProcessor(cfg, state, gitcode).process(
        labeled_event(
            "enhancement",
            labels=("documentation", "enhancement", "priority/major"),
            issue_type="Bug",
        )
    )
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.field_hash == issue_field_fingerprint(
        labels=["documentation", "enhancement"],
        priority="严重",
        issue_type="Bug",
    )


def test_reverse_title_only_does_not_clear_label_field_hash(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    from bot3_issue_sync.echo import hash_title
    from bot3_issue_sync.field_sync import issue_field_fingerprint

    kept = issue_field_fingerprint(
        labels=["documentation", "bug"], priority="严重", issue_type="Bug"
    )
    body = "Unchanged body"
    state = mapped_state(tmp_path)
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    mapping.body_hash = hash_user_body(body)
    mapping.github_body_hash = hash_user_body(body)
    mapping.gitcode_body_hash = hash_user_body(body)
    mapping.title_hash = hash_title("Old title")
    mapping.last_write_source = "github"
    mapping.field_hash = kept
    mapping.field_write_at = "2020-01-01T00:00:00+00:00"
    state.save()

    gitcode = FakeGitCode()
    ReverseIssueSyncProcessor(cfg, state, gitcode).process(
        edited_event(body=body, title="New title", labels=None, issue_type=None)
    )
    assert gitcode.updated == [("gc/repo", 3, {"title": "New title"})]
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.field_hash == kept
    assert mapping.field_write_at == "2020-01-01T00:00:00+00:00"


def test_reverse_seed_label_is_posted_again_after_storm_window(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    from datetime import datetime, timedelta, timezone

    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)
    processor.process(opened_event(labels=("documentation",), issue_type="Bug"))
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    mapping.created_at = (
        datetime.now(timezone.utc) - timedelta(seconds=61)
    ).isoformat()
    state.save()

    processor.process(
        labeled_event(
            "documentation",
            labels=("documentation",),
            delivery_id="gh-lab-replay",
        )
    )
    assert gitcode.added_labels == [
        ("gc/repo", 1, ["documentation"]),
        ("gc/repo", 1, ["documentation"]),
    ]


def test_reverse_relabel_after_unlabel_is_not_treated_as_create_echo(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Sliding field_write_at must not skip a human re-add of a create-time name."""
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)
    processor.process(opened_event(labels=("documentation", "bug"), issue_type="Bug"))
    processor.process(
        labeled_event(
            "documentation",
            removed=True,
            labels=("bug",),
            delivery_id="gh-unlab-doc",
        )
    )
    processor.process(
        labeled_event(
            "documentation",
            labels=("documentation", "bug"),
            delivery_id="gh-relab-doc",
        )
    )
    assert gitcode.removed_labels == [("gc/repo", 1, "documentation")]
    assert gitcode.added_labels[-1] == ("gc/repo", 1, ["documentation"])


def test_reverse_labeled_burst_repairs_failed_create_label_post(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FieldUpdateFailingGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)
    assert processor.process(opened_event(labels=("documentation",), issue_type="Bug")) == "created"

    class RecoveringGitCode(FakeGitCode):
        pass

    recovered = RecoveringGitCode()
    recovered.created = gitcode.created
    retried = ReverseIssueSyncProcessor(cfg, state, recovered)
    retried.process(
        labeled_event(
            "documentation",
            labels=("documentation",),
            delivery_id="gh-lab-repair",
        )
    )
    assert recovered.added_labels == [("gc/repo", 1, ["documentation"])]


def test_labeled_first_repairs_failed_create_label_post_on_same_event(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """GitHub often delivers labeled before opened; a failed create POST must retry.

    created_now must not ACK the delivery when reverse_seed_labels is still empty,
    or opened is skipped and a single create-time name never reaches GitCode.
    """

    class FailOnceThenAddGitCode(FakeGitCode):
        def add_issue_labels(
            self, repo: str, number: int, labels: list[str]
        ) -> list[str]:
            self.added_labels.append((repo, number, list(labels)))
            if len(self.added_labels) == 1:
                raise RuntimeError("field enrichment failed")
            return list(labels)

    state = StateStore(tmp_path / "state.json")
    gitcode = FailOnceThenAddGitCode()
    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            labeled_event("bug", labels=("bug",), delivery_id="gh-lab-first")
        )
        == "updated"
    )
    assert gitcode.added_labels == [
        ("gc/repo", 1, ["bug"]),
        ("gc/repo", 1, ["bug"]),
    ]
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.reverse_seed_labels == ()


def test_reverse_edit_does_not_replace_gitcode_labels_from_snapshot(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """GitHub edited carries a label snapshot, but the action is title/body.

    PUTting that set would drop GitCode SIG labels that have not round-tripped
    to GitHub yet. Label changes arrive as labeled/unlabeled, not edited.
    """
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()

    action = ReverseIssueSyncProcessor(cfg, state, gitcode).process(
        edited_event(
            title="Edited title",
            body="Edited body",
            labels=("documentation", "bug"),
        )
    )

    assert action == "updated"
    assert _label_puts(gitcode) == []
    assert gitcode.added_labels == []
    assert gitcode.labels == []


def test_reverse_unlabeled_event_deletes_one_gitcode_label(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """Removing a GitHub label deletes that name only, leaving GitCode SIG labels."""
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()
    unlabeled = labeled_event(
        "bug", removed=True, labels=(), issue_type=None
    )

    action = ReverseIssueSyncProcessor(cfg, state, gitcode).process(unlabeled)

    assert action == "updated"
    assert gitcode.removed_labels == [("gc/repo", 3, "bug")]
    assert _label_puts(gitcode) == []
    assert gitcode.added_labels == []


def test_typed_event_syncs_issue_type_without_rewriting_body(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    from bot3_issue_sync.github_events import GitHubIssueTyped

    state = mapped_state(
        tmp_path,
        body_hash=hash_user_body("Unchanged body"),
        last_write_source="github",
    )
    gitcode = FakeGitCode()
    typed = GitHubIssueTyped(
        **{
            **opened_event(body="Unchanged body").__dict__,
            "issue_type": "Feature",
            "labels": ("bug",),
        }
    )

    assert ReverseIssueSyncProcessor(cfg, state, gitcode).process(typed) == "updated"
    assert any(u[2].get("issue_type") == "Feature" for u in gitcode.updated)
    assert all("body" not in u[2] for u in gitcode.updated)
    mapping = state.get_issue_by_github("gh/repo", 7)
    assert mapping is not None
    assert mapping.last_write_source == "github"
    assert mapping.body_hash == hash_user_body("Unchanged body")


def test_duplicate_delivery_is_skipped(tmp_path: Path, cfg: Bot3Config) -> None:
    """Redelivered GitHub webhooks must be idempotent on the reverse path."""
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()
    processor = ReverseIssueSyncProcessor(cfg, state, gitcode)

    assert processor.process(closed_event(delivery_id="dup-1")) == "notified"
    assert processor.process(closed_event(delivery_id="dup-1")) == "skipped"
    # No duplicate notification comment on redelivery.
    assert len(gitcode.comments) == 1


def test_configured_app_bot_edit_is_skipped(tmp_path: Path, cfg: Bot3Config) -> None:
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()
    cfg = replace(cfg, github_app_bot_login="bot3-app[bot]")

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            edited_event(actor_login="bot3-app[bot]")
        )
        == "skipped"
    )
    assert gitcode.updated == []


def test_closed_issue_posts_notification_when_reverse_state_sync_disabled(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(closed_event())
        == "notified"
    )
    assert gitcode.updated == []
    assert len(gitcode.comments) == 1
    repo, number, body = gitcode.comments[0]
    assert (repo, number) == ("gc/repo", 3)
    assert "GitHub issue gh/repo#7 was closed." in body
    # Create-echo style marker so the forward path does not re-mirror it.
    assert "source: github" in body
    assert "github_comment_id:" not in body


def test_closed_issue_updates_gitcode_state_when_reverse_state_sync_enabled(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = mapped_state(tmp_path)
    gitcode = FakeGitCode()
    cfg = replace(cfg, enable_reverse_state_sync=True)

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(closed_event())
        == "updated"
    )
    assert gitcode.updated == [("gc/repo", 3, {"state": "closed"})]
    assert gitcode.comments == []


def test_native_github_comment_creates_parent_and_gitcode_comment(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(comment_created_event())
        == "created"
    )
    assert len(gitcode.created) == 1
    assert gitcode.comments == [
        ("gc/repo", 1, gitcode.comments[0][2])
    ]
    assert "GitHub comment" in gitcode.comments[0][2]
    assert "source: github" in gitcode.comments[0][2]
    mapping = state.get_comment_by_github("gh/repo", 11)
    assert mapping is not None
    assert (mapping.gitcode_issue_number, mapping.gitcode_comment_id) == (1, "1")


def test_gitcode_comment_create_echo_is_skipped_after_parent_recovery(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = StateStore(tmp_path / "state.json")
    gitcode = FakeGitCode()
    body = format_github_comment_body(
        body="GitCode comment",
        gitcode_repo="gc/repo",
        gitcode_issue_number=3,
        gitcode_comment_id="13",
        gitcode_comment_url="https://gitcode.example/gc/repo/issues/3#note_13",
    )
    parent_body = format_github_issue_body(
        body="GitCode issue",
        gitcode_repo="gc/repo",
        gitcode_issue_id="gc-3",
        gitcode_issue_number=3,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/3",
        github_repo="gh/repo",
        github_issue_number=7,
    )

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            comment_created_event(body=parent_body, comment_body=body)
        )
        == "skipped"
    )
    assert gitcode.comments == []
    assert state.get_issue_by_github("gh/repo", 7) is not None


def test_human_github_comment_edit_updates_gitcode_comment_and_sync_meta(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = mapped_state(tmp_path)
    state.put_comment(CommentMapping("gc/repo", 3, "13", "gh/repo", 7, 11))
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            comment_edited_event(actor_login="alice", comment_body="Edited comment")
        )
        == "updated"
    )
    assert gitcode.updated_comments == [
        ("gc/repo", 13, gitcode.updated_comments[0][2])
    ]
    assert "Edited comment" in gitcode.updated_comments[0][2]
    assert "github_author: @alice" in gitcode.updated_comments[0][2]
    mapping = state.get_comment_by_github("gh/repo", 11)
    assert mapping is not None
    assert (mapping.body_hash, mapping.last_write_source) == (
        hash_user_body("Edited comment"),
        "gitcode",
    )


def test_gitcode_comment_edit_echo_is_skipped(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = mapped_state(tmp_path)
    state.put_comment(
        CommentMapping(
            "gc/repo",
            3,
            "13",
            "gh/repo",
            7,
            11,
            body_hash=hash_user_body("Our prior comment update"),
            last_write_source="github",
        )
    )
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(
            comment_edited_event(comment_body="Our prior comment update")
        )
        == "skipped"
    )
    assert gitcode.updated_comments == []


def test_github_comment_delete_skipped_when_reverse_state_sync_disabled(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = mapped_state(tmp_path)
    state.put_comment(CommentMapping("gc/repo", 3, "13", "gh/repo", 7, 11))
    gitcode = FakeGitCode()

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(comment_deleted_event())
        == "skipped"
    )
    assert gitcode.deleted_comments == []
    assert state.get_comment_by_github("gh/repo", 11) is not None


def test_github_comment_delete_removes_gitcode_when_reverse_state_sync_enabled(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    state = mapped_state(tmp_path)
    state.put_comment(CommentMapping("gc/repo", 3, "13", "gh/repo", 7, 11))
    gitcode = FakeGitCode()
    cfg = replace(cfg, enable_reverse_state_sync=True)

    assert (
        ReverseIssueSyncProcessor(cfg, state, gitcode).process(comment_deleted_event())
        == "deleted"
    )
    assert gitcode.deleted_comments == [("gc/repo", 13)]
    assert state.get_comment_by_github("gh/repo", 11) is None
    assert state.get_comment("gc/repo", 3, "13") is None


def test_reverse_create_stamps_field_storm_before_enrichment(
    tmp_path: Path, cfg: Bot3Config
) -> None:
    """field_write_at must exist before slow type/label PATCH (GC webhooks race)."""
    from bot3_issue_sync.field_sync import issue_field_fingerprint

    snapshots: list[tuple[str, str]] = []

    class ObservingGitCode(FakeGitCode):
        def update_issue(self, repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
            mapping = store.get_issue(repo, number)
            snapshots.append(
                (
                    (mapping.field_hash if mapping else ""),
                    (mapping.field_write_at if mapping else ""),
                )
            )
            return super().update_issue(repo, number, **kwargs)

    store = StateStore(tmp_path / "state.json")
    gitcode = ObservingGitCode()
    ReverseIssueSyncProcessor(cfg, store, gitcode).process(
        opened_event(labels=("bug",), issue_type="Bug-Report")
    )

    assert snapshots, "enrichment should PATCH the new GitCode issue"
    field_hash, field_write_at = snapshots[0]
    assert field_write_at
    assert field_hash == issue_field_fingerprint(
        labels=["bug"], priority=None, issue_type="Bug-Report"
    )
    mapping = store.get_issue("gc/repo", 1)
    assert mapping is not None
    assert mapping.field_write_at
