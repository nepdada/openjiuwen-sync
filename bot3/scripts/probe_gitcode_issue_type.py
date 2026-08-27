#!/usr/bin/env python3
"""Live probe: find a working GitCode issue-type update call.

GitCode has two auth worlds:

* ``api.gitcode.com/api/v5`` — Personal Access Token (PAT)
* ``web-api.gitcode.com/issuepr/...`` — browser OAuth JWT (localStorage
  ``access_token``, usually ``eyJ...``)

Changing issue type uses the second. PATs get ``token无效`` on PUT.

Usage::

  # Preferred for type change (JWT from browser localStorage.access_token):
  export GITCODE_WEB_TOKEN='eyJ...'
  # Optional PAT for private repos / v5 checks:
  export GITCODE_TOKEN_FILE=/secrets/gitcode-token/token  # or Bot1 branch PAT file

  python3 bot3/scripts/probe_gitcode_issue_type.py \\
      --repo openJiuwen/test-sync --number 17 --type Bug-Report
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


V5 = "https://api.gitcode.com/api/v5"
WEB_API = "https://web-api.gitcode.com"
SITE = "https://gitcode.com"


def _read_secret(env_value: str, env_file: str) -> str:
    raw = os.environ.get(env_value, "").strip()
    if raw:
        return raw
    path = os.environ.get(env_file, "").strip()
    if path:
        return Path(path).read_text(encoding="utf-8").strip()
    return ""


def _tokens() -> tuple[str, str]:
    """Return (web_jwt, pat). Either may be empty."""
    web = _read_secret("GITCODE_WEB_TOKEN", "GITCODE_WEB_TOKEN_FILE")
    pat = _read_secret("GITCODE_TOKEN", "GITCODE_TOKEN_FILE")
    # If only GITCODE_TOKEN is set, classify by shape.
    if not web and not pat:
        raise SystemExit(
            "Set GITCODE_WEB_TOKEN (JWT eyJ...) and/or GITCODE_TOKEN (PAT)"
        )
    if not web and pat.startswith("eyJ"):
        web, pat = pat, ""
    if not pat and web and not web.startswith("eyJ"):
        pat, web = web, ""
    return web, pat


def _request(
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    hdrs = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": (
            "Mozilla/5.0 (compatible; bot3-issue-type-probe/1.1; "
            "+https://gitcode.com)"
        ),
        "Origin": "https://gitcode.com",
        "Referer": "https://gitcode.com/",
        "X-Platform": "web",
        "X-App-Channel": "gitcode-fe",
        "X-App-Version": "0",
        **(headers or {}),
    }
    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            if not raw.strip():
                return resp.status, {}
            try:
                return resp.status, json.loads(raw.decode())
            except json.JSONDecodeError:
                text = raw.decode("utf-8", "replace")
                return resp.status, text[:300] + ("…" if len(text) > 300 else "")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode())
        except Exception:
            text = raw.decode("utf-8", "replace")
            return exc.code, text[:300] + ("…" if len(text) > 300 else "")


def _issue_type(detail: dict[str, Any]) -> str:
    td = detail.get("issue_type_detail")
    if isinstance(td, dict) and td.get("title"):
        return str(td["title"])
    if detail.get("type"):
        return str(detail["type"])
    return str(detail.get("issue_type") or "")


def _summarize(body: Any) -> str:
    text = repr(body)
    if "CloudWAF" in text or "访问被拦截" in text:
        return "<CloudWAF HTML>"
    return text[:350]


def _norm(s: str) -> str:
    return "".join(ch for ch in s.casefold() if ch.isalnum())


def _meta(token: str, label: str) -> None:
    if not token:
        print(f"{label}: (empty)")
        return
    print(
        f"{label}: len={len(token)} prefix={token[:4]!r}…suffix=…{token[-4:]!r} "
        f"jwt={token.startswith('eyJ')}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--number", type=int, required=True)
    parser.add_argument("--type", dest="type_name", required=True)
    parser.add_argument(
        "--project-id",
        type=int,
        default=0,
        help="Override project id (optional; auto from public issue JSON)",
    )
    parser.add_argument("--dry-read", action="store_true")
    args = parser.parse_args()
    web, pat = _tokens()
    _meta(web, "WEB JWT")
    _meta(pat, "PAT")

    owner, _, name = args.repo.partition("/")
    if not owner or not name:
        raise SystemExit("invalid --repo")

    if pat:
        st, who = _request(
            "GET", f"{V5}/user", headers={"Authorization": f"Bearer {pat}"}
        )
        login = who.get("login") if isinstance(who, dict) else None
        print(f"GET api.v5/user + PAT => {st} login={login!r}")
    if web:
        st, who = _request(
            "GET",
            f"{WEB_API}/uc/api/v1/user",
            headers={"Authorization": f"Bearer {web}"},
        )
        print(f"GET web-api /uc/api/v1/user + JWT => {st} {_summarize(who)}")

    # Public/unauthenticated read works for public repos on api.v5.
    st, detail = _request("GET", f"{V5}/repos/{owner}/{name}/issues/{args.number}")
    if st != 200 and pat:
        st, detail = _request(
            "GET",
            f"{V5}/repos/{owner}/{name}/issues/{args.number}",
            headers={"Authorization": f"Bearer {pat}"},
        )
    print(f"GET issue => {st} type={_issue_type(detail)!r}")
    if st != 200 or not isinstance(detail, dict):
        print("FAIL: cannot read issue", _summarize(detail))
        return 1

    project_id = args.project_id or (detail.get("repository") or {}).get("id")
    issue_iid = int(detail.get("number") or args.number)
    print(f"project_id={project_id} issue_iid={issue_iid} global_id={detail.get('id')}")
    if not project_id:
        print("FAIL: missing project_id")
        return 1

    info_url = (
        f"{WEB_API}/issuepr/api/v1/issue/{project_id}/issue-extend/info/{issue_iid}"
    )
    st, info = _request("GET", info_url)
    print(f"GET extend info (no auth) => {st} type={_issue_type(info) if isinstance(info, dict) else '?'!r}")

    if args.dry_read:
        return 0

    change_url = (
        f"{WEB_API}/issuepr/api/v1/issue/{project_id}/"
        f"issue-extend/change_type/{issue_iid}"
    )
    payload = {"new_type_name": args.type_name}

    attempts: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []
    if web:
        attempts.append(
            (
                "web-api PUT change_type + JWT Bearer",
                change_url,
                {"Authorization": f"Bearer {web}"},
                payload,
            )
        )
        attempts.append(
            (
                "web-api PUT change_type + JWT Bearer + page-repo-id",
                change_url,
                {
                    "Authorization": f"Bearer {web}",
                    "page-repo-id": str(project_id),
                    "page-uri": urllib.parse.quote(
                        f"https://gitcode.com/{owner}/{name}/issues/{issue_iid}",
                        safe="",
                    ),
                },
                payload,
            )
        )
        q = urllib.parse.urlencode({"access_token": web})
        attempts.append(
            (
                "web-api PUT change_type + JWT access_token query",
                f"{change_url}?{q}",
                {},
                payload,
            )
        )
        attempts.append(
            (
                "gitcode.com PUT change_type + JWT Bearer",
                f"{SITE}/issuepr/api/v1/issue/{project_id}/issue-extend/change_type/{issue_iid}",
                {"Authorization": f"Bearer {web}"},
                payload,
            )
        )
    if pat:
        attempts.append(
            (
                "web-api PUT change_type + PAT Bearer (expect token无效)",
                change_url,
                {"Authorization": f"Bearer {pat}"},
                payload,
            )
        )
        attempts.append(
            (
                "v5 PATCH issue_category + PAT (control no-op)",
                f"{V5}/repos/{owner}/issues/{args.number}",
                {"Authorization": f"Bearer {pat}"},
                {
                    "repo": name,
                    "title": str(detail.get("title") or " "),
                    "issue_category": args.type_name,
                },
            )
        )

    if not attempts:
        print("FAIL: no token suitable for write attempts")
        return 1

    for label, url, hdrs, body in attempts:
        method = "PATCH" if "v5 PATCH" in label else "PUT"
        status, resp = _request(method, url, json_body=body, headers=hdrs)
        print(f"\nATTEMPT {label}")
        print(f"  {method} {url.split('?')[0]} => {status}")
        print(f"  resp={_summarize(resp)}")
        _, after_info = _request("GET", info_url)
        actual = _issue_type(after_info) if isinstance(after_info, dict) else "?"
        ok = _norm(actual) == _norm(args.type_name)
        print(f"  verify type={actual!r} {'PASS' if ok else 'FAIL'}")
        if ok:
            print("\nWORKING METHOD:", label)
            return 0

    print("\nNo working method found")
    return 2


if __name__ == "__main__":
    sys.exit(main())
