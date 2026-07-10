"""SHA normalization helpers."""

from __future__ import annotations


def normalize_sha(sha: str) -> str:
    return (sha or "").strip().lower()
