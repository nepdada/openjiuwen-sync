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
        )
    )
    store.save()
    raw = json.loads(path.read_text())
    assert "gc/r#1" in raw["issues"]
    assert raw["issue_id_index"]["gc/r#9"] == "gc/r#1"
    reloaded = StateStore(path)
    assert reloaded.get_issue("gc/r", 1).github_issue_number == 10
    assert reloaded.get_issue_by_id("gc/r", "9").gitcode_issue_number == 1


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
