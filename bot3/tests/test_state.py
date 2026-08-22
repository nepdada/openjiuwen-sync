import json

import pytest
from pathlib import Path
from threading import Barrier, Thread

import bot3_issue_sync.state as state_module
from bot3_issue_sync.state import (
    CommentMapping,
    IssueMapping,
    StateCorruptedError,
    StateStore,
)


def test_load_missing_file_empty(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot3-issue-state.json")
    assert store.get_issue("gc/r", 1) is None


def test_put_issue_refuses_to_rebind_gitcode_key_to_another_github_issue(
    tmp_path: Path,
) -> None:
    """A GitCode mirror must not be stolen from the GitHub issue it belongs to.

    Forward create and reverse create race on the same key; a silent rebind
    leaves the original GitHub issue unmapped, which re-triggers reverse create
    (agent-core#809).
    """
    store = StateStore(tmp_path / "bot3-issue-state.json")
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1597,
            github_repo="gh/r",
            github_issue_number=809,
        )
    )
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1597,
            github_repo="gh/r",
            github_issue_number=810,
        )
    )

    assert store.get_issue("gc/r", 1597).github_issue_number == 809
    assert store.get_issue_by_github("gh/r", 809) is not None
    assert store.get_issue_by_github("gh/r", 810) is None


def test_reverse_create_inflight_survives_reload_and_clears_on_put(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    store.mark_reverse_create_inflight("gh/r", 809)
    store.save()

    raw = json.loads(path.read_text())
    assert "gh/r#809" in raw["reverse_create_inflight"]

    reloaded = StateStore(path)
    assert reloaded.has_reverse_create_inflight("gh/r", 809) is True

    reloaded.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1643,
            github_repo="gh/r",
            github_issue_number=809,
        )
    )
    reloaded.save()
    assert StateStore(path).has_reverse_create_inflight("gh/r", 809) is False


def test_put_issue_roundtrip_atomic(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_id="9",
            gitcode_issue_number=1,
            github_repo="gh/r",
            github_issue_number=10,
            security_sync_halted=True,
        )
    )
    store.save()
    raw = json.loads(path.read_text())
    assert "gc/r#1" in raw["issues"]
    assert raw["issues"]["gc/r#1"]["security_sync_halted"] is True
    assert raw["issue_id_index"]["gc/r#9"] == "gc/r#1"
    reloaded = StateStore(path)
    assert reloaded.get_issue("gc/r", 1).github_issue_number == 10
    assert reloaded.get_issue("gc/r", 1).security_sync_halted is True
    assert reloaded.get_issue_by_id("gc/r", "9").gitcode_issue_number == 1


