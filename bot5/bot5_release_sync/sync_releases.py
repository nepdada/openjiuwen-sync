"""Sync GitCode releases to GitHub."""

from __future__ import annotations

import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from gitcode_api import GitCode, GitCodeError
from gitcode_api._exceptions import GitCodeHTTPStatusError
from gitcode_api._retry import is_quota_exhausted, response_reports_quota
from gitcode_api._models import Release as GCRelease

from shared.github_app import GitHubAppAuth
from shared.cross_platform_links import (
    GitcodeLookupFn,
    GitcodePrLookupFn,
    compose_gitcode_pr_lookups,
    prepare_gitcode_to_github_body,
)

from .config import Bot5Config
from .gitcode_assets import download_asset_to_file
from .github_client import GitHubRelease, GitHubReleaseClient
from .link_indexes import Bot1PrIndex, Bot3IssueIndex, Bot4PrIndex
from .notify import notify_if_configured


class Colors:
    BLUE = "\033[34m"
    GREEN = "\033[32m"
    RED = "\033[31m"
    END = "\033[0m"


@dataclass
class SyncRepoResult:
    upload_failures: int = 0
    sha_blocks: List[str] = field(default_factory=list)
    commit_blocks: List[str] = field(default_factory=list)
    sync_errors: List[str] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.upload_failures or self.sha_blocks or self.commit_blocks or self.sync_errors)


def normalize_sha(sha: str) -> str:
    return (sha or "").strip().lower()


def tag_sha_mismatch(
    *,
    gc_sha: str,
    gh_sha: Optional[str],
    require_match: bool,
) -> Optional[str]:
    """Return an error message when GitHub tag exists but differs from GitCode; else None."""
    if not require_match:
        return None
    gc = normalize_sha(gc_sha)
    if not gc:
        return "GitCode tag SHA is missing"
    if gh_sha is None:
        return None
    gh = normalize_sha(gh_sha)
    if gh and gh != gc:
        return f"GitHub tag -> {gh} != GitCode tag -> {gc}"
    return None


def sort_semantic_version(version: str) -> tuple[int, ...] | tuple[int, str]:
    """Sort key for tag names: semver-like tags first (ascending), then others lexicographically."""
    ver_list = version.removeprefix("v").removeprefix("V").split(".")[:3]
    ver_list = ver_list + ["0"] * (3 - len(ver_list))
    nums: list[int] = []
    for part in ver_list:
        match = re.match(r"(\d+)", part)
        if not match:
            return (1, version)
        nums.append(int(match.group(1)))
    return (0, nums[0], nums[1], nums[2], version)


_GITCODE_KEEP_ON_GITCODE_SUFFIXES = (
    "/issues/",
    "/merge_requests/",
    "/pulls/",
    "/pull/",
    "/-/issues/",
    "/-/merge_requests/",
    "/-/pulls/",
    "/-/pull/",
)


def _gitcode_repo_url_pattern(gc_user: str, gc_repo: str) -> re.Pattern[str]:
    user = re.escape(gc_user)
    repo = re.escape(gc_repo)
    return re.compile(
        rf"https://gitcode\.com/{user}/{repo}(?:/[^\s)\]\"'<>]*)?",
        re.IGNORECASE,
    )


def rewrite_release_body(
    body: str,
    *,
    gc_user: str,
    gc_repo: str,
    gh_user: str,
    gh_repo: str,
    issue_lookup: Optional[GitcodeLookupFn] = None,
    pr_lookup: Optional[GitcodePrLookupFn] = None,
) -> str:
    """Rewrite GitCode repo links to GitHub; map issue/PR links like Bot2 when lookups are set.

    Always neutralize bare ``#N`` so GitHub does not autolink ordinal numbers in release notes.
    """
    if not body:
        return body

    gc_prefix = f"https://gitcode.com/{gc_user}/{gc_repo}"
    gh_prefix = f"https://github.com/{gh_user}/{gh_repo}"
    pattern = _gitcode_repo_url_pattern(gc_user, gc_repo)

    def repl(match: re.Match[str]) -> str:
        url = match.group(0)
        suffix = url[len(gc_prefix) :]
        if any(suffix.startswith(prefix) for prefix in _GITCODE_KEEP_ON_GITCODE_SUFFIXES):
            return url
        return gh_prefix + suffix

    text = pattern.sub(repl, body)
    # Always neutralize; rewrite_gitcode_issue_links is a no-op without lookups.
    return prepare_gitcode_to_github_body(
        text,
        github_repo=f"{gh_user}/{gh_repo}",
        lookup=issue_lookup,
        pr_lookup=pr_lookup,
    )


