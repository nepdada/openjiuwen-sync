#!/usr/bin/env python3
"""Wrapper: run Bot 2 comment-sync probe from repo root.

Example (dry-run, human table)::

    PYTHONPATH=.:GitCode-API python bot2/scripts/probe_comment_sync.py \\
      --github-repo openJiuwen-ai/agent-core --github-pr 15 \\
      --gitcode-owner openJiuwen --gitcode-repo agent-core --gitcode-mr 1854 \\
      --mode blacklist --human

Write one comment by GitCode id, then undo for re-test::

    # preview full body for comment 178494252
    ... --comment-id 178494252

    # post only that comment (auto-includes parent if you pass a reply id)
    ... --comment-id 178494252 --write

    # delete probe copy from GitHub and clear probe state
    ... --comment-id 178494252 --undo

    # rewrite after undo (or use --force to delete+rewrite in one step)
    ... --comment-id 178494252 --write --force

Or via installed module::

    python -m bot2_ci_writeback probe-comments ...
"""

from __future__ import annotations

from bot2_ci_writeback.comment_sync_probe import main

if __name__ == "__main__":
    raise SystemExit(main())
