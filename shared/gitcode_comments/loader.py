"""Load GitCode merge request comments from multiple API surfaces."""

from __future__ import annotations

from typing import Iterable, Optional
from urllib.parse import quote

from gitcode_api import GitCode

from shared.gitcode_comments.review import (
    has_suggestion_payload,
    parse_review_anchor,
)
from shared.gitcode_comments.rules import GitCodeComment, should_sync_comment
from shared.logging.console import log


def list_merge_request_comments(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    mr_number: int,
    include_issue_comments: bool = True,
    max_comments: Optional[int] = None,
) -> list[GitCodeComment]:
    """Merge comments from several GitCode APIs.

    Individual sources are soft-failed (404 / 429 / network): one broken surface
    must not abort the whole load. GitCode mirror MRs often are not Issues; callers
    that already know this can set ``include_issue_comments=False`` to save quota.

    When ``max_comments`` is a positive int, discussion pagination stops after the
    first page and only the newest ``max_comments`` items (by ``created_at``) are
    returned. Use this to keep reconcile/webhook scans bounded on huge MRs.
    """
    limit = int(max_comments) if max_comments is not None else 0
    if limit < 0:
        limit = 0
    merged: dict[str, GitCodeComment] = {}

    sources: list[tuple[str, object]] = []
    if include_issue_comments:
        sources.append(
            ("issues", lambda: _fetch_issue_comments(
                client, owner=owner, repo=repo, pr_number=mr_number
            ))
        )
    sources.extend(
        [
            (
                "pulls",
                lambda: _fetch_pull_comments(
                    client,
                    owner=owner,
                    repo=repo,
                    pr_number=mr_number,
                    comment_type="pr_comment",
                ),
            ),
            (
                "pulls-diff",
                lambda: _fetch_pull_comments(
                    client,
                    owner=owner,
                    repo=repo,
                    pr_number=mr_number,
                    comment_type="diff_comment",
                ),
            ),
            (
                "pulls-all",
                lambda: _fetch_pull_comments(
                    client, owner=owner, repo=repo, pr_number=mr_number
                ),
            ),
            (
                "discussions-v4",
                lambda: _fetch_v4_discussion_notes(
                    client,
                    owner=owner,
                    repo=repo,
                    pr_number=mr_number,
                    max_pages=1 if limit > 0 else None,
                ),
            ),
        ]
    )

    for source, loader in sources:
        try:
            batch = loader()
        except Exception as exc:
            log(
                "gitcode-comments",
                f"skip {owner}/{repo}!{mr_number} source={source}: {exc}",
            )
            continue
        for comment in batch:
            existing = merged.get(comment.comment_id)
            if existing is None:
                merged[comment.comment_id] = comment
                continue
            merged[comment.comment_id] = _merge_comment(existing, comment)

    comments = list(merged.values())
    if limit > 0 and len(comments) > limit:
        comments.sort(
            key=lambda item: (item.created_at or "", item.comment_id),
            reverse=True,
        )
        comments = comments[:limit]
    return comments


def count_syncable_comments(
    comments: Iterable[GitCodeComment],
    *,
    mode: str,
) -> int:
    return sum(1 for item in comments if should_sync_comment(item, mode=mode))


def _fetch_issue_comments(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    pr_number: int,
) -> list[GitCodeComment]:
    try:
        raw_comments = client.issues.list_comments(
            number=pr_number,
            owner=owner,
            repo=repo,
            per_page=100,
        )
    except Exception as exc:
        # MR numbers are often not Issues on GitCode; also absorb 429 so one
        # rate-limited surface does not abort merging other comment sources.
        if _is_soft_comment_fetch_error(exc):
            return []
        raise
    return _normalize_comments(raw_comments, source="issues")


def _fetch_pull_comments(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    pr_number: int,
    comment_type: Optional[str] = None,
) -> list[GitCodeComment]:
    # direction=desc makes page 1 hold the NEWEST comments. Huge MRs (100+
    # comments) would otherwise bury fresh CI updates on later pages that
    # single-page fetches never reach, silently stalling writeback.
    params: dict[str, object] = {"per_page": 100, "direction": "desc"}
    if comment_type:
        params["comment_type"] = comment_type
    source = f"pulls:{comment_type or 'all'}"
    path = client._repo_path(  # noqa: SLF001
        "pulls",
        pr_number,
        "comments",
        owner=owner,
        repo=repo,
    )
    try:
        raw_comments = client.request("GET", path, params=params)
    except Exception as exc:
        if _is_soft_comment_fetch_error(exc):
            return []
        raise
    if not isinstance(raw_comments, list):
        return []
    return _normalize_comments(raw_comments, source=source)


