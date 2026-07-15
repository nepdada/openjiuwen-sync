#!/usr/bin/env python3
"""Probe GitCode discussion-thread reply API (keep bot2 fallback untouched).

List threads (legacy GitLab-style READ still works)::

    GET /api/v4/projects/{owner%2Frepo}/merge_requests/{iid}/discussions

Official reply (used by gitcode-cli ``pr reply``)::

    POST /api/v5/repos/{owner}/{repo}/pulls/{number}/discussions/{discussion_id}/comments
    {"body": "..."}

Note: POST to /api/v4/.../discussions/.../notes is disabled
(「当前 /api/v4 接口已禁用」).

Dry-run (list threads only)::

    PYTHONPATH=.:GitCode-API python3 bot2/scripts/probe_gitcode_discussion_reply.py \\
      --owner openJiuwen --repo test-sync --mr 55

Reply under a discussion found by an existing note/comment id::

    PYTHONPATH=.:GitCode-API python3 bot2/scripts/probe_gitcode_discussion_reply.py \\
      --owner openJiuwen --repo test-sync --mr 55 \\
      --note-id <gitcode_note_id> --write

Token: ``GITCODE_ACCESS_TOKEN`` / ``GITCODE_TOKEN_FILE``, or Bot2 env files.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from gitcode_api import GitCode

from shared.config import (
    DEFAULT_GITCODE_TOKEN_FILES,
    first_existing_file,
    load_env_file_into_os,
    read_token_file,
    resolve_env_file,
)

PROBE_MARKER = "<!-- bot2-discussion-reply-probe -->"
DEFAULT_ENV_FILES = (
    "/opt/prowx-deploy/bot2-studio.env",
    "/opt/prowx-deploy/bot2.env",
    "/root/bot2.env",
)


def _is_readable_file(path: Path) -> bool:
    try:
        return bool(path) and path.is_file()
    except OSError:
        # Pod non-root cannot stat /root/... — skip, do not crash.
        return False


def _load_token() -> str:
    # Prefer already-injected env / K8s secret mount (studio sets GITCODE_TOKEN_FILE).
    token = os.getenv("GITCODE_ACCESS_TOKEN", "").strip()
    if token:
        return token
    token_file = os.getenv("GITCODE_TOKEN_FILE", "").strip()
    if token_file:
        token = read_token_file(token_file)
        if token:
            return token

    explicit = os.getenv("ENV_FILE", "").strip()
    candidates = [Path(explicit)] if explicit else []
    script_dir = Path(__file__).resolve().parents[1]
    candidates.extend(Path(p) for p in DEFAULT_ENV_FILES)
    candidates.append(script_dir / "bot2.env")
    candidates.append(script_dir / ".env")
    found = resolve_env_file(script_dir)
    if found:
        candidates.append(found)
    for path in candidates:
        if _is_readable_file(path):
            load_env_file_into_os(path)
            break

    token = os.getenv("GITCODE_ACCESS_TOKEN", "").strip()
    if token:
        return token
    return read_token_file(
        os.getenv("GITCODE_TOKEN_FILE", "").strip()
        or first_existing_file(DEFAULT_GITCODE_TOKEN_FILES)
        or first_existing_file(("/secrets/gitcode-token/token",))
    )


def _host(client: GitCode) -> str:
    return client.base_url.split("/api/", maxsplit=1)[0]


def _discussions_url(client: GitCode, *, owner: str, repo: str, mr: int) -> str:
    project = quote(f"{owner}/{repo}", safe="")
    return f"{_host(client)}/api/v4/projects/{project}/merge_requests/{mr}/discussions"


def _v4_notes_url(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    mr: int,
    discussion_id: str,
) -> str:
    project = quote(f"{owner}/{repo}", safe="")
    disc = quote(str(discussion_id), safe="")
    return (
        f"{_host(client)}/api/v4/projects/{project}/merge_requests/{mr}"
        f"/discussions/{disc}/notes"
    )


def _v5_reply_url(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    mr: int,
    discussion_id: str,
) -> str:
    """Official AtomGit/GitCode reply endpoint (relative path for SDK)."""
    return client._repo_path(
        "pulls",
        mr,
        "discussions",
        discussion_id,
        "comments",
        owner=owner,
        repo=repo,
    )


def _v5_reply_url_absolute(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    mr: int,
    discussion_id: str,
) -> str:
    return f"{client.base_url}{_v5_reply_url(client, owner=owner, repo=repo, mr=mr, discussion_id=discussion_id)}"


def list_discussions(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    mr: int,
) -> list[dict[str, Any]]:
    path = _discussions_url(client, owner=owner, repo=repo, mr=mr)
    out: list[dict[str, Any]] = []
    end_id: Optional[str] = None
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
        next_end = raw.get("end_id")
        if not next_end or next_end == end_id or len(batch) < 100:
            break
        end_id = str(next_end)
    return out


def summarize_discussions(discussions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for discussion in discussions:
        discussion_id = str(discussion.get("id") or "").strip()
        notes = discussion.get("notes")
        if not isinstance(notes, list):
            notes = []
        note_summaries: list[dict[str, Any]] = []
        for note in notes:
            if not isinstance(note, dict) or note.get("system"):
                continue
            author = note.get("author") or {}
            login = ""
            if isinstance(author, dict):
                login = str(author.get("username") or author.get("name") or "")
            body = str(note.get("body") or "").replace("\n", " ")
            note_summaries.append(
                {
                    "note_id": str(note.get("id") or ""),
                    "is_reply": bool(note.get("is_reply")),
                    "type": str(note.get("type") or ""),
                    "author": login,
                    "body_preview": body[:80],
                }
            )
        if not note_summaries:
            continue
        rows.append(
            {
                "discussion_id": discussion_id,
                "note_count": len(note_summaries),
                "root_note_id": note_summaries[0]["note_id"],
                "notes": note_summaries,
            }
        )
    return rows


def find_discussion_id_for_note(
    discussions: list[dict[str, Any]],
    note_id: str,
) -> Optional[str]:
    target = str(note_id).strip()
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


def post_reply_v5(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    mr: int,
    discussion_id: str,
    body: str,
) -> Any:
    path = _v5_reply_url(
        client, owner=owner, repo=repo, mr=mr, discussion_id=discussion_id
    )
    return client.request("POST", path, json={"body": body})


def post_reply_v4(
    client: GitCode,
    *,
    owner: str,
    repo: str,
    mr: int,
    discussion_id: str,
    body: str,
) -> Any:
    path = _v4_notes_url(
        client, owner=owner, repo=repo, mr=mr, discussion_id=discussion_id
    )
    return client.request("POST", path, json={"body": body})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Probe GitCode discussion reply "
            "(default POST v5 .../discussions/.../comments)"
        )
    )
    parser.add_argument("--owner", required=True, help="GitCode owner, e.g. openJiuwen")
    parser.add_argument("--repo", required=True, help="GitCode repo, e.g. test-sync")
    parser.add_argument("--mr", type=int, required=True, help="Merge request IID / number")
    parser.add_argument(
        "--discussion-id",
        default="",
        help="Discussion thread id (from list output). Optional if --note-id given.",
    )
    parser.add_argument(
        "--note-id",
        default="",
        help="Existing note/comment id; script resolves its discussion_id.",
    )
    parser.add_argument(
        "--body",
        default=f"{PROBE_MARKER}\nbot2 discussion reply probe",
        help="Reply body when using --write",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Actually POST a reply via v5 (default is list-only dry-run)",
    )
    parser.add_argument(
        "--also-try-v4",
        action="store_true",
        help="Also attempt legacy v4 POST .../notes (expected to be disabled)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON",
    )
    args = parser.parse_args(argv)

    token = _load_token()
    if not token:
        print("ERROR: GITCODE_ACCESS_TOKEN / GITCODE_TOKEN_FILE required", file=sys.stderr)
        return 2

    with GitCode(api_key=token, owner=args.owner, repo=args.repo) as client:
        discussions = list_discussions(
            client, owner=args.owner, repo=args.repo, mr=args.mr
        )
        summary = summarize_discussions(discussions)

        discussion_id = (args.discussion_id or "").strip()
        if not discussion_id and args.note_id:
            discussion_id = find_discussion_id_for_note(discussions, args.note_id) or ""

        report: dict[str, Any] = {
            "owner": args.owner,
            "repo": args.repo,
            "mr": args.mr,
            "discussions_url": _discussions_url(
                client, owner=args.owner, repo=args.repo, mr=args.mr
            ),
            "discussion_count": len(summary),
            "discussions": summary,
            "resolved_discussion_id": discussion_id or None,
            "write": bool(args.write),
        }

        if args.write:
            if not discussion_id:
                report["error"] = (
                    "need --discussion-id or --note-id that matches a listed discussion"
                )
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return 1
            v5_url = _v5_reply_url_absolute(
                client,
                owner=args.owner,
                repo=args.repo,
                mr=args.mr,
                discussion_id=discussion_id,
            )
            report["v5_comments_url"] = v5_url
            try:
                created = post_reply_v5(
                    client,
                    owner=args.owner,
                    repo=args.repo,
                    mr=args.mr,
                    discussion_id=discussion_id,
                    body=args.body,
                )
                report["ok"] = True
                report["created"] = created
            except Exception as exc:
                report["ok"] = False
                report["error"] = str(exc)

            if args.also_try_v4:
                v4_url = _v4_notes_url(
                    client,
                    owner=args.owner,
                    repo=args.repo,
                    mr=args.mr,
                    discussion_id=discussion_id,
                )
                report["v4_notes_url"] = v4_url
                try:
                    report["v4_created"] = post_reply_v4(
                        client,
                        owner=args.owner,
                        repo=args.repo,
                        mr=args.mr,
                        discussion_id=discussion_id,
                        body=args.body + "\n(v4 probe)",
                    )
                    report["v4_ok"] = True
                except Exception as exc:
                    report["v4_ok"] = False
                    report["v4_error"] = str(exc)

            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 0 if report.get("ok") else 1

        if args.json or args.write:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(
                f"Fetched {len(summary)} discussion(s) from "
                f"{args.owner}/{args.repo}!{args.mr}"
            )
            for row in summary:
                print(
                    f"  discussion_id={row['discussion_id']}  "
                    f"notes={row['note_count']}  root_note={row['root_note_id']}"
                )
                for note in row["notes"][:5]:
                    flag = " reply" if note["is_reply"] else " root "
                    print(
                        f"    [{flag}] note_id={note['note_id']} "
                        f"@{note['author']}: {note['body_preview']}"
                    )
            if discussion_id:
                print(f"\nResolved discussion_id={discussion_id}")
                print("Re-run with --write to POST a probe reply onto that thread.")
            else:
                print(
                    "\nPick a discussion_id or root note_id, then:\n"
                    f"  ... --discussion-id <id> --write\n"
                    f"  ... --note-id <note_id> --write"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
