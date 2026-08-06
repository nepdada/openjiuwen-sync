"""Post threaded replies under GitCode MR discussion notes (official v5).

List threads (legacy v4 still used for note↔discussion mapping)::

    GET /api/v4/projects/{owner%2Frepo}/merge_requests/{iid}/discussions

Resolve / unresolve a thread (official v5)::

    PUT /api/v5/repos/{owner}/{repo}/pulls/{number}/comments/{discussion_id}
    {"resolved": true|false}

Create reply (gitcode-cli ``pr reply``)::

    POST /api/v5/repos/{owner}/{repo}/pulls/{number}/discussions/{discussion_id}/comments
    {"body": "..."}

Response ``id`` is the discussion id; the new note id is ``note_id`` / ``noteId``.
"""

from __future__ import annotations

import re
from typing import Any, Callable, MutableMapping, Optional, Protocol
from urllib.parse import quote

ReplyPoster = Callable[[str, str, int, str, str], str]

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)


class _GitCodeRequestClient(Protocol):
    base_url: str

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, object]] = None,
        json: Any = None,
    ) -> Any:
        ...

    def _repo_path(
        self,
        *segments: object,
        owner: Optional[str] = None,
        repo: Optional[str] = None,
    ) -> str:
        ...


def find_discussion_id_for_note(
    discussions: list[dict[str, Any]],
    note_id: object,
) -> Optional[str]:
    target = str(note_id).strip()
    if not target:
        return None
    for discussion in discussions:
        notes = discussion.get("notes")
        if not isinstance(notes, list):
            continue
        for note in notes:
            if not isinstance(note, dict):
                continue
            if str(note.get("id") or "").strip() == target:
                return str(discussion.get("id") or "").strip() or None
    return None


def is_numeric_note_id(value: object) -> bool:
    text = str(value or "").strip()
    return bool(text) and text.isdigit()


def find_root_note_id_for_discussion(
    discussions: list[dict[str, Any]],
    discussion_id: object,
) -> Optional[str]:
    """Map v5 create/list ``id`` (discussion hash) → first note's numeric id."""
    target = str(discussion_id).strip()
    if not target:
        return None
    for discussion in discussions:
        if str(discussion.get("id") or "").strip() != target:
            continue
        notes = discussion.get("notes")
        if not isinstance(notes, list) or not notes:
            return None
        first = notes[0]
        if not isinstance(first, dict):
            return None
        note_id = first.get("id")
        if note_id is None or not str(note_id).strip():
            return None
        return str(note_id).strip()
    return None


def resolve_note_id_for_comment_ref(
    client: _GitCodeRequestClient,
    *,
    owner: str,
    repo: str,
    mr: int,
    comment_ref: object,
) -> str:
    """Normalize an id for PATCH/DELETE ``/pulls/comments/{id}`` (must be number).

    GitCode ``POST/GET .../pulls/{n}/comments`` often returns a discussion hash as
    ``id``. Edit/delete require the numeric note id from MR discussions.
    """
    key = str(comment_ref).strip()
    if not key:
        raise ValueError("GitCode comment id is empty")
    if is_numeric_note_id(key):
        return key

    discussions = list_mr_discussions(client, owner=owner, repo=repo, mr=mr)
    note_id = find_root_note_id_for_discussion(discussions, key)
    if note_id:
        return note_id
    # Already a note id that is not pure digits is unexpected; keep opaque test ids.
    if _HEX40_RE.match(key):
        raise ValueError(
            f"No GitCode note found for discussion id={key!r} on {owner}/{repo}!{mr}"
        )
    return key


def extract_created_comment_note_id(created: object) -> str:
    """Prefer ``note_id`` / ``noteId``; fall back to ``id`` (may be discussion hash)."""
    if created is None:
        raise ValueError("GitCode create_comment returned empty response")

    def _get(key: str) -> object:
        if isinstance(created, dict):
            return created.get(key)
        return getattr(created, key, None)

    for key in ("note_id", "noteId"):
        value = _get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    value = _get("id")
    if value is None or not str(value).strip():
        raise ValueError(f"GitCode create_comment missing id: {created!r}")
    return str(value).strip()


def extract_reply_note_id(created: object) -> str:
    """Prefer ``note_id``; never treat discussion ``id`` alone as the note id."""
    if created is None:
        raise ValueError("GitCode discussion reply returned empty response")

    def _get(key: str) -> object:
        if isinstance(created, dict):
            return created.get(key)
        return getattr(created, key, None)

    for key in ("note_id", "noteId"):
        value = _get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    raise ValueError(
        f"GitCode discussion reply missing note_id (got discussion id only?): {created!r}"
    )


def _host(client: _GitCodeRequestClient) -> str:
    return client.base_url.split("/api/", maxsplit=1)[0]


