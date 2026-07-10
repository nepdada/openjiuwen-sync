"""Environment variable and token file helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from .defaults import DEFAULT_ENV_FILES, DEFAULT_GITHUB_FORK_TOKEN_FILES


def _safe_is_file(path: Path) -> bool:
    """Return True when ``path`` is a readable regular file (ignore permission errors)."""
    try:
        return path.is_file()
    except OSError:
        return False


def strip_quotes(value: str) -> str:
    value = value.strip()
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    return value


def strip_inline_env_comment(value: str) -> str:
    """Drop a trailing inline comment (`` # ...``) from env values."""
    value = value.strip()
    for sep in (" #", "\t#"):
        if sep in value:
            return value.split(sep, 1)[0].rstrip()
    return value


def normalize_env_value(value: str) -> str:
    return strip_quotes(strip_inline_env_comment(value.strip()))


def parse_env_bool(raw: str, *, default: bool = False) -> bool:
    value = normalize_env_value(raw).lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def read_token_file(path: Optional[str]) -> str:
    if not path:
        return ""
    token_path = Path(path)
    if not _safe_is_file(token_path):
        return ""
    return token_path.read_text(encoding="utf-8").strip()


def resolve_gitcode_branch_token(*, fallback: str) -> str:
    """Return branch-repo GitCode token, or ``fallback`` when unset."""
    token = os.getenv("GITCODE_BRANCH_TOKEN", "").strip()
    if not token:
        token = read_token_file(os.getenv("GITCODE_BRANCH_TOKEN_FILE", "").strip())
    return token or fallback


def resolve_github_fork_token(*, fallback: str) -> str:
    """Return fork-repo GitHub token, or ``fallback`` when unset."""
    token = os.getenv("GITHUB_FORK_TOKEN", "").strip()
    if not token:
        token = read_token_file(
            os.getenv("GITHUB_FORK_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_FORK_TOKEN_FILES)
        )
    return token or fallback


def first_existing_file(candidates: tuple[str, ...]) -> str:
    for candidate in candidates:
        if _safe_is_file(Path(candidate)):
            return candidate
    return ""


def resolve_env_file(script_dir: Path) -> Optional[Path]:
    """Pick the first env file that exists (ENV_FILE env var takes priority)."""
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None

    for candidate in (
        script_dir / "pair-sync.env",
        script_dir / "check-main-sha.env",
        *(Path(p) for p in DEFAULT_ENV_FILES),
    ):
        if _safe_is_file(candidate):
            return candidate
    return None


def load_env_file_into_os(env_file: Path) -> None:
    """Load key=value pairs from env file into os.environ (no override)."""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key and key not in os.environ:
            os.environ[key] = normalize_env_value(value)
