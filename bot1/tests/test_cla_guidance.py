"""Tests for CLA guidance comment body."""

from __future__ import annotations

from bot1_pr_mirror.cla_guidance import (
    CLA_GUIDANCE_MARKER,
    build_cla_guidance_comment,
)


def test_build_cla_guidance_comment_mentions_author_and_marker() -> None:
    body = build_cla_guidance_comment("octocat")
    assert "Hi @octocat," in body
    assert "CLA Assistant" in body
    assert "**Recheck**" in body
    assert body.rstrip().endswith(CLA_GUIDANCE_MARKER)


def test_build_cla_guidance_comment_without_author() -> None:
    body = build_cla_guidance_comment("")
    assert "Hi @," not in body
    assert body.startswith("Hi, thanks for your contribution!")
    assert CLA_GUIDANCE_MARKER in body