def list_mr_discussions(
    client: _GitCodeRequestClient,
    *,
    owner: str,
    repo: str,
    mr: int,
    max_pages: Optional[int] = None,
) -> list[dict[str, Any]]:
    """List MR discussions.

    When ``max_pages`` is a positive int, stop after that many pages so fat MRs
    cannot unbounded-paginate during reverse reply / resolve sync.
    """
    project = quote(f"{owner}/{repo}", safe="")
    path = f"{_host(client)}/api/v4/projects/{project}/merge_requests/{mr}/discussions"
    out: list[dict[str, Any]] = []
    end_id: Optional[str] = None
    page_limit = int(max_pages) if max_pages is not None else 0
    if page_limit < 0:
        page_limit = 0
    pages = 0
    while True:
        params: dict[str, object] = {"per_page": 100}
        if end_id:
            params["end_id"] = end_id
        raw = client.request("GET", path, params=params)
        if not isinstance(raw, dict):
            break
        batch = raw.get("data")
        if not isinstance(batch, list) or not batch:
            break
        for item in batch:
            if isinstance(item, dict):
                out.append(item)
        pages += 1
        if page_limit > 0 and pages >= page_limit:
            break
        next_end = raw.get("end_id")
        if not next_end or next_end == end_id or len(batch) < 100:
            break
        end_id = str(next_end)
    return out


def set_mr_discussion_resolved(
    client: _GitCodeRequestClient,
    *,
    owner: str,
    repo: str,
    mr: int,
    discussion_id: str,
    resolved: bool,
) -> Any:
    """Resolve or reopen a GitCode MR discussion via official v5 API."""
    disc = str(discussion_id or "").strip()
    if not disc:
        raise ValueError("discussion_id is required")
    # Path segment is named ``comments`` but takes the discussion hash id.
    path = client._repo_path(
        "pulls",
        mr,
        "comments",
        disc,
        owner=owner,
        repo=repo,
    )
    return client.request("PUT", path, json={"resolved": bool(resolved)})


def resolve_discussion_id(
    client: _GitCodeRequestClient,
    *,
    owner: str,
    repo: str,
    mr: int,
    note_id: object,
    note_to_discussion: Optional[MutableMapping[str, str]] = None,
    max_pages: Optional[int] = None,
) -> str:
    key = str(note_id).strip()
    if note_to_discussion is not None and key in note_to_discussion:
        return note_to_discussion[key]

    discussions = list_mr_discussions(
        client, owner=owner, repo=repo, mr=mr, max_pages=max_pages
    )
    if note_to_discussion is not None:
        for discussion in discussions:
            discussion_id = str(discussion.get("id") or "").strip()
            notes = discussion.get("notes")
            if not discussion_id or not isinstance(notes, list):
                continue
            for note in notes:
                if not isinstance(note, dict):
                    continue
                nid = str(note.get("id") or "").strip()
                if nid:
                    note_to_discussion[nid] = discussion_id

    found = None
    if note_to_discussion is not None:
        found = note_to_discussion.get(key)
    if not found:
        found = find_discussion_id_for_note(discussions, key)
    if not found:
        raise ValueError(
            f"No GitCode discussion found for note_id={key!r} "
            f"on {owner}/{repo}!{mr}"
        )
    return found


def post_discussion_reply(
    client: _GitCodeRequestClient,
    *,
    owner: str,
    repo: str,
    mr: int,
    parent_note_id: str,
    body: str,
    note_to_discussion: Optional[MutableMapping[str, str]] = None,
    max_pages: Optional[int] = None,
) -> str:
    discussion_id = resolve_discussion_id(
        client,
        owner=owner,
        repo=repo,
        mr=mr,
        note_id=parent_note_id,
        note_to_discussion=note_to_discussion,
        max_pages=max_pages,
    )
    path = client._repo_path(
        "pulls",
        mr,
        "discussions",
        discussion_id,
        "comments",
        owner=owner,
        repo=repo,
    )
    created = client.request("POST", path, json={"body": body})
    note_id = extract_reply_note_id(created)
    if note_to_discussion is not None:
        note_to_discussion[note_id] = discussion_id
        note_to_discussion[str(parent_note_id).strip()] = discussion_id
    return note_id


def make_discussion_reply_poster(
    client: _GitCodeRequestClient,
    *,
    max_discussion_pages: int = 0,
) -> ReplyPoster:
    """Build a ``ReplyPoster`` with per-MR note→discussion cache for one sync pass."""
    caches: dict[tuple[str, str, int], dict[str, str]] = {}
    page_cap = max(0, int(max_discussion_pages))

    def poster(
        owner: str,
        repo: str,
        mr: int,
        parent_note_id: str,
        body: str,
    ) -> str:
        key = (owner, repo, int(mr))
        cache = caches.setdefault(key, {})
        return post_discussion_reply(
            client,
            owner=owner,
            repo=repo,
            mr=int(mr),
            parent_note_id=parent_note_id,
            body=body,
            note_to_discussion=cache,
            max_pages=page_cap if page_cap > 0 else None,
        )

    return poster