def _fetch_v4_discussion_notes(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    pr_number: int,
    max_pages: Optional[int] = None,
) -> list[GitCodeComment]:
    host = client.base_url.split("/api/", maxsplit=1)[0]
    project = quote(f"{owner}/{repo}", safe="")
    path = f"{host}/api/v4/projects/{project}/merge_requests/{pr_number}/discussions"
    comments: list[GitCodeComment] = []
    end_id: Optional[str] = None
    pages = 0
    while True:
        params: dict[str, object] = {"per_page": 100}
        if end_id:
            params["end_id"] = end_id
        try:
            raw = client.request("GET", path, params=params)
        except Exception as exc:
            if _is_soft_comment_fetch_error(exc):
                return comments
            raise
        pages += 1
        if not isinstance(raw, dict):
            break
        discussions = raw.get("data")
        if not isinstance(discussions, list) or not discussions:
            break
        for discussion in discussions:
            comments.extend(
                _parse_v4_discussion_notes(discussion, source="discussions-v4"),
            )
        if max_pages is not None and pages >= int(max_pages):
            break
        next_end_id = raw.get("end_id")
        if not next_end_id or next_end_id == end_id or len(discussions) < 100:
            break
        end_id = str(next_end_id)
    return comments


def _parse_v4_discussion_notes(discussion: object, *, source: str) -> list[GitCodeComment]:
    if not isinstance(discussion, dict):
        return []
    discussion_id = str(discussion.get("id") or "").strip()
    notes = discussion.get("notes")
    if not isinstance(notes, list):
        return []

    root_id = ""
    parsed: list[GitCodeComment] = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        if note.get("system"):
            continue
        comment = _parse_v4_note(
            note,
            source=source,
            discussion_id=discussion_id,
            root_id=root_id,
        )
        if comment is None:
            continue
        if not root_id:
            root_id = comment.comment_id
        parsed.append(comment)
    return parsed


def _normalize_comments(raw_comments: Iterable[object], *, source: str) -> list[GitCodeComment]:
    if not isinstance(raw_comments, list):
        raw_comments = list(raw_comments)
    comments: list[GitCodeComment] = []
    for comment in raw_comments:
        parsed = _parse_comment(comment, source=source)
        if parsed is not None:
            comments.append(parsed)
    return comments


def _parse_comment(comment: object, *, source: str) -> Optional[GitCodeComment]:
    raw: dict[str, object] = {}
    if isinstance(comment, dict):
        raw = comment
        body = comment.get("body") or comment.get("note") or comment.get("content") or ""
        comment_id = comment.get("id")
        created_at = comment.get("created_at") or ""
        author = _comment_author(comment.get("author")) or _comment_author(comment.get("user"))
        author_id = _comment_author_fields(comment.get("author"))[1] or _comment_author_fields(
            comment.get("user"),
        )[1]
        discussion_id = str(comment.get("discussion_id") or "").strip()
        note_type = str(comment.get("comment_type") or comment.get("type") or "").strip()
    else:
        body = getattr(comment, "body", None) or getattr(comment, "note", None) or ""
        comment_id = getattr(comment, "id", None)
        created_at = getattr(comment, "created_at", None) or ""
        author = _comment_author(getattr(comment, "author", None)) or _comment_author(
            getattr(comment, "user", None),
        )
        author_id = _comment_author_fields(getattr(comment, "author", None))[1] or _comment_author_fields(
            getattr(comment, "user", None),
        )[1]
        discussion_id = str(getattr(comment, "discussion_id", None) or "").strip()
        note_type = str(
            getattr(comment, "comment_type", None) or getattr(comment, "type", None) or "",
        ).strip()
        position = getattr(comment, "position", None)
        if position is not None:
            raw["position"] = position
        for key in ("diff_file", "file_path", "line", "new_line", "start_new_line", "commit_id", "commit_sha"):
            value = getattr(comment, key, None)
            if value is not None:
                raw[key] = value

    if not body or comment_id is None:
        return None

    file_path, line, start_line, commit_sha, review_side, has_suggestion = _review_fields_from_raw(
        raw,
        body=str(body),
    )
    return GitCodeComment(
        comment_id=str(comment_id),
        body=str(body),
        created_at=str(created_at),
        source=source,
        author=author,
        author_id=author_id,
        discussion_id=discussion_id,
        note_type=note_type,
        file_path=file_path,
        line=line,
        start_line=start_line,
        commit_sha=commit_sha,
        review_side=review_side,
        has_suggestion=has_suggestion,
    )