def gc_is_prerelease(release: GCRelease) -> bool:
    if release.prerelease is not None:
        return bool(release.prerelease)
    if release.release_status:
        return release.release_status.lower() == "pre"
    return False


def format_size(num_bytes: int) -> tuple[int, str]:
    size = num_bytes
    unit = "B"
    for candidate in ("B", "KB", "MB", "GB"):
        unit = candidate
        if size < 1024:
            break
        size //= 1024
    return size, unit


def fetch_all_gc_releases(client: GitCode, page_size: int) -> Dict[str, GCRelease]:
    releases: Dict[str, GCRelease] = {}
    page = 1
    while True:
        batch = client.releases.list(per_page=page_size, page=page)
        for rel in batch:
            if rel.tag_name:
                releases[rel.tag_name] = rel
        if len(batch) < page_size:
            break
        page += 1
    return releases


@dataclass
class GcTagInfo:
    sha: str
    created_at: Optional[datetime] = None


def parse_api_datetime(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def tag_created_at(tag: Any) -> Optional[datetime]:
    """Best-effort tag time from GitCode (tagger date, else commit date)."""
    tagger = getattr(tag, "tagger", None)
    if tagger is not None:
        if isinstance(tagger, dict):
            parsed = parse_api_datetime(tagger.get("date"))
        else:
            parsed = parse_api_datetime(getattr(tagger, "date", None))
        if parsed is not None:
            return parsed

    commit = getattr(tag, "commit", None)
    if commit is not None:
        if isinstance(commit, dict):
            return parse_api_datetime(commit.get("date"))
        return parse_api_datetime(getattr(commit, "date", None))
    return None


def tag_age_days(created_at: datetime, *, now: Optional[datetime] = None) -> float:
    ref = now or datetime.now(timezone.utc)
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return (ref - created_at).total_seconds() / 86400.0


def should_skip_old_tag(
    tag_info: GcTagInfo,
    *,
    max_age_days: int,
    now: Optional[datetime] = None,
) -> bool:
    """Return True when tag is older than ``max_age_days`` (unknown date is never skipped)."""
    if max_age_days <= 0 or tag_info.created_at is None:
        return False
    return tag_age_days(tag_info.created_at, now=now) > max_age_days


def fetch_all_gc_tags(client: GitCode, page_size: int) -> Dict[str, GcTagInfo]:
    tags: Dict[str, GcTagInfo] = {}
    page = 1
    while True:
        batch = client.tags.list(per_page=page_size, page=page)
        for tag in batch:
            sha = tag_commit_sha(tag)
            if tag.name and sha:
                tags[tag.name] = GcTagInfo(sha=sha, created_at=tag_created_at(tag))
        if len(batch) < page_size:
            break
        page += 1
    return tags


def tag_commit_sha(tag: Any) -> str:
    commit = getattr(tag, "commit", None)
    if not commit:
        return ""
    if isinstance(commit, dict):
        return str(commit.get("sha") or commit.get("id") or "")
    return str(getattr(commit, "sha", None) or getattr(commit, "id", None) or "")


def release_asset_name(asset: Any) -> str:
    if isinstance(asset, dict):
        return str(asset.get("name") or "")
    return str(getattr(asset, "name", None) or "")


def release_asset_download_url(asset: Any) -> str:
    if isinstance(asset, dict):
        return str(asset.get("browser_download_url") or "")
    return str(getattr(asset, "browser_download_url", None) or "")


_GC_ARCHIVE_EXTENSIONS = (".tar.gz", ".tar.bz2", ".zip", ".tar")
_GITHUB_AUTO_SOURCE_EXTENSIONS = (".tar.gz", ".zip")


def tag_name_variants(tag: str) -> set[str]:
    variants = {tag}
    if tag.startswith("v"):
        variants.add(tag[1:])
    else:
        variants.add(f"v{tag}")
    return variants


def _archive_extension(file_name: str) -> Optional[str]:
    for ext in _GC_ARCHIVE_EXTENSIONS:
        if file_name.endswith(ext):
            return ext
    return None


def is_gc_tag_source_bundle_name(name: str, *, tag: str, repo: str) -> bool:
    """True when ``name`` looks like a GitCode auto-generated source bundle for ``tag``."""
    ext = _archive_extension(name)
    if ext is None:
        return False
    variants = tag_name_variants(tag)
    for variant in variants:
        if name == f"{variant}{ext}":
            return True
        if name == f"{repo}-{variant}{ext}":
            return True
        bare = variant.lstrip("v")
        if bare != variant and name == f"{repo}-{bare}{ext}":
            return True
    return False


def is_gc_auto_source_package(asset: Any, *, tag: str, repo: str) -> bool:
    """Skip only bundles GitHub already provides (Source code zip / tar.gz)."""
    name = release_asset_name(asset)
    if not name:
        return False

    ext = _archive_extension(name)
    if ext not in _GITHUB_AUTO_SOURCE_EXTENSIONS:
        return False

    if is_gc_tag_source_bundle_name(name, tag=tag, repo=repo):
        return True

    url = release_asset_download_url(asset)
    return "/-/archive/" in url


def github_asset_upload_name(file_name: str, *, tag: str, repo: str) -> str:
    """Map GitCode API asset names to GitHub upload names."""
    for ext in _GC_ARCHIVE_EXTENSIONS:
        if not file_name.endswith(ext):
            continue
        stem = file_name[: -len(ext)]
        if stem in tag_name_variants(tag):
            return f"{repo}-{tag}{ext}"
        return file_name
    return file_name


def github_user_asset_names(gh_rel: GitHubRelease) -> set[str]:
    """GitHub release asset names excluding platform-generated source bundles."""
    out: set[str] = set()
    for asset in gh_rel.assets:
        name = asset.name
        if not name:
            continue
        if name.startswith("Source code"):
            continue
        out.add(name)
    return out


def _http_error_detail(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        body = (exc.response.text or "").strip()
        if body:
            return f"{exc}; response: {body[:500]}"
    return str(exc)


_RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})


