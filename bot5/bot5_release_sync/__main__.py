"""CLI: one-shot GitCode → GitHub release sync (CronJob entrypoint)."""

from __future__ import annotations

import sys

from bot5_release_sync.sync_releases import main


if __name__ == "__main__":
    raise SystemExit(main())
