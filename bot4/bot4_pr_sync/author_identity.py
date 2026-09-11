"""Per-member GitHub identities for PR authorship (Bot4).

Maps a GitCode/AtomGit author login to that member's GitHub PAT and (optionally)
their own fork. When a member fork is declared, Bot4 pushes sync branches there
so the GitHub PR author field shows the real contributor: GitHub requires the
PR head repo be visible to the PR creator, and members cannot see the bot's
fork -- hence the ``must be a collaborator`` 422 when creating from it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from shared.logging.console import log


@dataclass(frozen=True)
class AuthorIdentity:
    """Member GitHub identity: PAT plus optional fork repo.

    ``fork_repo`` accepts either ``owner/repo`` or a bare ``owner`` (the fork
    name then defaults to the upstream repo name, resolved by the caller).
    Empty means the shared bot fork.
    """

    token: str
    fork_repo: str = ""


def _token_from_file_ref(value: str, *, who: str, log_prefix: str) -> str:
    try:
        return Path(value).read_text(encoding="utf-8").strip()
    except OSError as exc:
        log(log_prefix, f"author token file read failed {who}: {exc}")
        return ""


def _identity_from_value(value: str, *, login: str, log_prefix: str) -> AuthorIdentity | None:
    """Parse the right-hand side of ``login:<value>`` (already @-split)."""
    token = ""
    if value.startswith("file:"):
        token = _token_from_file_ref(value[len("file:"):], who=login, log_prefix=log_prefix)
    elif value:
        token = value
    if not token:
        return None
    return AuthorIdentity(token=token.strip())


def parse_author_token_pairs(
    raw: str, mapping: dict[str, AuthorIdentity], *, log_prefix: str = "bot4"
) -> None:
    """Merge "login:token[@owner[/repo]]" pairs into mapping.

    Formats (entries separated by spaces, commas or semicolons)::

        alice:ghp_xxx                        # token only -> bot fork
        alice:file:/secrets/alice            # token from file
        alice:ghp_xxx@alice                  # fork owner, name derived by caller
        alice:ghp_xxx@alice/hyper-parallel   # explicit fork repo
        alice:file:/secrets/alice@alice/fork
    """
    for chunk in (raw or "").replace(",", " ").replace(";", " ").split():
        login, sep, value = chunk.partition(":")
        if not sep or not login or not value:
            continue
        fork_repo = ""
        if "@" in value:
            value, _, fork_repo = value.partition("@")
        identity = _identity_from_value(
            value, login=login.strip().lower(), log_prefix=log_prefix
        )
        if identity is not None:
            mapping[login.strip().lower()] = AuthorIdentity(
                token=identity.token,
                fork_repo=fork_repo.strip(),
            )


def parse_author_token_line(
    line: str, mapping: dict[str, AuthorIdentity], *, log_prefix: str = "bot4"
) -> bool:
    """Parse one manifest line; True when a mapping entry was produced.

    Falls back to whole-line "login : value" parsing when space-splitting
    yields no valid pair (e.g. ``lisi : ghp_xxx`` with padded colons).
    """
    before = dict(mapping)
    parse_author_token_pairs(line, mapping, log_prefix=log_prefix)
    if mapping != before:
        return True
    login, sep, value = line.partition(":")
    if not sep or not login.strip() or not value.strip():
        return False
    fork_repo = ""
    if "@" in value:
        value, _, fork_repo = value.partition("@")
    identity = _identity_from_value(
        value.strip(), login=login.strip().lower(), log_prefix=log_prefix
    )
    if identity is None:
        return False
    mapping[login.strip().lower()] = AuthorIdentity(
        token=identity.token,
        fork_repo=fork_repo.strip(),
    )
    return True


def parse_author_token_manifest(
    path: str, *, log_prefix: str = "bot4"
) -> dict[str, AuthorIdentity]:
    """Parse a multi-line token manifest: one "name:token[@fork]" per line.

    Blank lines and lines starting with ``#`` are skipped.
    """
    mapping: dict[str, AuthorIdentity] = {}
    text = Path(path).read_text(encoding="utf-8")
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not parse_author_token_line(stripped, mapping, log_prefix=log_prefix):
            log(
                log_prefix,
                f"author token manifest line {line_no} ignored: {stripped[:40]}...",
            )
    return mapping


def parse_author_tokens(
    raw: str, *, log_prefix: str = "bot4"
) -> dict[str, AuthorIdentity]:
    """Parse 'login:token[@fork]' pairs, or a whole manifest via 'file:'."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw.startswith("file:"):
        return parse_author_token_manifest(raw[len("file:"):], log_prefix=log_prefix)
    mapping: dict[str, AuthorIdentity] = {}
    parse_author_token_pairs(raw, mapping, log_prefix=log_prefix)
    return mapping


def resolve_fork_repo(identity: AuthorIdentity, upstream_repo: str) -> str:
    """Expand a bare fork owner into ``owner/<upstream repo name>``.

    Forking defaults the repo name to the upstream's, so the manifest may just
    carry the member's GitHub username.
    """
    if not identity.fork_repo or "/" in identity.fork_repo:
        return identity.fork_repo
    return f"{identity.fork_repo}/{upstream_repo.split('/', 1)[1]}"