def _is_gitcode_quota_error(exc: BaseException) -> bool:
    """True when GitCode rejected the call for hourly quota, including 5xx wrapping 429.

    Retrying inside the same quota window only burns more quota, so these must
    fail immediately and wait for the next sync cycle.
    """
    if isinstance(exc, GitCodeHTTPStatusError):
        return is_quota_exhausted(exc.status_code, getattr(exc, "payload", None))
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            url = str(exc.response.request.url).lower()
        except RuntimeError:
            url = ""
        # GitHub throttling has its own window; never treat it as GitCode quota.
        if url and "gitcode.com" not in url:
            return False
        return response_reports_quota(exc.response)
    return False


def _retry_transient(action, *, retries: int, label: str):
    """Retry ``action`` on transient network / rate-limit errors; return its result."""
    last_exc: Optional[BaseException] = None
    for attempt in range(retries + 1):
        try:
            return action()
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            if exc.response.status_code == 422 and "already_exists" in exc.response.text:
                return None
            if exc.response.status_code not in _RETRYABLE_HTTP_STATUS or attempt >= retries:
                raise
            if _is_gitcode_quota_error(exc):
                raise
        except GitCodeHTTPStatusError as exc:
            # Streamed GitCode downloads raise this instead of httpx.HTTPStatusError.
            last_exc = exc
            if exc.status_code not in _RETRYABLE_HTTP_STATUS or attempt >= retries:
                raise
            if _is_gitcode_quota_error(exc):
                raise
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError, OSError) as exc:
            last_exc = exc
            if attempt >= retries:
                raise
        if attempt < retries:
            delay = min(30.0, 2.0**attempt)
            print(
                f"{Colors.BLUE}  ~ retry {label} ({attempt + 1}/{retries}) in {delay:.0f}s: "
                f"{last_exc}{Colors.END}",
                flush=True,
            )
            time.sleep(delay)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"retry exhausted: {label}")