def _review_fields_from_raw(
    raw: dict[str, object],
    *,
    body: str,
) -> tuple[str, int, int, str, str, bool]:
    anchor = parse_review_anchor(
        position=raw.get("position"),
        diff_file=str(raw.get("diff_file") or raw.get("file_path") or ""),
        line=raw.get("line"),
        new_line=raw.get("new_line"),
        start_new_line=raw.get("start_new_line"),
        commit_id=str(raw.get("commit_id") or raw.get("commit_sha") or ""),
    )
    has_suggestion = has_suggestion_payload(body, raw.get("suggestions"))
    if anchor is None:
        return "", 0, 0, "", "RIGHT", has_suggestion
    return (
        anchor.file_path,
        anchor.line,
        anchor.start_line,
        anchor.commit_sha,
        anchor.side,
        has_suggestion,
    )


def _merge_comment(existing: GitCodeComment, incoming: GitCodeComment) -> GitCodeComment:
    body = existing.body
    if len(incoming.body) > len(body):
        body = incoming.body
    return GitCodeComment(
        comment_id=existing.comment_id,
        body=body,
        created_at=existing.created_at or incoming.created_at,
        source=existing.source or incoming.source,
        author=existing.author or incoming.author,
        author_id=existing.author_id or incoming.author_id,
        discussion_id=existing.discussion_id or incoming.discussion_id,
        parent_comment_id=existing.parent_comment_id or incoming.parent_comment_id,
        is_reply=existing.is_reply or incoming.is_reply,
        note_type=existing.note_type or incoming.note_type,
        file_path=existing.file_path or incoming.file_path,
        line=existing.line or incoming.line,
        start_line=existing.start_line or incoming.start_line,
        commit_sha=existing.commit_sha or incoming.commit_sha,
        review_side=existing.review_side or incoming.review_side,
        has_suggestion=existing.has_suggestion or incoming.has_suggestion,
    )


def _parse_v4_note(
    note: dict[str, object],
    *,
    source: str,
    discussion_id: str,
    root_id: str,
) -> Optional[GitCodeComment]:
    body = _format_v4_note_body(note)
    comment_id = note.get("id")
    if not body or comment_id is None:
        return None
    is_reply = bool(note.get("is_reply"))
    parent_comment_id = root_id if is_reply and root_id else ""
    file_path, line, start_line, commit_sha, review_side, has_suggestion = _review_fields_from_raw(
        note,
        body=body,
    )
    author, author_id = _comment_author_fields(note.get("author"))
    return GitCodeComment(
        comment_id=str(comment_id),
        body=body,
        created_at=str(note.get("created_at") or ""),
        source=source,
        author=author,
        author_id=author_id,
        discussion_id=discussion_id or str(note.get("discussion_id") or "").strip(),
        parent_comment_id=parent_comment_id,
        is_reply=is_reply,
        note_type=str(note.get("type") or "").strip(),
        file_path=file_path,
        line=line,
        start_line=start_line,
        commit_sha=commit_sha,
        review_side=review_side,
        has_suggestion=has_suggestion,
    )


def _format_v4_note_body(note: dict[str, object]) -> str:
    body = str(note.get("body") or "").strip()
    suggestions = note.get("suggestions")
    if not isinstance(suggestions, list) or not suggestions:
        return body
    blocks: list[str] = []
    if body:
        blocks.append(body)
    for item in suggestions:
        if not isinstance(item, dict):
            continue
        suggested = str(item.get("to") or item.get("from") or "").strip()
        if not suggested:
            continue
        blocks.append(f"```suggestion\n{suggested}\n```")
    return "\n\n".join(blocks)


def _comment_author_fields(raw: object | None) -> tuple[str, str]:
    if raw is None:
        return "", ""
    if isinstance(raw, str):
        return raw.strip(), ""
    if isinstance(raw, dict):
        username = ""
        for key in ("username", "name", "login"):
            value = raw.get(key)
            if value:
                username = str(value).strip()
                break
        user_id = raw.get("id")
        return username, str(user_id).strip() if user_id is not None else ""
    username = ""
    for attr in ("username", "name", "login"):
        value = getattr(raw, attr, None)
        if value:
            username = str(value).strip()
            break
    user_id = getattr(raw, "id", None)
    return username, str(user_id).strip() if user_id is not None else ""


def _comment_author(raw: object | None) -> str:
    username, _ = _comment_author_fields(raw)
    return username


def _is_issue_not_found(exc: Exception) -> bool:
    text = str(exc).lower()
    return "404" in text and ("issue not found" in text or "not found" in text)


def _is_soft_comment_fetch_error(exc: Exception) -> bool:
    """Errors that should not abort multi-source MR comment loading."""
    if _is_issue_not_found(exc):
        return True
    text = str(exc).lower()
    if "429" in text or "too large" in text or "rate limit" in text:
        return True
    if "404" in text:
        return True
    status = getattr(exc, "status_code", None)
    if status in {404, 429, 500, 502, 503, 504}:
        return True
    return False
