from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bot3_issue_sync.config import Bot3Config
from bot3_issue_sync.events import (
    IssueClosed,
    IssueOpened,
    IssueReopened,
    IssueUpdated,
)
from bot3_issue_sync.echo import hash_user_body
from bot3_issue_sync.metadata import (
    ISSUE_META_START,
    format_github_issue_body,
    format_gitcode_issue_body,
)
from bot3_issue_sync.processor import IssueSyncProcessor
from bot3_issue_sync.state import IssueMapping, StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases


class FakeGH:
    def __init__(self) -> None:
        self.created: list[tuple[str, str, str]] = []
        self.updated: list[tuple[str, int, dict[str, Any]]] = []
        self.issues: list[dict[str, Any]] = []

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
        return list(self.issues)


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


def test_creates_closed_gitcode_issue_as_closed_on_github(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    event = IssueUpdated(**{**opened_event().__dict__, "gitcode_closed": True})

    assert processor.process(event) == "created"
    assert len(fake_gh.created) == 1
    assert any(
        repo == "gh/repo" and number == 1 and kwargs.get("state") == "closed"
        for repo, number, kwargs in fake_gh.updated
    )


def test_concurrent_create_only_creates_one_github_issue(
    tmp_path: Path, cfg: Bot3Config,
) -> None:
    import threading

    state = StateStore(tmp_path / "state.json")
    gh = FakeGH()
    processor = IssueSyncProcessor(cfg, state, gh)
    event = IssueUpdated(**opened_event().__dict__)
    errors: list[BaseException] = []

    def run() -> None:
        try:
            processor.process(event)
        except BaseException as exc:  # pragma: no cover - test harness
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not errors
    assert len(gh.created) == 1
    assert state.get_issue("gc/repo", 7) is not None


def test_concurrent_create_loser_still_applies_fields(
    tmp_path: Path, cfg: Bot3Config,
) -> None:
    """Lock early-return must still write the loser's labels/type/priority.

    Reproduces: IssueOpened creates with empty fields, then a concurrent
    IssueUpdated (label bot) enters ``_create_issue``, finds the mapping, and
    previously returned without applying its fields.
    """
    import threading

    state = StateStore(tmp_path / "state.json")
    gh = FakeGH()
    processor = IssueSyncProcessor(cfg, state, gh)
    open_event = opened_event()
    update_event = IssueUpdated(
        **{
            **opened_event().__dict__,
            "labels": ("sig/jiuwenswarm",),
            "priority": "一般",
            "issue_type": "Bug-Report",
        }
    )
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def run_open() -> None:
        try:
            barrier.wait(timeout=5)
            processor.process(open_event)
        except BaseException as exc:  # pragma: no cover - test harness
            errors.append(exc)

    def run_update() -> None:
        try:
            barrier.wait(timeout=5)
            processor.process(update_event)
        except BaseException as exc:  # pragma: no cover - test harness
            errors.append(exc)

    threads = [
        threading.Thread(target=run_open),
        threading.Thread(target=run_update),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not errors
    assert len(gh.created) == 1
    field_updates = [kw for _, _, kw in gh.updated if "labels" in kw]
    assert any(
        "sig/jiuwenswarm" in (kw.get("labels") or [])
        and kw.get("type") == "Bug-Report"
        for kw in field_updates
    ), field_updates


def test_create_issue_early_return_applies_update_fields(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Sequential: create then another create-path update must apply fields."""
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    assert processor.process(opened_event()) == "created"
    event = IssueUpdated(
        **{
            **opened_event().__dict__,
            "labels": ("api",),
            "priority": "严重",
            "issue_type": "缺陷",
        }
    )
    # Force the update through ``_create_issue`` early-return by calling it
    # directly after mapping exists (simulates race loser).
    mapping = processor._create_issue(event, "gh/repo")
    assert mapping.github_issue_number == 1
    field_updates = [kw for _, _, kw in fake_gh.updated if "labels" in kw]
    assert field_updates[-1]["labels"] == ["api", "priority/major"]
    assert field_updates[-1]["type"] == "缺陷"


def test_empty_open_early_return_does_not_wipe_labels(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Empty IssueOpened losing the create race must not clear applied fields."""
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    update = IssueUpdated(
        **{
            **opened_event().__dict__,
            "labels": ("api",),
            "priority": "严重",
            "issue_type": "缺陷",
        }
    )
    assert processor.process(update) == "created"
    # Simulate empty open entering ``_create_issue`` after mapping exists.
    processor._create_issue(opened_event(labels=()), "gh/repo")
    field_updates = [kw for _, _, kw in fake_gh.updated if "labels" in kw]
    assert field_updates[-1]["labels"] == ["api", "priority/major"]
    assert field_updates[-1]["type"] == "缺陷"


def test_duplicate_opened_does_not_recreate(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    event = opened_event()

    assert processor.process(event) == "created"
    assert processor.process(event) == "skipped"
    assert len(fake_gh.created) == 1


def test_duplicate_opened_with_partial_content_does_not_blank_issue(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(opened_event(title=" ", body="Existing")) == "skipped"
    assert fake_gh.updated == []
    assert fake_gh.created == []


def test_opened_with_title_only_creates_issue(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)

    assert processor.process(opened_event(body="")) == "created"
    assert fake_gh.created[0][1] == "GitCode title"


def test_github_sourced_open_without_webhook_meta_fetches_body_and_skips_create(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """GitCode opened webhooks often omit the HTML meta block.

    Without a follow-up GET, Bot3 treats the reverse-created GitCode issue as
    native and opens a second GitHub issue (the #809 storm).
    """
    echo_body = format_gitcode_issue_body(
        body="GitHub body",
        github_repo="gh/repo",
        github_issue_number=809,
        gitcode_repo="gc/repo",
        gitcode_issue_id="77",
        gitcode_issue_number=7,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/7",
    )

    class RecordingGitCode:
        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            assert (repo, number) == ("gc/repo", 7)
            return {"body": echo_body, "issue_type": "缺陷"}

    processor = IssueSyncProcessor(
        cfg,
        StateStore(tmp_path / "state.json"),
        fake_gh,
        gitcode_client=RecordingGitCode(),
    )
    assert processor.process(opened_event(body="GitHub body")) == "recovered"
    assert fake_gh.created == []
    mapping = StateStore(tmp_path / "state.json").get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.github_issue_number == 809


def test_github_sourced_issue_open_recovers_mapping_without_github_write(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = opened_event(
        body=format_gitcode_issue_body(
            body="GitHub body",
            github_repo="gh/repo",
            github_issue_number=21,
            gitcode_repo="gc/repo",
            gitcode_issue_id="77",
            gitcode_issue_number=7,
            gitcode_issue_url="https://gitcode.example/gc/repo/issues/7",
        )
    )
    state = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(event) == "recovered"
    assert fake_gh.created == []
    assert fake_gh.updated == []
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert (mapping.github_repo, mapping.github_issue_number) == ("gh/repo", 21)


def test_forward_issue_create_seeds_github_write_sync_meta(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = opened_event()
    state = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(event) == "created"
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.body_hash == hash_user_body(event.body)
    assert mapping.last_write_source == "github"
    assert mapping.last_write_at


def test_forward_edit_echo_after_reverse_write_is_skipped(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Regression I1: a GitCode webhook that is the bounce of our own reverse
    (GitHub->GitCode) write must not be mirrored back to GitHub."""
    from bot3_issue_sync.echo import hash_title

    state = StateStore(tmp_path / "state.json")
    body = "Reverse-originated body"
    title = "GitCode title"
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body(body),
            gitcode_body_hash=hash_user_body(body),
            title_hash=hash_title(title),
            last_write_source="gitcode",
        )
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{**opened_event().__dict__, "body": body, "title": title}
    )

    assert processor.process(event) == "skipped"
    assert fake_gh.updated == []
    assert fake_gh.created == []


def test_forward_skips_gitcode_body_even_when_last_write_source_is_github(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Stale GC webhook must not overwrite GH body after last_write_source flips.

    Body is known on GitCode but last write was to GitHub — skip body (keep GH
    link style). Same title → no API write at all.
    """
    from bot3_issue_sync.echo import hash_title

    gc_body = "[#1513](https://gitcode.com/openJiuwen/agent-core/issues/1513)"
    title = "Same title"
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body("openJiuwen-ai/agent-core#462"),
            github_body_hash=hash_user_body("openJiuwen-ai/agent-core#462"),
            gitcode_body_hash=hash_user_body(gc_body),
            title_hash=hash_title(title),
            last_write_source="github",
        )
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{**opened_event().__dict__, "body": gc_body, "title": title}
    )

    assert processor.process(event) == "skipped"
    assert fake_gh.updated == []


def test_forward_syncs_title_only_when_body_known_but_not_full_echo(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Title-only change on GitCode must sync even when body hash is already known."""
    from bot3_issue_sync.echo import hash_title

    body = "Unchanged body"
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body(body),
            gitcode_body_hash=hash_user_body(body),
            github_body_hash=hash_user_body(body),
            title_hash=hash_title("Old title"),
            last_write_source="github",
        )
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{**opened_event().__dict__, "body": body, "title": "New title"}
    )

    assert processor.process(event) == "updated"
    assert fake_gh.updated
    assert fake_gh.updated[-1][2] == {"title": "New title"}
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.title_hash == hash_title("New title")


def test_forward_title_only_syncs_even_on_full_echo_side(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Human title-only edit on GitCode after we last wrote GitCode must still sync."""
    from bot3_issue_sync.echo import hash_title

    body = "Unchanged body"
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body(body),
            gitcode_body_hash=hash_user_body(body),
            github_body_hash=hash_user_body(body),
            title_hash=hash_title("Old title"),
            last_write_source="gitcode",
        )
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{**opened_event().__dict__, "body": body, "title": "New title"}
    )
    assert processor.process(event) == "updated"
    assert fake_gh.updated[-1][2] == {"title": "New title"}


def test_forward_body_only_syncs_without_title_only_extra_roundtrip(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Body-only edit: one update call; echo of that write must not rewrite again."""
    from bot3_issue_sync.echo import hash_title

    title = "Same title"
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body("old"),
            gitcode_body_hash=hash_user_body("old"),
            github_body_hash=hash_user_body("old"),
            title_hash=hash_title(title),
            last_write_source="gitcode",
        )
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{**opened_event().__dict__, "body": "new body", "title": title}
    )
    assert processor.process(event) == "updated"
    assert len(fake_gh.updated) == 1
    assert "body" in fake_gh.updated[0][2]
    assert fake_gh.updated[0][2]["title"] == title
    # Bounce of the GitCode body we just recorded must not write again.
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    echo = IssueUpdated(
        **{
            **opened_event().__dict__,
            "body": "new body",
            "title": title,
        }
    )
    assert processor.process(echo) == "skipped"
    assert len(fake_gh.updated) == 1


def test_forward_priority_change_after_reverse_write_is_not_edit_echo(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Body-hash echo detection must not drop GitCode field-only edits.

    After a reverse (GitHub→GitCode) write, last_write_source=gitcode and the
    body hash still matches. A human priority change on GitCode keeps the same
    body but must still sync to GitHub as ``priority/*`` labels.
    """
    body = "Reverse-originated body"
    from bot3_issue_sync.echo import hash_title

    title = "GitCode title"
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body(body),
            gitcode_body_hash=hash_user_body(body),
            title_hash=hash_title(title),
            last_write_source="gitcode",
        )
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{
            **opened_event().__dict__,
            "body": body,
            "title": title,
            "priority": "严重",
            "labels": ("api",),
        }
    )

    assert processor.process(event) == "updated"
    assert fake_gh.updated
    field_updates = [kwargs for _, _, kwargs in fake_gh.updated if "labels" in kwargs]
    assert field_updates[-1]["labels"] == ["api", "priority/major"]
    # Field-only path must not rewrite title/body (avoids nested meta on echoes).
    assert "title" not in field_updates[-1]
    assert "body" not in field_updates[-1]
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.body_hash == hash_user_body(body)
    assert mapping.last_write_source == "gitcode"


def test_forward_update_of_github_sourced_body_does_not_nest_meta(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """Regression I1: rendering a GitHub body from GitCode content that already
    carries a ``source: github`` meta block must strip it, not nest a second."""
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    gitcode_body = format_gitcode_issue_body(
        body="Real user text",
        github_repo="gh/repo",
        github_issue_number=21,
        gitcode_repo="gc/repo",
        gitcode_issue_id="77",
        gitcode_issue_number=7,
        gitcode_issue_url="https://gitcode.example/gc/repo/issues/7",
    )
    event = IssueUpdated(**{**opened_event().__dict__, "body": gitcode_body})

    assert processor.process(event) == "updated"
    _, _, kwargs = fake_gh.updated[-1]
    body = kwargs["body"]
    assert body.count(ISSUE_META_START) == 1
    assert "source: gitcode" in body
    assert "source: github" not in body
    assert "Real user text" in body


def test_partial_update_does_not_blank_body(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(**{**opened_event().__dict__, "title": " ", "body": "Existing"})

    assert processor.process(event) == "skipped"
    assert fake_gh.updated == []


def test_close_already_closed_is_success(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(IssueClosed(**opened_event().__dict__)) == "closed"
    assert fake_gh.updated == [("gh/repo", 21, {"state": "closed"})]


def test_ambiguous_map_skips_without_creating(
    tmp_path: Path,
    cfg: Bot3Config,
    fake_gh: FakeGH,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ambiguous = Bot3Config(
        **{
            **cfg.__dict__,
            "mirror_map": MirrorMap(
                entries={
                    "gh/one": MirrorTarget("gc", "repo"),
                    "gh/two": MirrorTarget("gc", "repo"),
                }
            ),
        }
    )
    state = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(ambiguous, state, fake_gh)
    event = opened_event(delivery_id="d-ambiguous-1")

    assert processor.process(event) == "ambiguous"
    assert fake_gh.created == []
    assert "action=ambiguous" in capsys.readouterr().out
    assert state.seen_delivery("d-ambiguous-1") is False


def test_unmapped_gitcode_repo_does_not_consume_delivery(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    unmapped = Bot3Config(
        **{
            **cfg.__dict__,
            "mirror_map": MirrorMap(
                entries={"gh/other": MirrorTarget("gc", "other")}
            ),
        }
    )
    state = StateStore(tmp_path / "state.json")
    event = opened_event(delivery_id="d-gc-unmapped-1")

    assert IssueSyncProcessor(unmapped, state, fake_gh).process(event) == "unmapped"
    assert fake_gh.created == []
    assert state.seen_delivery("d-gc-unmapped-1") is False


def test_second_open_recovers_metadata_without_creating(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = opened_event()
    fake_gh.issues = [
        {
            "number": 42,
            "body": format_github_issue_body(
                body=event.body,
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_id=event.gitcode_issue_id,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_issue_url=event.html_url,
                github_repo="gh/repo",
                github_issue_number=42,
            ),
        }
    ]
    state = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(event) == "updated"
    assert fake_gh.created == []
    assert state.get_issue("gc/repo", 7).github_issue_number == 42  # type: ignore[union-attr]


def test_ambiguous_recovery_skips_without_creating_or_updating(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = opened_event()
    body = format_github_issue_body(
        body=event.body,
        gitcode_repo=event.gitcode_repo,
        gitcode_issue_id=event.gitcode_issue_id,
        gitcode_issue_number=event.gitcode_issue_number,
        gitcode_issue_url=event.html_url,
        github_repo="gh/repo",
        github_issue_number=42,
    )
    fake_gh.issues = [{"number": 42, "body": body}, {"number": 43, "body": body}]
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)

    assert processor.process(event) == "skipped"
    assert fake_gh.created == []
    assert fake_gh.updated == []


def test_recovery_ignores_malformed_metadata_and_uses_later_match(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = opened_event()
    fake_gh.issues = [
        {"number": 41, "body": "<!-- bot3-issue-sync-meta\nmissing end"},
        {
            "number": 42,
            "body": format_github_issue_body(
                body=event.body,
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_id=event.gitcode_issue_id,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_issue_url=event.html_url,
                github_repo="gh/repo",
                github_issue_number=42,
            ),
        },
    ]
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)

    assert processor.process(event) == "updated"
    assert fake_gh.created == []
    assert fake_gh.updated[0][1] == 42


def test_recovery_does_not_match_issue_url_prefix(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    event = opened_event()
    fake_gh.issues = [
        {
            "number": 42,
            "body": "Source URL: https://gitcode.example/gc/repo/issues/70",
        }
    ]
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)

    assert processor.process(event) == "created"
    assert fake_gh.created != []
    assert fake_gh.updated[0][1] == 1


def test_recovery_matches_former_gitcode_repo_without_url_equality(
    tmp_path: Path, fake_gh: FakeGH
) -> None:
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
    event = opened_event(
        gitcode_repo="gc/new",
        html_url="https://gitcode.example/gc/new/issues/7",
    )
    fake_gh.issues = [
        {
            "number": 42,
            "body": format_github_issue_body(
                body=event.body,
                gitcode_repo="gc/old",
                gitcode_issue_id=event.gitcode_issue_id,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_issue_url="https://gitcode.example/gc/old/issues/7",
                github_repo="gh/new",
                github_issue_number=42,
            ),
        }
    ]
    state = StateStore(tmp_path / "state.json", mirror_map=cfg.mirror_map)
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(event) == "updated"
    assert fake_gh.created == []
    mapping = state.get_issue("gc/new", 7)
    assert mapping is not None
    assert mapping.github_issue_number == 42


def test_reopen_when_enabled(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(IssueReopened(**opened_event().__dict__)) == "reopened"
    assert fake_gh.updated == [("gh/repo", 21, {"state": "open"})]


def test_opened_event_syncs_labels_priority_and_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    event = opened_event(labels=("api",), priority="严重", issue_type="缺陷")

    assert processor.process(event) == "created"
    # Post-create rewrite carries body plus mirrored fields.
    _, _, kwargs = fake_gh.updated[-1]
    assert kwargs["labels"] == ["api", "priority/major"]
    assert kwargs["type"] == "缺陷"


def test_updated_event_replaces_labels_and_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{
            **opened_event().__dict__,
            "labels": (),
            "priority": None,
            "issue_type": "需求",
        }
    )

    assert processor.process(event) == "updated"
    _, number, kwargs = fake_gh.updated[-1]
    assert number == 21
    # GitCode is authoritative: empty label set clears GitHub labels.
    assert kwargs["labels"] == []
    assert kwargs["type"] == "需求"
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.body_hash == hash_user_body(event.body)
    assert mapping.last_write_source == "github"
    assert mapping.last_write_at


def test_unknown_native_type_falls_back_to_update_without_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """A 422 on native issue type must not break body/label sync."""
    import httpx

    original_update = fake_gh.update_issue

    def strict_update(repo: str, number: int, **kwargs: Any) -> dict[str, Any]:
        if "type" in kwargs:
            request = httpx.Request("PATCH", "https://api.github.com/x")
            raise httpx.HTTPStatusError(
                "422",
                request=request,
                response=httpx.Response(422, request=request),
            )
        return original_update(repo, number, **kwargs)

    fake_gh.update_issue = strict_update  # type: ignore[method-assign]
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{**opened_event().__dict__, "labels": ("api",), "issue_type": "bug"}
    )

    assert processor.process(event) == "updated"
    _, number, kwargs = fake_gh.updated[-1]
    assert number == 21
    assert kwargs["labels"] == ["api"]
    assert "type" not in kwargs


def test_event_without_field_data_does_not_touch_labels(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert processor.process(IssueUpdated(**opened_event().__dict__)) == "updated"
    _, _, kwargs = fake_gh.updated[-1]
    assert "labels" not in kwargs
    assert "type" not in kwargs


def test_halts_update_when_mapped_issue_becomes_security_bug(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    event = IssueUpdated(
        **{
            **opened_event(
                issue_type="Security-Bug",
                title="now secret",
                body="secret body",
            ).__dict__
        }
    )

    assert processor.process(event) == "updated"
    # Type still synced; title/body must not be.
    assert fake_gh.updated == [("gh/repo", 21, {"type": "Security-Bug"})]
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.security_sync_halted is True


def test_sticky_halt_skips_later_updates_without_gitcode_fetch(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping("gc/repo", 7, "gh/repo", 21, security_sync_halted=True)
    )

    class CountingGitCode:
        calls = 0

        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            type(self).calls += 1
            raise AssertionError("halt path must not fetch GitCode")

    CountingGitCode.calls = 0
    processor = IssueSyncProcessor(
        cfg, state, fake_gh, gitcode_client=CountingGitCode()
    )
    # Ambiguous webhook (no type / hole): sticky flag keeps content halted.
    event = IssueUpdated(
        **{
            **opened_event(
                issue_type=None,
                security_hole=None,
                title="still secret",
                body="still secret body",
            ).__dict__
        }
    )

    assert processor.process(event) == "updated"
    assert CountingGitCode.calls == 0
    # No title/body write; type unknown so no type write either.
    assert fake_gh.updated == []


def test_resume_sync_when_webhook_clears_security_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping("gc/repo", 7, "gh/repo", 21, security_sync_halted=True)
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    event = IssueUpdated(
        **{
            **opened_event(
                issue_type="需求",
                security_hole=False,
                title="back to normal",
                body="public body",
            ).__dict__
        }
    )

    assert processor.process(event) == "updated"
    assert any("back to normal" in str(item) for item in fake_gh.updated) or any(
        kwargs.get("title") == "back to normal" for _, _, kwargs in fake_gh.updated
    )
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.security_sync_halted is False


def test_halts_update_when_mapped_issue_becomes_confidential(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    # Confidential arrives via webhook security_hole (from visibility_reason).
    event = IssueUpdated(
        **{
            **opened_event(
                issue_type="需求",
                security_hole=True,
                title="now private",
                body="private body",
            ).__dict__
        }
    )

    assert processor.process(event) == "updated"
    assert fake_gh.updated == [("gh/repo", 21, {"type": "需求"})]
    mapping = state.get_issue("gc/repo", 7)
    assert mapping is not None
    assert mapping.security_sync_halted is True


def test_close_still_syncs_for_security_issue(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    state = StateStore(tmp_path / "state.json")
    state.put_issue(IssueMapping("gc/repo", 7, "gh/repo", 21))
    processor = IssueSyncProcessor(cfg, state, fake_gh)

    assert (
        processor.process(
            IssueClosed(**opened_event(issue_type="Security-Bug").__dict__)
        )
        == "closed"
    )
    assert fake_gh.updated == [("gh/repo", 21, {"state": "closed"})]
    assert state.get_issue("gc/repo", 7) is not None


def test_skips_create_for_confidential_issue_hook_without_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    # Confidential Issue Hook often has confidential=true but no issue_type.
    event = opened_event(issue_type=None, security_hole=True)

    assert processor.process(event) == "skipped"
    assert fake_gh.created == []


def test_skips_create_for_security_bug_issue_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    event = opened_event(issue_type="Security-Bug", delivery_id="d-sec-1")

    assert processor.process(event) == "skipped"
    assert fake_gh.created == []


def test_skips_create_for_security_hole_flag(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    event = opened_event(issue_type="需求", security_hole=True)

    assert processor.process(event) == "skipped"
    assert fake_gh.created == []


def test_skips_create_when_visibility_confidential_from_api(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    class FakeGitCode:
        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            return {
                "issue_type": "需求",
                "visibility_reason": "confidential",
                "state": "open",
            }

    processor = IssueSyncProcessor(
        cfg,
        StateStore(tmp_path / "state.json"),
        fake_gh,
        gitcode_client=FakeGitCode(),
    )

    assert processor.process(opened_event(issue_type=None)) == "skipped"
    assert fake_gh.created == []


def test_skips_create_for_chinese_security_issue_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    event = opened_event(issue_type="安全漏洞")

    assert processor.process(event) == "skipped"
    assert fake_gh.created == []


def test_skips_create_from_update_for_security_bug(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    processor = IssueSyncProcessor(cfg, StateStore(tmp_path / "state.json"), fake_gh)
    event = IssueUpdated(
        **{**opened_event(issue_type="security-bug").__dict__}
    )

    assert processor.process(event) == "skipped"
    assert fake_gh.created == []


class _FakeGitCodeTypeLookup:
    def __init__(self, issue_type: str) -> None:
        self.issue_type = issue_type
        self.calls: list[tuple[str, int]] = []

    def get_issue(self, repo: str, number: int) -> dict[str, Any]:
        self.calls.append((repo, number))
        return {
            "issue_type": self.issue_type,
            "issue_type_detail": {"title": self.issue_type, "id": 1},
        }


def test_skips_create_when_type_fetched_from_gitcode_api(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    gitcode = _FakeGitCodeTypeLookup("Security-Bug")
    processor = IssueSyncProcessor(
        cfg, StateStore(tmp_path / "state.json"), fake_gh, gitcode_client=gitcode
    )
    # Open webhooks often omit issue_type — look up before creating.
    event = opened_event(issue_type=None)

    assert processor.process(event) == "skipped"
    assert fake_gh.created == []
    assert gitcode.calls == [("gc/repo", 7)]


def test_defers_create_when_type_lookup_fails_and_webhook_has_no_type(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    class FailingGitCode:
        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            raise RuntimeError("gitcode unavailable")

    store = StateStore(tmp_path / "state.json")
    processor = IssueSyncProcessor(
        cfg,
        store,
        fake_gh,
        gitcode_client=FailingGitCode(),
    )

    event = opened_event(issue_type=None, delivery_id="d-defer-1")
    assert processor.process(event) == "deferred"
    assert fake_gh.created == []
    assert store.seen_delivery("d-defer-1") is False


def test_rate_limit_on_type_lookup_raises_instead_of_defer(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    import httpx

    from bot3_issue_sync.gitcode_client import is_gitcode_rate_limited

    request = httpx.Request("GET", "https://api.gitcode.com/api/v5/repos/gc/repo/issues/7")
    payload = {
        "error_code": 429,
        "error_message": "429 The number of times the user invokes this API is too large.",
    }
    response = httpx.Response(500, json=payload, request=request)
    quota = httpx.HTTPStatusError(
        f"500 body={payload!r}", request=request, response=response
    )
    assert is_gitcode_rate_limited(quota) is True

    class QuotaGitCode:
        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            raise quota

    processor = IssueSyncProcessor(
        cfg,
        StateStore(tmp_path / "state.json"),
        fake_gh,
        gitcode_client=QuotaGitCode(),
    )
    with pytest.raises(httpx.HTTPStatusError):
        processor.process(opened_event(issue_type=None, delivery_id="d-quota-1"))
    assert fake_gh.created == []


def test_rate_limit_on_enrich_does_not_fail_create_when_webhook_type_is_safe(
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
        calls = 0

        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            type(self).calls += 1
            raise quota

    QuotaGitCode.calls = 0
    processor = IssueSyncProcessor(
        cfg,
        StateStore(tmp_path / "state.json"),
        fake_gh,
        gitcode_client=QuotaGitCode(),
    )
    assert processor.process(opened_event(issue_type="需求")) == "created"
    assert len(fake_gh.created) == 1
    assert QuotaGitCode.calls == 2


def test_create_proceeds_when_lookup_fails_but_webhook_type_is_safe(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    class FailingGitCode:
        calls = 0

        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            type(self).calls += 1
            raise RuntimeError("gitcode unavailable")

    FailingGitCode.calls = 0
    processor = IssueSyncProcessor(
        cfg,
        StateStore(tmp_path / "state.json"),
        fake_gh,
        gitcode_client=FailingGitCode(),
    )

    assert processor.process(opened_event(issue_type="需求")) == "created"
    assert len(fake_gh.created) == 1
    # Prefetch failed; enrich retries once more (still fails) — no GitHub leak.
    assert FailingGitCode.calls == 2


def test_create_reuses_prefetched_detail_for_enrich(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    class CountingGitCode:
        def __init__(self) -> None:
            self.calls = 0

        def get_issue(self, repo: str, number: int) -> dict[str, Any]:
            self.calls += 1
            return {
                "labels": [{"name": "api"}],
                "issue_type": "需求",
                "issue_type_detail": {"title": "需求", "id": 1},
                "state": "open",
            }

    gitcode = CountingGitCode()
    processor = IssueSyncProcessor(
        cfg, StateStore(tmp_path / "state.json"), fake_gh, gitcode_client=gitcode
    )

    assert processor.process(opened_event()) == "created"
    assert len(fake_gh.created) == 1
    assert gitcode.calls == 1
    field_updates = [kw for _, _, kw in fake_gh.updated if "labels" in kw]
    assert field_updates[-1]["labels"] == ["api"]
    assert field_updates[-1]["type"] == "需求"


def test_forward_skips_stale_gitcode_default_fields_during_storm(
    tmp_path: Path, cfg: Bot3Config, fake_gh: FakeGH
) -> None:
    """GitHub #3052: GC default Experience-Feedback must not wipe bug/type.

    After GH→GC create, GitCode often webhooks an incomplete snapshot (default
    type + unspecified priority, no ordinary labels) before our type/label
    PATCH lands. That update must not replace GitHub fields — even when the
    body does not hash-match (non-echo path).
    """
    from datetime import datetime, timezone

    from bot3_issue_sync.echo import hash_title
    from bot3_issue_sync.field_sync import issue_field_fingerprint

    body = "User bug report"
    intended = issue_field_fingerprint(
        labels=["bug"], priority=None, issue_type="Bug-Report"
    )
    state = StateStore(tmp_path / "state.json")
    state.put_issue(
        IssueMapping(
            "gc/repo",
            7,
            "gh/repo",
            21,
            body_hash=hash_user_body(body),
            gitcode_body_hash=hash_user_body(body),
            github_body_hash=hash_user_body(body),
            title_hash=hash_title("GitHub title"),
            last_write_source="gitcode",
            field_hash=intended,
            field_write_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    processor = IssueSyncProcessor(cfg, state, fake_gh)
    # Body differs → not an edit-echo; still a create-storm field snapshot.
    event = IssueUpdated(
        **{
            **opened_event().__dict__,
            "title": "GitHub title",
            "body": body + "\n<!-- gitcode wrap -->",
            "labels": (),
            "priority": "1",
            "issue_type": "Experience-Feedback",
        }
    )

    processor.process(event)
    field_updates = [
        kw for _, _, kw in fake_gh.updated if "labels" in kw or "type" in kw
    ]
    assert field_updates == []