def _upload_to_github(
    gh_client: GitHubReleaseClient,
    owner: str,
    repo: str,
    gh_rel: GitHubRelease,
    file_name: str,
    file_path: Path,
    upload_timeout: float,
    *,
    gh_http_lock: threading.Lock,
    release_lock: threading.Lock,
    upload_retries: int,
) -> None:
    def do_upload() -> None:
        with gh_http_lock:
            with release_lock:
                gh_client.upload_asset(
                    gh_rel.upload_url,
                    file_name=file_name,
                    content=file_path,
                    upload_timeout=upload_timeout,
                    owner=owner,
                    repo=repo,
                    release_id=gh_rel.id,
                )

    _retry_transient(do_upload, retries=upload_retries, label=f"upload {file_name}")


def sync_repo_releases(
    cfg: Bot5Config,
    *,
    gh_user: str,
    gh_repo: str,
    gc_user: str,
    gc_repo: str,
    gh_client: GitHubReleaseClient,
    issue_lookup: Optional[GitcodeLookupFn] = None,
    pr_lookup: Optional[GitcodePrLookupFn] = None,
) -> SyncRepoResult:
    """Sync releases for one mirrored repo pair."""
    assets_re = re.compile(cfg.assets_pattern)
    result = SyncRepoResult()

    try:
        with GitCode(
            api_key=cfg.gitcode_token,
            owner=gc_user,
            repo=gc_repo,
            base_url=cfg.gitcode_api,
            timeout=cfg.upload_timeout,
        ) as gc_client:
            gh_releases = {
                rel.tag_name: rel
                for rel in gh_client.list_releases(gh_user, gh_repo, page_size=cfg.page_size)
            }
            gc_releases = fetch_all_gc_releases(gc_client, cfg.page_size)
            gc_tags = fetch_all_gc_tags(gc_client, cfg.page_size)

            gh_http_lock = threading.Lock()
            release_locks: Dict[int, threading.Lock] = {}
            quota_exhausted = False

            for tag in sorted(gc_tags, key=sort_semantic_version):
                if tag not in gc_releases:
                    continue

                tag_info = gc_tags[tag]
                if should_skip_old_tag(tag_info, max_age_days=cfg.skip_tags_older_than_days):
                    age_days = tag_age_days(tag_info.created_at)  # type: ignore[arg-type]
                    print(
                        f"{Colors.BLUE}  >  skip old tag: {tag}"
                        f" ({age_days:.0f}d > {cfg.skip_tags_older_than_days}d){Colors.END}",
                        flush=True,
                    )
                    continue

                gc_rel = gc_releases[tag]
                release_name = gc_rel.name or tag
                body = rewrite_release_body(
                    gc_rel.body or "",
                    gc_user=gc_user,
                    gc_repo=gc_repo,
                    gh_user=gh_user,
                    gh_repo=gh_repo,
                    issue_lookup=issue_lookup,
                    pr_lookup=pr_lookup,
                )
                target_sha = tag_info.sha or gc_rel.target_commitish or ""
                prerelease = gc_is_prerelease(gc_rel)

                try:
                    gh_tag_sha = gh_client.get_tag_commit_sha(gh_user, gh_repo, tag)
                except httpx.HTTPError as exc:
                    msg = f"{gh_user}/{gh_repo} tag {tag}: cannot read GitHub tag SHA ({exc})"
                    result.sync_errors.append(msg)
                    print(f"{Colors.RED}  x {msg}{Colors.END}", flush=True)
                    continue

                mismatch = tag_sha_mismatch(
                    gc_sha=target_sha,
                    gh_sha=gh_tag_sha,
                    require_match=cfg.require_tag_sha_match,
                )
                if mismatch:
                    msg = f"{gh_user}/{gh_repo} tag {tag}: {mismatch} (release sync blocked)"
                    result.sha_blocks.append(msg)
                    print(f"{Colors.RED}  x skip tag SHA mismatch: {msg}{Colors.END}", flush=True)
                    continue

                gh_rel: Optional[GitHubRelease] = gh_releases.get(tag)
                try:
                    if gh_rel is None:
                        if gh_tag_sha is None:
                            if not normalize_sha(target_sha):
                                msg = (
                                    f"{gh_user}/{gh_repo} tag {tag}: GitCode tag SHA is missing"
                                    f" (release sync paused for repo)"
                                )
                                result.commit_blocks.append(msg)
                                print(f"{Colors.RED}  x {msg}{Colors.END}", flush=True)
                                break
                            try:
                                if not gh_client.commit_exists(gh_user, gh_repo, target_sha):
                                    short = normalize_sha(target_sha)[:7]
                                    msg = (
                                        f"{gh_user}/{gh_repo} tag {tag}: commit {short} not on GitHub"
                                        f" (release sync paused for repo)"
                                    )
                                    result.commit_blocks.append(msg)
                                    print(f"{Colors.RED}  x {msg}{Colors.END}", flush=True)
                                    break
                            except httpx.HTTPError as exc:
                                msg = (
                                    f"{gh_user}/{gh_repo} tag {tag}: cannot verify commit on GitHub"
                                    f" ({exc}) (release sync paused for repo)"
                                )
                                result.commit_blocks.append(msg)
                                print(f"{Colors.RED}  x {msg}{Colors.END}", flush=True)
                                break
                        gh_rel = gh_client.create_release(
                            gh_user,
                            gh_repo,
                            tag_name=tag,
                            name=release_name,
                            body=body,
                            target_commitish=target_sha,
                            prerelease=prerelease,
                        )
                        gh_releases[tag] = gh_rel
                        print(
                            f"{Colors.GREEN}Create: {gh_user}/{gh_repo} {release_name}{Colors.END}",
                            flush=True,
                        )
                        gh_uploaded_assets: set[str] = set()
                    else:
                        if (
                            gh_rel.name != release_name
                            or gh_rel.body != body
                            or gh_rel.prerelease != prerelease
                        ):
                            gh_rel = gh_client.update_release(
                                gh_user,
                                gh_repo,
                                gh_rel.id,
                                name=release_name,
                                body=body,
                                prerelease=prerelease,
                            )
                            gh_releases[tag] = gh_rel
                            print(
                                f"{Colors.GREEN}Update: {gh_user}/{gh_repo} {release_name}{Colors.END}",
                                flush=True,
                            )
                        else:
                            print(
                                f"{Colors.BLUE}Exists: {gh_user}/{gh_repo} {release_name}{Colors.END}",
                                flush=True,
                            )
                        gh_uploaded_assets = github_user_asset_names(gh_rel)
                except httpx.HTTPError as exc:
                    msg = f"{gh_user}/{gh_repo} tag {tag}: release create/update failed ({exc})"
                    result.sync_errors.append(msg)
                    print(f"{Colors.RED}  x {msg}{Colors.END}", flush=True)
                    continue

                for asset in gc_rel.assets or []:
                    file_name = release_asset_name(asset)
                    if not file_name:
                        continue
                    if not cfg.sync_source_packages and is_gc_auto_source_package(
                        asset, tag=tag, repo=gc_repo
                    ):
                        print(
                            f"{Colors.BLUE}  >  skip source package: {file_name}"
                            f" (GitHub auto-generates Source code zip/tar.gz only){Colors.END}",
                            flush=True,
                        )
                        continue
                    if not assets_re.fullmatch(file_name):
                        print(f"{Colors.RED}  >  ignored!: {file_name}{Colors.END}", flush=True)
                        continue

                    upload_name = github_asset_upload_name(file_name, tag=tag, repo=gc_repo)
                    if upload_name in gh_uploaded_assets or file_name in gh_uploaded_assets:
                        print(f"{Colors.BLUE}  >  existing: {upload_name}{Colors.END}", flush=True)
                        continue

                    tmp_path: Optional[Path] = None
                    try:
                        cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
                        safe_suffix = re.sub(r"[^\w.\-]+", "_", file_name)[:80]
                        tmp_file = tempfile.NamedTemporaryFile(
                            prefix="bot5-asset-",
                            suffix=f"-{safe_suffix}",
                            dir=str(cfg.tmp_dir),
                            delete=False,
                        )
                        tmp_path = Path(tmp_file.name)
                        tmp_file.close()
                    except OSError as exc:
                        result.upload_failures += 1
                        msg = (
                            f"{gh_user}/{gh_repo} tag {tag}: fail to create spool for {file_name} "
                            f"({exc})"
                        )
                        result.sync_errors.append(msg)
                        print(
                            f"{Colors.RED}  x fail to create spool for {file_name}:{Colors.END} {exc}",
                            flush=True,
                        )
                        continue

                    try:

                        def do_download() -> int:
                            return download_asset_to_file(
                                gc_client,
                                tmp_path,
                                tag=tag,
                                file_name=file_name,
                                browser_download_url=release_asset_download_url(asset) or None,
                                download_timeout=cfg.upload_timeout,
                            )

                        try:
                            file_size = _retry_transient(
                                do_download,
                                retries=cfg.upload_retries,
                                label=f"download {file_name}",
                            )
                        except (GitCodeError, httpx.HTTPError, OSError) as exc:
                            if _is_gitcode_quota_error(exc):
                                # Every remaining asset would fail the same way until the
                                # hour rolls over; one alert line beats one per asset.
                                msg = (
                                    f"{gc_user}/{gc_repo} tag {tag}: GitCode API quota exhausted"
                                    f" (asset sync paused for repo, retried next cycle)"
                                )
                                result.sync_errors.append(msg)
                                print(f"{Colors.RED}  x {msg}{Colors.END}", flush=True)
                                quota_exhausted = True
                                break
                            result.upload_failures += 1
                            msg = (
                                f"{gh_user}/{gh_repo} tag {tag}: fail to download {file_name} from GitCode "
                                f"({_http_error_detail(exc) if isinstance(exc, httpx.HTTPError) else exc})"
                            )
                            result.sync_errors.append(msg)
                            print(
                                f"{Colors.RED}  x fail to download {file_name} from GitCode:{Colors.END} {exc}",
                                flush=True,
                            )
                            continue

                        release_lock = release_locks.setdefault(gh_rel.id, threading.Lock())
                        start = time.time()
                        if upload_name != file_name:
                            print(
                                f"{Colors.RED}  + uploading: {file_name} -> {upload_name}{Colors.END}",
                                flush=True,
                            )
                        else:
                            print(f"{Colors.RED}  + uploading: {upload_name}{Colors.END}", flush=True)
                        try:
                            _upload_to_github(
                                gh_client,
                                gh_user,
                                gh_repo,
                                gh_rel,
                                upload_name,
                                tmp_path,
                                cfg.upload_timeout,
                                gh_http_lock=gh_http_lock,
                                release_lock=release_lock,
                                upload_retries=cfg.upload_retries,
                            )
                            minutes = (time.time() - start) / 60
                            size, unit = format_size(int(file_size or tmp_path.stat().st_size))
                            print(
                                f"{Colors.GREEN}\t> uploaded: {upload_name} ({size} {unit}, {minutes:5g} min){Colors.END}",
                                flush=True,
                            )
                        except (httpx.TimeoutException, GitCodeError, httpx.HTTPError, OSError) as exc:
                            result.upload_failures += 1
                            minutes = (time.time() - start) / 60
                            try:
                                actual = tmp_path.stat().st_size
                            except OSError:
                                actual = int(file_size or 0)
                            size, unit = format_size(actual)
                            detail = _http_error_detail(exc) if isinstance(exc, httpx.HTTPError) else str(exc)
                            msg = f"{gh_user}/{gh_repo}: fail to upload {upload_name} ({detail})"
                            result.sync_errors.append(msg)
                            print(
                                f"{Colors.RED}\tx fail to upload {upload_name} ({size} {unit}, {minutes:5g} min):{Colors.END} {exc}",
                                flush=True,
                            )
                    finally:
                        if tmp_path is not None:
                            try:
                                tmp_path.unlink(missing_ok=True)
                            except OSError:
                                pass

                if quota_exhausted:
                    break
    except (GitCodeError, httpx.HTTPError) as exc:
        if _is_gitcode_quota_error(exc):
            msg = (
                f"{gc_user}/{gc_repo}: GitCode API quota exhausted"
                f" (release sync paused for repo, retried next cycle)"
            )
        else:
            msg = f"{gc_user}/{gc_repo}: API error ({exc})"
        result.sync_errors.append(msg)
        print(f"{Colors.RED}[bot5] {msg}{Colors.END}", flush=True)

    return result


