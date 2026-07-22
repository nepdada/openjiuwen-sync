"""Cross-process safety for bot1 JSON state (flock)."""

from __future__ import annotations

import time
from multiprocessing import Process, Queue
from pathlib import Path

from bot1_pr_mirror.models.state import MirrorSyncRecord
from bot1_pr_mirror.state.json_file import JsonFileStateStore


def _record(state_key: str, github_pr: int) -> MirrorSyncRecord:
    return MirrorSyncRecord(
        state_key=state_key,
        github_pr=github_pr,
        github_repo="acme/demo",
        mirror_branch=f"github-pr-{github_pr}",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=github_pr,
        last_head_sha="abc",
    )


class _SlowWriteStore(JsonFileStateStore):
    """Widen the RMW race window so missing flock would lose updates."""

    def _write_unlocked(self, data: dict) -> None:
        time.sleep(0.05)
        super()._write_unlocked(data)


def _upsert_worker(path: str, state_key: str, github_pr: int, ready: Queue, go: Queue) -> None:
    store = _SlowWriteStore(Path(path))
    ready.put("ready")
    go.get()
    store.upsert_sync(_record(state_key, github_pr))


def test_concurrent_upserts_from_two_processes_preserve_both(tmp_path: Path) -> None:
    path = tmp_path / "bot1-state.json"
    # Prime the file so both workers open an existing store.
    JsonFileStateStore(path)

    ready: Queue = Queue()
    go: Queue = Queue()
    workers = [
        Process(
            target=_upsert_worker,
            args=(str(path), "acme/demo#1", 1, ready, go),
        ),
        Process(
            target=_upsert_worker,
            args=(str(path), "acme/demo#2", 2, ready, go),
        ),
    ]
    for worker in workers:
        worker.start()
    ready.get()
    ready.get()
    go.put("go")
    go.put("go")
    for worker in workers:
        worker.join(timeout=10)
        assert worker.exitcode == 0

    store = JsonFileStateStore(path)
    keys = {item.state_key for item in store.list_active_syncs()}
    assert keys == {"acme/demo#1", "acme/demo#2"}
    assert (path.with_suffix(path.suffix + ".lock")).is_file()
