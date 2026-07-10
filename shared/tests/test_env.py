"""Tests for shared env parsing helpers."""

from __future__ import annotations

from shared.config.env import normalize_env_value, parse_env_bool


def test_parse_env_bool_accepts_true() -> None:
    assert parse_env_bool("true", default=False) is True
    assert parse_env_bool("TRUE", default=False) is True


def test_parse_env_bool_strips_inline_comment() -> None:
    assert parse_env_bool("true # 默认 true", default=False) is True
    assert parse_env_bool("false # disabled", default=True) is False


def test_parse_env_bool_uses_default_when_empty() -> None:
    assert parse_env_bool("", default=True) is True
    assert parse_env_bool("   ", default=False) is False


def test_normalize_env_value_strips_quotes_and_comments() -> None:
    assert normalize_env_value('"enabled" # note') == "enabled"