def build_sync_report(
    *,
    pair_results: Dict[str, SyncRepoResult],
) -> str:
    now = datetime.now(timezone.utc).astimezone()
    lines = [f"[bot5] release sync 告警 {now.strftime('%Y-%m-%d %H:%M:%S %z')}", ""]

    for pair_label, res in pair_results.items():
        if not res.has_problems:
            continue
        lines.append(f"## {pair_label}")
        for item in res.sha_blocks:
            lines.append(f"⚠️ tag SHA 不一致（已跳过）: {item}")
        for item in res.commit_blocks:
            lines.append(f"⚠️ GitHub 缺少 commit（已暂停该仓 release 同步）: {item}")
        for item in res.sync_errors:
            lines.append(f"❌ {item}")
        if res.upload_failures:
            lines.append(f"❌ 附件上传失败次数: {res.upload_failures}")
        lines.append("")

    lines.append(
        "动作: 先确保镜像已把 GitCode tag 对应 commit 推到 GitHub，"
        "并对齐两边 tag 指向的 commit，再重跑 bot5 release sync。"
    )
    return "\n".join(lines).rstrip() + "\n"


def run_sync(cfg: Bot5Config) -> int:
    """Sync all mapped repos. Exit code: 0 ok, 2 if any failure or blocked tag."""
    pair_results: Dict[str, SyncRepoResult] = {}
    auth = GitHubAppAuth(cfg.github_app)
    print("[bot5] GitHub auth: GitHub App (shared with bot0)", flush=True)

    issue_index = Bot3IssueIndex(cfg.bot3_state_file, mirror_map=cfg.mirror_map)
    bot1_pr_index = Bot1PrIndex(cfg.bot1_state_file, mirror_map=cfg.mirror_map)
    bot4_pr_index = Bot4PrIndex(cfg.bot4_state_file, mirror_map=cfg.mirror_map)
    issue_lookup = issue_index.lookup if cfg.bot3_state_file is not None else None
    pr_lookup = compose_gitcode_pr_lookups(
        bot1_pr_index.lookup_by_gitcode if cfg.bot1_state_file is not None else None,
        bot4_pr_index.lookup if cfg.bot4_state_file is not None else None,
    )
    print(
        "[bot5] link rewrite state: "
        f"bot3={cfg.bot3_state_file or 'none'} "
        f"bot1={cfg.bot1_state_file or 'none'} "
        f"bot4={cfg.bot4_state_file or 'none'}",
        flush=True,
    )

    try:
        with GitHubReleaseClient(auth.get_token) as gh_client:
            for github_full, target in sorted(cfg.mirror_map.entries.items()):
                if "/" not in github_full:
                    msg = f"invalid github repo key in BOT_MIRROR_MAP: {github_full!r}"
                    pair_results[github_full] = SyncRepoResult(sync_errors=[msg])
                    print(f"{Colors.RED}[bot5] {msg}{Colors.END}", flush=True)
                    continue
                gh_user, gh_repo = github_full.split("/", 1)
                gc_user, gc_repo = target.gitcode_owner, target.gitcode_repo
                label = f"{gc_user}/{gc_repo} -> {gh_user}/{gh_repo}"
                print(f"[bot5] releases {label}", flush=True)
                pair_results[label] = sync_repo_releases(
                    cfg,
                    gh_user=gh_user,
                    gh_repo=gh_repo,
                    gc_user=gc_user,
                    gc_repo=gc_repo,
                    gh_client=gh_client,
                    issue_lookup=issue_lookup,
                    pr_lookup=pr_lookup,
                )
    finally:
        auth.close()

    if any(res.has_problems for res in pair_results.values()):
        report = build_sync_report(pair_results=pair_results)
        print(report, end="", flush=True)
        notify_if_configured(report, subject="[ProwX] bot5 release sync failed")
        return 2
    return 0


def main() -> int:
    from .config import load_config

    try:
        cfg = load_config()
    except (ValueError, FileNotFoundError) as exc:
        print(f"[bot5] ERROR: {exc}", file=sys.stderr)
        return 1
    return run_sync(cfg)
