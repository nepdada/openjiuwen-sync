"""Cross-process flock safety for Bot3 state."""

from __future__ import annotations

import time
from multiprocessing import Process, Queue
from pathlib import Path

from bot3_issue_sync.state import IssueMapping, StateStore


class _SlowSaveStore(StateStore):
    def _write_unlocked(self, state) -> None:  # type: ignore[no-untyped-def]
        time.sleep(0.05)
        super()._write_unlocked(state)


def _worker(path: str, gitcode_n: int, github_n: int, ready: Queue, go: Queue) -> None:
    store = _SlowSaveStore(Path(path), reload_on_save=True)
    store.put_issue(
        IssueMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_issue_number=gitcode_n,
            github_repo="openJiuwen-ai/test-sync",
            github_issue_number=github_n,
            gitcode_issue_id=str(gitcode_n),
        )
    )
    ready.put("ready")
    go.get()
    store.save()


def test_concurrent_saves_from_two_processes_preserve_both(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    StateStore(path, reload_on_save=True).save()

    ready: Queue = Queue()
    go: Queue = Queue()
    workers = [
        Process(target=_worker, args=(str(path), 20, 62, ready, go)),
        Process(target=_worker, args=(str(path), 21, 63, ready, go)),
    ]
    for worker in workers:
        worker.start()
    ready.get()
    ready.get()
    go.put("go")
    go.put("go")
    for worker in workers:
        worker.join(timeout=15)
        assert worker.exitcode == 0

    store = StateStore(path)
    assert store.get_issue_by_github("openJiuwen-ai/test-sync", 62) is not None
    assert store.get_issue_by_github("openJiuwen-ai/test-sync", 63) is not None
    assert store.get_issue("openJiuwen/test-sync", 20) is not None
    assert store.get_issue("openJiuwen/test-sync", 21) is not None
    assert path.with_suffix(path.suffix + ".lock").is_file()