def test_loads_legacy_issue_mapping_without_security_flag(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "gc/r#1": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": 1,
                        "github_repo": "gh/r",
                        "github_issue_number": 10,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    store = StateStore(path)
    mapping = store.get_issue("gc/r", 1)
    assert mapping is not None
    assert mapping.security_sync_halted is False


def test_corrupt_state_fails_loudly(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(StateCorruptedError):
        StateStore(path)


def test_put_comment_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    store.put_comment(
        CommentMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            gitcode_comment_id="c42",
            github_repo="gh/r",
            github_issue_number=10,
            github_comment_id=99,
        )
    )
    store.save()
    raw = json.loads(path.read_text())
    assert "gc/r#1#c42" in raw["comments"]
    reloaded = StateStore(path)
    comment = reloaded.get_comment("gc/r", 1, "c42")
    assert comment is not None
    assert comment.github_comment_id == 99


def test_delivery_ids_bounded(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    for i in range(2005):
        store.mark_delivery(f"delivery-{i}")
    store.save()
    reloaded = StateStore(path)
    assert reloaded.seen_delivery("delivery-0") is False
    assert reloaded.seen_delivery("delivery-4") is False
    assert reloaded.seen_delivery("delivery-2004") is True
    raw = json.loads(path.read_text())
    assert len(raw["processed_deliveries"]) == 2000


def test_concurrent_saves_use_distinct_temporary_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    store.put_issue(
        IssueMapping("gc/r", 1, "gh/r", 10)
    )
    barrier = Barrier(2)
    original_replace = state_module.os.replace

    def replace_after_both_writes(source: str | Path, destination: str | Path) -> None:
        if Path(source).name == f"{path.stem}.tmp":
            barrier.wait()
        original_replace(source, destination)

    monkeypatch.setattr(state_module.os, "replace", replace_after_both_writes)
    errors: list[BaseException] = []

    def save() -> None:
        try:
            store.save()
        except BaseException as exc:
            errors.append(exc)

    first = Thread(target=save)
    second = Thread(target=save)
    first.start()
    second.start()
    first.join()
    second.join()

    assert errors == []
    assert json.loads(path.read_text())["issues"]["gc/r#1"]["github_issue_number"] == 10


def test_get_issue_by_github_after_put(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    mapping = IssueMapping(
        gitcode_repo="gc/r",
        gitcode_issue_number=1,
        github_repo="gh/r",
        github_issue_number=10,
    )
    store.put_issue(mapping)
    store.save()
    assert store.get_issue_by_github("gh/r", 10) == mapping
    assert store.get_issue_by_github("gh/r", 99) is None


def test_get_comment_by_github_after_put(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    mapping = CommentMapping(
        gitcode_repo="gc/r",
        gitcode_issue_number=1,
        gitcode_comment_id="c42",
        github_repo="gh/r",
        github_issue_number=10,
        github_comment_id=99,
    )
    store.put_comment(mapping)
    store.save()
    assert store.get_comment_by_github("gh/r", 99) == mapping
    assert store.get_comment_by_github("gh/r", 1) is None


def test_github_indexes_persisted_in_json(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    store.put_issue(
        IssueMapping("gc/r", 1, "gh/r", 10, gitcode_issue_id="9")
    )
    store.put_comment(
        CommentMapping("gc/r", 1, "c42", "gh/r", 10, 99)
    )
    store.save()
    raw = json.loads(path.read_text())
    assert raw["github_issue_index"]["gh/r#10"] == "gc/r#1"
    assert raw["github_comment_index"]["gh/r#99"] == "gc/r#1#c42"


def test_sync_meta_fields_persist_and_reload(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            github_repo="gh/r",
            github_issue_number=10,
            body_hash="v1:abc",
            last_write_source="github",
            last_write_at="2026-07-20T12:00:00+00:00",
        )
    )
    store.put_comment(
        CommentMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            gitcode_comment_id="c42",
            github_repo="gh/r",
            github_issue_number=10,
            github_comment_id=99,
            body_hash="v1:def",
            last_write_source="gitcode",
            last_write_at="2026-07-20T12:01:00+00:00",
        )
    )
    store.save()
    raw = json.loads(path.read_text())
    assert raw["issues"]["gc/r#1"]["body_hash"] == "v1:abc"
    assert raw["issues"]["gc/r#1"]["last_write_source"] == "github"
    assert raw["comments"]["gc/r#1#c42"]["body_hash"] == "v1:def"
    reloaded = StateStore(path)
    issue = reloaded.get_issue("gc/r", 1)
    assert issue is not None
    assert issue.body_hash == "v1:abc"
    assert issue.last_write_source == "github"
    assert issue.last_write_at == "2026-07-20T12:00:00+00:00"
    comment = reloaded.get_comment("gc/r", 1, "c42")
    assert comment is not None
    assert comment.body_hash == "v1:def"
    assert comment.last_write_source == "gitcode"


def test_set_issue_sync_meta_updates_mapping(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    store = StateStore(path)
    store.put_issue(IssueMapping("gc/r", 1, "gh/r", 10))
    store.set_issue_sync_meta(
        "gc/r",
        1,
        body_hash="v1:hash",
        last_write_source="github",
        last_write_at="2026-07-20T12:00:00+00:00",
    )
    issue = store.get_issue("gc/r", 1)
    assert issue is not None
    assert issue.body_hash == "v1:hash"
    assert issue.last_write_source == "github"
    assert issue.last_write_at == "2026-07-20T12:00:00+00:00"


def test_backward_compatible_load_missing_indexes_and_sync_meta(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "gc/r#1": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": 1,
                        "github_repo": "gh/r",
                        "github_issue_number": 10,
                        "gitcode_issue_id": "",
                        "github_issue_node_id": "",
                        "created_at": "",
                        "updated_at": "",
                        "last_synced_gitcode_updated_at": "",
                    }
                },
                "issue_id_index": {},
                "comments": {
                    "gc/r#1#c42": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": 1,
                        "gitcode_comment_id": "c42",
                        "github_repo": "gh/r",
                        "github_issue_number": 10,
                        "github_comment_id": 99,
                        "created_at": "",
                        "updated_at": "",
                        "last_synced_gitcode_updated_at": "",
                    }
                },
                "processed_deliveries": [],
            }
        ),
        encoding="utf-8",
    )
    store = StateStore(path)
    issue = store.get_issue("gc/r", 1)
    assert issue is not None
    assert issue.body_hash == ""
    assert issue.last_write_source == ""
    assert issue.last_write_at == ""
    assert store.get_issue_by_github("gh/r", 10) == issue
    comment = store.get_comment("gc/r", 1, "c42")
    assert comment is not None
    assert comment.body_hash == ""
    assert store.get_comment_by_github("gh/r", 99) == comment
