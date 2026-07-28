"""Thin wrappers around shared Bot4 PR sync metadata helpers."""

from __future__ import annotations

from shared.bot4_pr_sync import (
    BOT4_META_START,
    BOT4_SCHEMA_VERSION,
    DEFAULT_BOT4_BRANCH_PREFIX,
    SYNC_MANAGED_LABEL,
    Bot4PrSyncMeta,
    bot4_branch_name,
    bot4_managed_body_equivalent,
    format_bot4_meta,
    has_bot4_meta,
    parse_bot4_meta,
    strip_bot4_meta,
    upsert_bot4_meta,
)

__all__ = [
    "BOT4_META_START",
    "BOT4_SCHEMA_VERSION",
    "DEFAULT_BOT4_BRANCH_PREFIX",
    "SYNC_MANAGED_LABEL",
    "Bot4PrSyncMeta",
    "bot4_branch_name",
    "bot4_managed_body_equivalent",
    "format_bot4_meta",
    "has_bot4_meta",
    "parse_bot4_meta",
    "strip_bot4_meta",
    "upsert_bot4_meta",
]
