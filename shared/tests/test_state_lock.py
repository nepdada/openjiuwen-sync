"""Tests for cross-process state file locking."""

from __future__ import annotations

import json
import multiprocessing
from pathlib import Path

from shared.state_lock import exclusive_file_lock


def _worker_increment(path_str: str, times: int) -> None:
    path = Path(path_str)
    for _ in range(times):
        with exclusive_file_lock(path):
            raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"n": 0}
            raw["n"] = int(raw.get("n") or 0) + 1
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(raw), encoding="utf-8")
            tmp.replace(path)


def test_exclusive_file_lock_serializes_multiprocess_rmw(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"n": 0}), encoding="utf-8")
    procs = [
        multiprocessing.Process(target=_worker_increment, args=(str(path), 25))
        for _ in range(4)
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=30)
        assert proc.exitcode == 0
    assert json.loads(path.read_text(encoding="utf-8"))["n"] == 100
