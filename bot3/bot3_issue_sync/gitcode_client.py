"""Minimal GitCode REST client for enriching newly-created mirror issues.

Bot3 is webhook-primary, but issue ``open`` webhooks frequently omit
labels/priority/issue_type (they are populated slightly later) and do not carry
historical comments. When Bot3 first creates a GitHub issue it calls this client
to fetch the authoritative issue detail and its full comment history from
GitCode, so the mirror reflects reality regardless of webhook timing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

import httpx

from .logutil import log
from shared.retry import retry_call

GITCODE_API_BASE = "https://api.gitcode.com/api/v5"
GITCODE_WEB_API_BASE = "https://web-api.gitcode.com"


def is_gitcode_rate_limited(exc: BaseException) -> bool:
    """True for GitCode quota errors, including HTTP 500 wrapping ``error_code:429``.

    Inner ``retry_call`` must not treat these as ordinary 5xx retries — hammering
    the same hour-window quota makes CrashLoop / log storms worse. Pending
    webhook retry waits out the window instead.
    """
    text = str(exc).lower()
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None) if response is not None else None
    request = getattr(exc, "request", None)
    if request is None and response is not None:
        request = getattr(response, "request", None)
    url = str(getattr(request, "url", "") or "").lower()
    on_gitcode = "gitcode.com" in url
    if url and not on_gitcode:
        # GitHub throttling has its own (much shorter) window and its own
        # Retry-After handling; never route it into the GitCode quota wait.
        return False
    payload: Any = None
    if response is not None:
        try:
            payload = response.json()
        except Exception:  # noqa: BLE001 - body may be empty or not JSON
            payload = None
        body = getattr(response, "text", None) or ""
        text = f"{text} {body}".lower()
    if status == 429 and on_gitcode:
        return True
    if isinstance(payload, dict):
        error_code = payload.get("error_code")
        if error_code == 429 or str(error_code) == "429":
            return True
    if "429" in text and ("too large" in text or "too many" in text):
        return True
    return "the number of times the user invokes this api is too large" in text


def _is_transient_gitcode_error(exc: BaseException) -> bool:
    if is_gitcode_rate_limited(exc):
        return False
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return 500 <= status < 600
    return False


def _never_reached_gitcode(exc: BaseException) -> bool:
    """True only for failures that prove GitCode never saw the request.

    Retry policy for non-idempotent writes. A 5xx or a read timeout can arrive
    *after* GitCode created the issue/comment, so replaying the POST duplicates
    it (agent-core#809). A connection that never opened cannot have.
    """
    if is_gitcode_rate_limited(exc):
        return False
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))


def create_may_have_written(exc: BaseException) -> bool:
    """True when a failed POST may still have created the GitCode issue.

    Used to decide whether a list-and-adopt scan is worth the quota. Connect
    failures and quota rejections are not: the former never arrived, the latter
    would make the scan fail the same way.
    """
    if is_gitcode_rate_limited(exc) or _never_reached_gitcode(exc):
        return False
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return False


_NON_IDEMPOTENT_METHODS = frozenset({"POST"})


DEFAULT_LABEL_COLOR = "#428BCA"


class GitCodeIssuesClient:
    """GitCode Issues/Comments client (Bearer token auth)."""

    def __init__(
        self,
        token: str,
        *,
        web_token: str = "",
        web_refresh_token: str = "",
        web_auth_store: Path | str | None = None,
        timeout: float = 60.0,
        retry_attempts: int = 3,
        transport: httpx.BaseTransport | None = None,
        base_url: str = GITCODE_API_BASE,
        web_base_url: str = GITCODE_WEB_API_BASE,
    ) -> None:
        self._token = token
        self._retry_attempts = retry_attempts
        self._issue_type_cache: dict[str, list[tuple[int, str]]] = {}
        self._web_base_url = web_base_url.rstrip("/")
        self._web_auth_store = (
            Path(web_auth_store) if web_auth_store else None
        )
        self._web_token = (web_token or "").strip()
        self._web_refresh_token = (web_refresh_token or "").strip()
        self._load_web_auth_store()
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )
        # Separate client so absolute web-api paths keep clean headers.
        self._web_http = httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://gitcode.com",
                "Referer": "https://gitcode.com/",
                "X-Platform": "web",
                "X-App-Channel": "gitcode-fe",
                "X-App-Version": "0",
            },
        )

    def close(self) -> None:
        self._http.close()
        self._web_http.close()

    def __enter__(self) -> "GitCodeIssuesClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get_issue(self, repo: str, number: int) -> dict[str, Any]:
        result = self._request(
            "GET", f"/repos/{self._repo_path(repo)}/issues/{int(number)}"
        )
        return result if isinstance(result, dict) else {}

    def list_issue_comments(
        self,
        repo: str,
        number: int,
        *,
        per_page: int = 100,
        max_pages: int = 20,
    ) -> list[dict[str, Any]]:
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")
        if max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        path = f"/repos/{self._repo_path(repo)}/issues/{int(number)}/comments"
        results: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = self._request(
                "GET",
                path,
                params={"per_page": str(per_page), "page": str(page)},
            )
            if not isinstance(batch, list) or not batch:
                break
            results.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < per_page:
                break
        return results

    def list_issues(
        self,
        repo: str,
        *,
        state: str = "all",
        per_page: int = 100,
        max_pages: int = 2,
    ) -> list[dict[str, Any]]:
        """List repository issues, newest first, for mirror lookup."""
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")
        if max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        path = f"/repos/{self._repo_path(repo)}/issues"
        results: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = self._request(
                "GET",
                path,
                params={
                    "state": state,
                    "sort": "created",
                    "direction": "desc",
                    "per_page": str(per_page),
                    "page": str(page),
                },
            )
            if not isinstance(batch, list) or not batch:
                break
            results.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < per_page:
                break
        return results

    def create_issue(
        self,
        repo: str,
        title: str,
        body: str,
        *,
        issue_type: str | None = None,
        priority: str | int | None = None,
    ) -> dict[str, Any]:
        """Create an issue (title/body).

        ``issue_type`` / ``priority`` are applied afterward via
        ``update_issue_category_priority`` (web-api JWT), not on create.
        """
        del issue_type, priority
        owner, repo_name = self._split_repo(repo)
        return self._request(
            "POST",
            f"/repos/{owner}/issues",
            json={"repo": repo_name, "title": title, "body": body},
        )

    def update_issue(
        self,
        repo: str,
        number: int,
        *,
        title: str | None = None,
        body: str | None = None,
        state: str | None = None,
        labels: list[str] | None = None,
        priority: str | int | None = None,
        issue_type: str | None = None,
    ) -> dict[str, Any]:
        owner, repo_name = self._split_repo(repo)
        payload: dict[str, Any] = {"repo": repo_name}
        if title is not None:
            payload["title"] = title
        if body is not None:
            payload["body"] = body
            payload["description"] = body
        if state is not None:
            # GitCode PATCH expects state / state_event in {close, reopen}, not
            # GitHub-style closed/open (400: "input must in [reopen, close]").
            state_event = _gitcode_state_event(state)
            payload["state"] = state_event
            payload["state_event"] = state_event
        result: dict[str, Any] = {}
        if len(payload) > 1:
            patched = self._request(
                "PATCH",
                f"/repos/{owner}/issues/{int(number)}",
                json=payload,
            )
            result = patched if isinstance(patched, dict) else {}
        if labels is not None:
            self.replace_issue_labels(repo, number, labels)
        if priority is not None or issue_type is not None:
            self.update_issue_category_priority(
                repo, number, issue_category=issue_type, issue_priority=priority
            )
        if (
            len(payload) == 1
            and labels is None
            and priority is None
            and issue_type is None
        ):
            raise ValueError("update_issue requires at least one field")
        return result

    def invalidate_issue_type_cache(self, repo: str | None = None) -> None:
        """Drop cached type catalog (process-lifetime; new UI types otherwise stick)."""
        if repo is None:
            self._issue_type_cache.clear()
            return
        owner, repo_name = self._split_repo(repo)
        self._issue_type_cache.pop(f"{owner}/{repo_name}", None)

    def list_issue_types(
        self, repo: str, *, force_refresh: bool = False
    ) -> list[tuple[int, str]]:
        """Return ``[(type_id, title), ...]`` available for this repository.

        Merges:
        1. Enterprise / repo issue-type catalog endpoints (types configured in
           the project, including ones never used on an issue yet — e.g.
           ``Feature`` while all mirrored issues still default to
           ``Experience-Feedback``).
        2. Types observed on existing repo issues (always useful as a fallback
           when catalog endpoints 404).

        Note: GitCode's OpenAPI catalogs are often incomplete relative to the
        issue-type dropdown in the UI. Callers that need to *set* a type should
        still attempt write-by-name when this list misses.
        """
        owner, repo_name = self._split_repo(repo)
        cache_key = f"{owner}/{repo_name}"
        if not force_refresh:
            cached = self._issue_type_cache.get(cache_key)
            if cached is not None:
                return list(cached)

        catalog: list[tuple[int, str]] = []
        quota_exhausted = False

        for path in (
            f"/repos/{owner}/{repo_name}/issue_types",
            f"/enterprises/{owner}/issue_types",
            f"/enterprises/{owner}/issue_types/enterprise_issue_types",
            f"/enterprises/{owner}/issue_types/program_issue_types",
        ):
            try:
                raw = self._request("GET", path)
            except httpx.HTTPStatusError as exc:
                if is_gitcode_rate_limited(exc):
                    quota_exhausted = True
                    break
                continue
            catalog.extend(_parse_issue_type_entries(raw))

        # Types already used on issues (fills gaps when list endpoints are empty).
        raw: Any = []
        if not quota_exhausted:
            try:
                raw = self._request(
                    "GET",
                    f"/repos/{owner}/{repo_name}/issues",
                    params={"state": "all", "per_page": "100"},
                )
            except httpx.HTTPStatusError as exc:
                if is_gitcode_rate_limited(exc):
                    quota_exhausted = True
                raw = []
        if isinstance(raw, list):
            for issue in raw:
                if not isinstance(issue, dict):
                    continue
                detail = issue.get("issue_type_detail")
                if not isinstance(detail, dict):
                    continue
                type_id = _positive_int(detail.get("id"))
                title = str(detail.get("title") or "").strip()
                if type_id is not None and title:
                    catalog.append((type_id, title))

        seen: dict[int, str] = {}
        for type_id, title in catalog:
            seen.setdefault(type_id, title)
        catalog = [(i, t) for i, t in seen.items()]
        # A quota window would otherwise cache an empty catalog for the whole
        # process lifetime, silently disabling issue-type resolution.
        if not quota_exhausted:
            self._issue_type_cache[cache_key] = catalog
        return list(catalog)

    def resolve_issue_category(
        self, repo: str, name: str, *, force_refresh: bool = False
    ) -> tuple[int, str] | None:
        """Map a type title to ``(type_id, canonical_title)`` on this repo."""
        text = name.strip()
        if not text:
            return None
        catalog = self.list_issue_types(repo, force_refresh=force_refresh)
        if text.isdigit():
            type_id = int(text)
            for cid, title in catalog:
                if cid == type_id:
                    return cid, title
            return type_id, text
        needle = _normalize_type_key(text)
        for type_id, title in catalog:
            if _normalize_type_key(title) == needle:
                return type_id, title
        return None

    def resolve_issue_category_id(self, repo: str, name: str) -> int | None:
        resolved = self.resolve_issue_category(repo, name)
        return resolved[0] if resolved else None

    def update_issue_category_priority(
        self,
        repo: str,
        number: int,
        *,
        issue_category: str | None = None,
        issue_priority: str | int | None = None,
        issue_id: str | None = None,
    ) -> dict[str, Any]:
        """Set GitCode work-item type (and best-effort priority).

        Type changes require the web-api issuepr endpoint and a browser JWT
        (``GITCODE_WEB_TOKEN``). OpenAPI v5 PAT cannot write issue types.

        ``issue_priority`` should be the GitCode UI title (未指定/提示/一般/严重/致命).
        Numeric codes are still accepted for backward compatibility but names are
        preferred because priority ids are scoped per issue type.
        """
        del issue_id
        if issue_category is None and issue_priority is None:
            return {}

        canonical: str | None = None
        type_id: int | None = None
        catalog_miss = False
        if issue_category is not None and str(issue_category).strip():
            requested = str(issue_category).strip()
            resolved = self.resolve_issue_category(repo, requested)
            if resolved is None:
                # Types created after boot (or missing from incomplete OpenAPI
                # catalogs) stay invisible forever without a refresh.
                resolved = self.resolve_issue_category(
                    repo, requested, force_refresh=True
                )
            if resolved is None:
                catalog_miss = True
                canonical = requested
                log(
                    "bot3",
                    f"GitCode issue type {requested!r} not in API catalog on "
                    f"{repo} (known="
                    f"{[title for _, title in self.list_issue_types(repo)]!r}); "
                    f"trying web-api change_type by name",
                    verbose=True,
                )
            else:
                type_id, canonical = resolved
                log(
                    "bot3",
                    f"resolved GitCode issue type {requested!r} -> "
                    f"id={type_id} title={canonical!r} on {repo}",
                    verbose=True,
                )

        detail = self.get_issue(repo, number)
        project_id = _positive_int((detail.get("repository") or {}).get("id"))
        if project_id is None:
            raise RuntimeError(
                f"cannot update issue type on {repo}#{number}: missing project id"
            )

        result: dict[str, Any] = dict(detail) if isinstance(detail, dict) else {}
        if canonical is not None:
            current = ""
            type_detail = detail.get("issue_type_detail")
            if isinstance(type_detail, dict):
                current = str(type_detail.get("title") or "").strip()
            if not current:
                current = str(detail.get("issue_type") or "").strip()
            if _normalize_type_key(current) == _normalize_type_key(canonical):
                log(
                    "bot3",
                    f"GitCode issue type already {current!r} on {repo}#{number}; skip",
                    verbose=True,
                )
            else:
                try:
                    result = self._change_issue_type(
                        repo, number, project_id=project_id, type_name=canonical
                    )
                except Exception as exc:
                    if catalog_miss:
                        known = [title for _, title in self.list_issue_types(repo)]
                        raise LookupError(
                            f"no GitCode issue type matching {canonical!r} on "
                            f"{repo}; known={known!r}. Create a same-named type "
                            f"on GitCode (or rename the GitHub type) to enable "
                            f"sync. write-by-name failed: {exc}"
                        ) from exc
                    raise
                if catalog_miss:
                    # Successful write — remember the title for later resolves.
                    self.invalidate_issue_type_cache(repo)
        if issue_priority is not None and str(issue_priority).strip() != "":
            try:
                self._change_issue_priority(
                    repo,
                    number,
                    project_id=project_id,
                    priority=issue_priority,
                    current_detail=result if isinstance(result, dict) else detail,
                )
            except Exception as exc:  # noqa: BLE001 - priority is best-effort
                log(
                    "bot3",
                    f"issue priority update skipped {repo}#{number}: {exc}",
                    verbose=True,
                )
        return result if isinstance(result, dict) else {}

    def _change_issue_type(
        self,
        repo: str,
        number: int,
        *,
        project_id: int,
        type_name: str,
    ) -> dict[str, Any]:
        if not self._web_token:
            raise RuntimeError(
                "GITCODE_WEB_TOKEN not set; cannot change GitCode issue type "
                "(api.v5 PAT cannot write issue-extend types)"
            )
        path = (
            f"/issuepr/api/v1/issue/{project_id}/"
            f"issue-extend/change_type/{int(number)}"
        )
        try:
            self._web_request(
                "PUT",
                path,
                json={"new_type_name": type_name},
            )
        except httpx.HTTPStatusError as exc:
            # Idempotent: GitCode rejects setting the type to its current value.
            body = (exc.response.text or "") if exc.response is not None else ""
            if exc.response is not None and exc.response.status_code == 400 and (
                "修改类型不能修改自身" in body or "不能修改自身" in body
            ):
                log(
                    "bot3",
                    f"GitCode issue type already {type_name!r} on "
                    f"{repo}#{number} (api no-op)",
                    verbose=True,
                )
                return self.get_issue(repo, number)
            raise
        verified = self.get_issue(repo, number)
        actual = ""
        type_detail = verified.get("issue_type_detail")
        if isinstance(type_detail, dict):
            actual = str(type_detail.get("title") or "").strip()
        if not actual:
            actual = str(verified.get("issue_type") or "").strip()
        if _normalize_type_key(actual) != _normalize_type_key(type_name):
            raise RuntimeError(
                f"web-api change_type accepted but issue type is still "
                f"{actual!r}, wanted {type_name!r} on {repo}#{number}"
            )
        log(
            "bot3",
            f"set GitCode issue type {repo}#{number} -> {actual!r} "
            f"via web-api change_type",
            verbose=True,
        )
        return verified

    def _change_issue_priority(
        self,
        repo: str,
        number: int,
        *,
        project_id: int,
        priority: str | int,
        current_detail: dict[str, Any] | None = None,
    ) -> None:
        if not self._web_token:
            raise RuntimeError("GITCODE_WEB_TOKEN not set")
        target = str(priority).strip()
        if not target:
            return

        detail = current_detail if isinstance(current_detail, dict) else {}
        current = _priority_title_from_detail(detail)
        if current and _normalize_type_key(current) == _normalize_type_key(target):
            log(
                "bot3",
                f"GitCode issue priority already {current!r} on {repo}#{number}; skip",
                verbose=True,
            )
            return

        path = (
            f"/issuepr/api/v1/issue/{project_id}/"
            f"issue-extend/{int(number)}/change_priority"
        )
        # Prefer Chinese title (or any non-digit name). Numeric ids are type-scoped
        # and break across issue types (e.g. Feature lacks global code 5).
        self._web_request("PUT", path, json={"priority": target})
        log(
            "bot3",
            f"set GitCode issue priority {repo}#{number} -> {target!r} "
            f"via web-api change_priority",
            verbose=True,
        )

    def _load_web_auth_store(self) -> None:
        store = self._web_auth_store
        if store is None or not store.is_file():
            return
        try:
            raw = json.loads(store.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        access = str(raw.get("access_token") or "").strip()
        refresh = str(raw.get("refresh_token") or "").strip()
        if access:
            self._web_token = access
        if refresh:
            self._web_refresh_token = refresh

    def _save_web_auth_store(self) -> None:
        store = self._web_auth_store
        if store is None:
            return
        try:
            store.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "access_token": self._web_token,
                "refresh_token": self._web_refresh_token,
            }
            tmp = store.with_suffix(store.suffix + ".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(store)
            try:
                store.chmod(0o600)
            except OSError:
                pass
        except OSError as exc:
            log("bot3", f"failed to persist gitcode web auth: {exc}")

    def _refresh_web_token(self) -> None:
        if not self._web_refresh_token:
            raise RuntimeError(
                "GITCODE_WEB_REFRESH_TOKEN not set; cannot refresh web JWT"
            )
        if not self._web_token:
            raise RuntimeError("GITCODE_WEB_TOKEN empty; cannot refresh")
        url = f"{self._web_base_url}/uc/api/v1/user/token/refresh"
        response = self._web_http.post(
            url,
            data={"refresh_token": self._web_refresh_token},
            headers={"Authorization": f"Bearer {self._web_token}"},
        )
        if response.status_code >= 400:
            detail = (response.text or "").strip()[:300]
            raise RuntimeError(
                f"web token refresh failed status={response.status_code} "
                f"body={detail!r}"
            )
        body = _parse_response_json(response)
        # Responses vary: flat or nested under data.
        data = body.get("data") if isinstance(body, dict) else None
        source = data if isinstance(data, dict) else body if isinstance(body, dict) else {}
        access = str(
            source.get("access_token")
            or source.get("token")
            or ""
        ).strip()
        refresh = str(source.get("refresh_token") or "").strip()
        if not access:
            raise RuntimeError(
                f"web token refresh returned no access_token: {body!r}"[:300]
            )
        self._web_token = access
        if refresh:
            self._web_refresh_token = refresh
        self._save_web_auth_store()
        log("bot3", "refreshed GitCode web JWT")

    def _web_request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Authenticated request against web-api.gitcode.com (JWT)."""
        base_headers = dict(kwargs.pop("headers", {}) or {})
        request_kwargs = dict(kwargs)

        def send(*, allow_refresh: bool) -> Any:
            if not self._web_token:
                raise RuntimeError("GITCODE_WEB_TOKEN not set")
            headers = {
                **base_headers,
                "Authorization": f"Bearer {self._web_token}",
            }
            url = path if path.startswith("http") else f"{self._web_base_url}{path}"
            response = self._web_http.request(
                method, url, headers=headers, **request_kwargs
            )
            if response.status_code in (401, 425) and allow_refresh:
                self._refresh_web_token()
                return send(allow_refresh=False)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                detail = (exc.response.text or "").strip()
                if detail:
                    raise httpx.HTTPStatusError(
                        f"{exc} body={detail[:500]!r}",
                        request=exc.request,
                        response=exc.response,
                    ) from None
                raise
            return _parse_response_json(response)

        return retry_call(
            lambda: send(allow_refresh=True),
            max_attempts=self._retry_attempts,
            should_retry=_is_transient_gitcode_error,
        )

    def replace_issue_labels(
        self, repo: str, number: int, labels: list[str]
    ) -> list[dict[str, Any]]:
        """Replace all labels on an issue (PUT JSON array body)."""
        result = self._request(
            "PUT",
            f"/repos/{self._repo_path(repo)}/issues/{int(number)}/labels",
            json=list(labels),
        )
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        return []

    def add_issue_labels(
        self, repo: str, number: int, labels: list[str]
    ) -> list[dict[str, Any]]:
        """Add labels without replacing the existing set (POST JSON array body)."""
        if not labels:
            return []
        result = self._request(
            "POST",
            f"/repos/{self._repo_path(repo)}/issues/{int(number)}/labels",
            json=list(labels),
        )
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        return []

    def remove_issue_label(self, repo: str, number: int, name: str) -> None:
        """Remove one label; treat missing (404) as success."""
        label = name.strip()
        if not label:
            return
        path = (
            f"/repos/{self._repo_path(repo)}/issues/{int(number)}/labels/"
            f"{quote(label, safe='')}"
        )

        def send() -> None:
            response = self._http.delete(path)
            if response.status_code == 404:
                return
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                detail = (exc.response.text or "").strip()
                if detail:
                    raise httpx.HTTPStatusError(
                        f"{exc} body={detail[:500]!r}",
                        request=exc.request,
                        response=exc.response,
                    ) from None
                raise

        retry_call(
            send,
            max_attempts=self._retry_attempts,
            should_retry=_is_transient_gitcode_error,
        )

    def create_issue_comment(
        self, repo: str, number: int, body: str
    ) -> dict[str, Any]:
        result = self._request(
            "POST",
            f"/repos/{self._repo_path(repo)}/issues/{int(number)}/comments",
            json={"body": body},
        )
        return result if isinstance(result, dict) else {}

    def update_issue_comment(
        self, repo: str, comment_id: int, body: str
    ) -> dict[str, Any]:
        result = self._request(
            "PATCH",
            f"/repos/{self._repo_path(repo)}/issues/comments/{int(comment_id)}",
            json={"body": body},
        )
        return result if isinstance(result, dict) else {}

    def delete_issue_comment(self, repo: str, comment_id: int) -> None:
        """Delete an issue comment; treat missing (404) as success."""

        def send() -> None:
            response = self._http.delete(
                f"/repos/{self._repo_path(repo)}/issues/comments/{int(comment_id)}"
            )
            if response.status_code == 404:
                return
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                detail = (exc.response.text or "").strip()
                if detail:
                    raise httpx.HTTPStatusError(
                        f"{exc} body={detail[:500]!r}",
                        request=exc.request,
                        response=exc.response,
                    ) from None
                raise

        retry_call(
            send,
            max_attempts=self._retry_attempts,
            should_retry=_is_transient_gitcode_error,
        )

    def ensure_label(self, repo: str, name: str) -> bool:
        """Create a repository label if missing (best-effort).

        POSTs to the labels endpoint. Returns ``True`` when the label was
        created or already exists (HTTP 422/409 conflict, or a 400 whose body
        looks like a duplicate). Returns ``False`` on hard API/transport errors
        without raising — callers may still attempt to attach the label.
        """
        path = f"/repos/{self._repo_path(repo)}/labels"
        try:
            response = self._http.post(
                path,
                json={"name": name, "color": DEFAULT_LABEL_COLOR},
            )
        except httpx.TransportError:
            return False
        if response.status_code in (200, 201, 409, 422):
            return True
        if response.status_code == 400:
            text = (response.text or "").lower()
            if "exist" in text or "duplicate" in text or "already" in text:
                return True
        return False

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        def send() -> Any:
            response = self._http.request(method, path, **kwargs)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                detail = (exc.response.text or "").strip()
                if detail:
                    raise httpx.HTTPStatusError(
                        f"{exc} body={detail[:500]!r}",
                        request=exc.request,
                        response=exc.response,
                    ) from None
                raise
            return _parse_response_json(response)

        should_retry = (
            _never_reached_gitcode
            if method.upper() in _NON_IDEMPOTENT_METHODS
            else _is_transient_gitcode_error
        )
        return retry_call(
            send,
            max_attempts=self._retry_attempts,
            should_retry=should_retry,
        )

    @staticmethod
    def _split_repo(repo: str) -> tuple[str, str]:
        owner, separator, name = repo.strip().partition("/")
        if not separator or not owner or not name or "/" in name:
            raise ValueError(f"invalid gitcode repo: {repo}")
        return owner, name

    @classmethod
    def _repo_path(cls, repo: str) -> str:
        owner, name = cls._split_repo(repo)
        return f"{owner}/{name}"


def _parse_response_json(response: httpx.Response) -> Any:
    """Parse JSON; treat empty / non-JSON success bodies as ``{}``.

    ``PUT .../issues/{n}/labels`` often returns an empty body (docs: 「无」),
    which makes ``response.json()`` raise JSONDecodeError.
    """
    text = (response.text or "").strip()
    if not text:
        return {}
    try:
        return response.json()
    except json.JSONDecodeError:
        return {}


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _gitcode_state_event(state: str) -> str:
    """Map GitHub-style open/closed to GitCode state_event close/reopen."""
    normalized = str(state).strip().lower()
    mapping = {
        "closed": "close",
        "close": "close",
        "open": "reopen",
        "reopen": "reopen",
        "reopened": "reopen",
    }
    event = mapping.get(normalized)
    if event is None:
        raise ValueError(
            f"unsupported GitCode issue state {state!r}; expected open/closed"
        )
    return event


def _priority_title_from_detail(detail: Mapping[str, Any] | dict[str, Any]) -> str:
    priority_detail = detail.get("priority_detail")
    if isinstance(priority_detail, dict):
        title = str(priority_detail.get("title") or "").strip()
        if title:
            return title
    value = detail.get("priority")
    if isinstance(value, dict):
        return str(value.get("title") or value.get("name") or "").strip()
    return str(value or "").strip()


def _normalize_type_key(value: str) -> str:
    """Normalize type titles for matching (Bug-Report == bug_report == Bug Report)."""
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def _parse_issue_type_entries(raw: Any) -> list[tuple[int, str]]:
    items: list[Any]
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        nested = raw.get("data") or raw.get("list") or raw.get("issue_types") or []
        items = nested if isinstance(nested, list) else []
    else:
        return []
    out: list[tuple[int, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        type_id = _positive_int(item.get("id"))
        title = str(item.get("title") or item.get("name") or "").strip()
        if type_id is not None and title:
            out.append((type_id, title))
    return out
