# Bot 0 GitHub App Auth Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Bot 0 main-repo GitHub PAT with `openjiuwen-release-bot` GitHub App installation tokens (shared by prod + studio), while keeping `GITHUB_FORK_TOKEN` as a separate PAT for fork-repo ops.

**Architecture:** Reuse `shared.github_app` like Bot 1/2. Prefer App over PAT in `load_config`. Mint tokens via a small `github_auth.py` helper. `GitHubSyncClient` accepts a static token or callable provider (Bot 2 pattern). Deployments mount shared Secret `bot0-github-app` from `/opt/prowx-secrets/openjiuwen-release-bot.pem`.

**Tech Stack:** Python 3.10+, httpx, PyJWT[crypto], shared.github_app, Kubernetes Secrets/Deployments, pytest.

**Spec:** `docs/superpowers/specs/2026-07-22-bot0-github-app-auth-design.md`

## Global Constraints

- Main-repo auth: GitHub App preferred; PAT fallback when App unset (Bot 1/2 style).
- App identity: `openjiuwen-release-bot`; host PEM `/opt/prowx-secrets/openjiuwen-release-bot.pem`.
- Prod + studio share one K8s Secret: `bot0-github-app`.
- Fork ops keep `GITHUB_FORK_TOKEN` PAT; never substitute installation token for fork.
- Do not log tokens or PEM contents.
- Add `PyJWT[crypto]>=2.8` to bot0 dependencies (required by shared.github_app; bot1/2/3 already have it).

## File map

| File | Role |
|------|------|
| `bot0/bot0_gitcode_sync/config.py` | Load App creds; fork-token rules; `github_remote_url(..., token=)` |
| `bot0/bot0_gitcode_sync/github_auth.py` | **Create** — process-cached `GitHubAppAuth` + `resolve_github_token` |
| `bot0/bot0_gitcode_sync/github_client.py` | Token provider / request auth hook |
| `bot0/bot0_gitcode_sync/handler.py` | Construct client with provider |
| `bot0/bot0_gitcode_sync/comment_sync/worker.py` | Same |
| `bot0/bot0_gitcode_sync/native_pr_exporter.py` | Upstream client via provider; fork still PAT |
| `bot0/bot0_gitcode_sync/__main__.py` | Startup `github auth=app\|pat` log |
| `bot0/pyproject.toml` | Add PyJWT[crypto] |
| `bot0/deploy/bot0-deploy.yaml` | App Secret mount; optional PAT |
| `bot0/deploy/bot0-deploy-studio.yaml` | Same shared Secret |
| `bot0/bot0.env.example` | App env comments |
| `bot0/DEPLOY-UBUNTU-K8S.md` | Secret create + App section |
| `bot0/tests/test_config.py` | **Create** — App vs PAT config tests |
| `bot0/tests/test_github_auth.py` | **Create** — resolve_github_token tests |
| `bot0/tests/test_github_client.py` | Provider auth hook test |

---

### Task 1: Config prefers GitHub App over PAT

**Files:**
- Modify: `bot0/pyproject.toml` (add `PyJWT[crypto]>=2.8`)
- Modify: `bot0/bot0_gitcode_sync/config.py`
- Create: `bot0/tests/test_config.py`

**Interfaces:**
- Consumes: `shared.github_app.GitHubAppCredentials`, `load_github_app_credentials_from_env`
- Produces:
  - `Bot0Config.github_app: Optional[GitHubAppCredentials] = None`
  - `Bot0Config.uses_github_app -> bool`
  - `Bot0Config.github_fork_token_configured: bool = False`
  - `Bot0Config.github_remote_url(github_repo: str, *, token: str | None = None) -> str`
  - `load_config` raises `ValueError` matching `GitHub auth required` when neither App nor PAT

- [ ] **Step 1: Add PyJWT dependency**

In `bot0/pyproject.toml` dependencies list, add next to httpx:

```toml
dependencies = [
    "httpx>=0.27",
    "PyJWT[crypto]>=2.8",
]
```

- [ ] **Step 2: Write failing config tests**

Create `bot0/tests/test_config.py`:

```python
"""Bot 0 config: GitHub App vs PAT."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from bot0_gitcode_sync.config import load_config


def _clear_github_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "GITHUB_APP_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_PRIVATE_KEY_FILE",
        "GITHUB_APP_INSTALLATION_ID",
        "GITHUB_APP_ACCOUNT",
    ):
        monkeypatch.delenv(name, raising=False)


def _write_pem(tmp_path: Path) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    path = tmp_path / "release-bot.pem"
    path.write_text(pem, encoding="utf-8")
    return path


def test_load_config_prefers_github_app_over_pat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pem_path = _write_pem(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat-should-be-ignored")
    monkeypatch.setenv("GITHUB_APP_ID", "424242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is True
    assert config.github_app is not None
    assert config.github_app.app_id == "424242"
    assert config.github_app.installation_id == "999"
    assert config.github_token == ""


def test_load_config_falls_back_to_pat_without_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is False
    assert config.github_app is None
    assert config.github_token == "gh-pat"
    assert config.github_fork_token == "gh-pat"
    assert config.github_fork_token_configured is False


def test_load_config_app_mode_does_not_fallback_fork_to_app_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem_path = _write_pem(tmp_path)
    monkeypatch.delenv("GITHUB_FORK_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_FORK_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GITHUB_APP_ID", "424242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is True
    assert config.github_fork_token == ""
    assert config.github_fork_token_configured is False


def test_load_config_keeps_explicit_fork_token_with_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem_path = _write_pem(tmp_path)
    monkeypatch.setenv("GITHUB_APP_ID", "424242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.setenv("GITHUB_FORK_TOKEN", "fork-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.github_fork_token == "fork-pat"
    assert config.github_fork_token_configured is True


def test_load_config_requires_github_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    with pytest.raises(ValueError, match="GitHub auth required"):
        load_config(env_dir=tmp_path)


def test_github_remote_url_uses_explicit_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.setenv(
        "GITHUB_CLONE_URL_TEMPLATE",
        "https://x-access-token:{token}@github.com/{owner}/{repo}.git",
    )

    config = load_config(env_dir=tmp_path)
    url = config.github_remote_url("acme/demo", token="fresh-install-token")
    assert url == "https://x-access-token:fresh-install-token@github.com/acme/demo.git"
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/test_config.py -v`

Expected: FAIL (missing fields / still requires GITHUB_TOKEN only)

- [ ] **Step 4: Implement config changes**

In `bot0/bot0_gitcode_sync/config.py`:

1. Import:

```python
from shared.github_app import GitHubAppCredentials, load_github_app_credentials_from_env
```

2. Add fields at the **end** of `Bot0Config` (defaults so existing test helpers keep working):

```python
    github_app: Optional[GitHubAppCredentials] = None
    github_fork_token_configured: bool = False

    @property
    def uses_github_app(self) -> bool:
        return self.github_app is not None
```

3. Change `github_remote_url` to:

```python
    def github_remote_url(self, github_repo: str, *, token: str | None = None) -> str:
        owner, repo = github_repo.split("/", 1)
        return self.github_clone_url_template.format(
            token=self.github_token if token is None else token,
            owner=owner,
            repo=repo,
        )
```

4. Add helper (near other private helpers):

```python
def _default_github_app_account(mirror_map: MirrorMap) -> str:
    for repo in sorted(mirror_map.mapped_github_repos()):
        if "/" in repo:
            return repo.split("/", 1)[0]
    return ""


Import `DEFAULT_GITHUB_FORK_TOKEN_FILES` from `shared.config` at the top of the file, then:

```python
def _explicit_github_fork_token() -> str:
    token = os.getenv("GITHUB_FORK_TOKEN", "").strip()
    if not token:
        token = read_token_file(
            os.getenv("GITHUB_FORK_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_FORK_TOKEN_FILES)
        )
    return token
```

5. In `load_config`, after loading env file / mirror_map, replace github token block with:

```python
    github_app = load_github_app_credentials_from_env()
    if github_app is not None and not github_app.installation_id and not github_app.account_login:
        account = os.getenv("GITHUB_APP_ACCOUNT", "").strip() or _default_github_app_account(
            mirror_map
        )
        if account:
            github_app = GitHubAppCredentials(
                app_id=github_app.app_id,
                private_key_pem=github_app.private_key_pem,
                installation_id=github_app.installation_id,
                account_login=account,
            )

    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    if not github_token:
        github_token = read_token_file(
            os.getenv("GITHUB_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_TOKEN_FILES)
        )

    if github_app is None and not github_token:
        raise ValueError(
            "GitHub auth required: set GITHUB_APP_ID + private key "
            "(openjiuwen-release-bot), or GITHUB_TOKEN / GITHUB_TOKEN_FILE"
        )

    explicit_fork = _explicit_github_fork_token()
    if explicit_fork:
        github_fork_token = explicit_fork
        fork_configured = True
    elif github_app is None:
        github_fork_token = github_token
        fork_configured = False
    else:
        github_fork_token = ""
        fork_configured = False

    # when App configured, clear stored PAT so callers cannot accidentally use it
    stored_github_token = "" if github_app is not None else github_token
```

Pass into `Bot0Config(...)`:

```python
        github_token=stored_github_token,
        github_fork_token=github_fork_token,
        github_app=github_app,
        github_fork_token_configured=fork_configured,
```

Remove the old `resolve_github_fork_token(fallback=github_token)` call (or keep import only if still used elsewhere — remove unused import).

Also move `mirror_map = load_mirror_map(...)` **before** the App account default (it already is before the github_token raise today — ensure order: env → mirror_map → github_app → tokens).

- [ ] **Step 5: Run config tests**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/test_config.py -v`

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add bot0/pyproject.toml bot0/bot0_gitcode_sync/config.py bot0/tests/test_config.py
git commit -m "$(cat <<'EOF'
Add Bot0 config support for GitHub App auth over PAT.

EOF
)"
```

---

### Task 2: `resolve_github_token` helper

**Files:**
- Create: `bot0/bot0_gitcode_sync/github_auth.py`
- Create: `bot0/tests/test_github_auth.py`

**Interfaces:**
- Consumes: `Bot0Config.github_app`, `Bot0Config.github_token`, `shared.github_app.GitHubAppAuth`
- Produces: `resolve_github_token(config: Bot0Config) -> str`

- [ ] **Step 1: Write failing tests**

Create `bot0/tests/test_github_auth.py`:

```python
"""Bot 0 GitHub token resolution (App vs PAT)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.github_auth import resolve_github_token
from shared.config import MirrorMap, MirrorTarget
from shared.github_app import GitHubAppCredentials


def _base_config(tmp_path: Path, **overrides: object) -> Bot0Config:
    mirror = MirrorMap(
        entries={
            "acme/demo": MirrorTarget(gitcode_owner="gc", gitcode_repo="demo"),
        }
    )
    defaults = dict(
        github_token="gh-pat",
        github_fork_token="gh-pat",
        gitcode_token="gc",
        mirror_map=mirror,
        github_clone_url_template="https://x-access-token:{token}@github.com/{owner}/{repo}.git",
        gitcode_clone_url_template="https://oauth2:{token}@gitcode.com/{owner}/{repo}.git",
        state_file=tmp_path / "state.json",
        git_workdir=tmp_path / "git",
        force_push=True,
        push_retry_attempts=3,
        api_retry_attempts=3,
        listen_host="127.0.0.1",
        listen_port=8082,
        webhook_secret="",
        skip_git_sync=True,
        default_github_repo="",
        merged_label="merged",
        merge_github_pr=False,
        github_pr_merge_method="merge",
        poll_interval_seconds=60,
        poll_merged_limit=50,
        export_gitcode_native_pr=False,
        native_pr_branch_prefix="gitcode-mr-",
        native_pr_merge_method="merge",
        export_native_pr_non_fatal=True,
        native_pr_mirror_label="check-successful",
        delete_exported_branch_after_merge=True,
        comment_sync_enabled=False,
        comment_sync_worker_enabled=True,
        comment_sync_interval_seconds=60,
        comment_sync_batch_size=20,
        comment_sync_max_attempts=20,
        comment_sync_include_bot_comments=True,
        comment_sync_skip_system_messages=True,
        comment_sync_transport_filters=True,
        comment_sync_marker="<!-- bot0-gitcode-comment-sync -->",
        comment_sync_mode="denylist",
    )
    defaults.update(overrides)
    return Bot0Config(**defaults)


def test_resolve_github_token_returns_pat(tmp_path: Path) -> None:
    config = _base_config(tmp_path)
    assert resolve_github_token(config) == "gh-pat"


def test_resolve_github_token_uses_app_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    creds = GitHubAppCredentials(
        app_id="1",
        private_key_pem="-----BEGIN PRIVATE KEY-----\nX\n-----END PRIVATE KEY-----\n",
        installation_id="2",
    )
    config = _base_config(tmp_path, github_token="", github_app=creds)

    fake_auth = MagicMock()
    fake_auth.get_token.return_value = "ghs_install"
    monkeypatch.setattr(
        "bot0_gitcode_sync.github_auth._app_auth_for",
        lambda _cfg: fake_auth,
    )

    assert resolve_github_token(config) == "ghs_install"
    fake_auth.get_token.assert_called_once()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/test_github_auth.py -v`

Expected: FAIL with `ModuleNotFoundError: bot0_gitcode_sync.github_auth`

- [ ] **Step 3: Implement `github_auth.py`**

Create `bot0/bot0_gitcode_sync/github_auth.py`:

```python
"""Resolve GitHub tokens for Bot 0 (App installation token or PAT)."""

from __future__ import annotations

from typing import Optional, TYPE_CHECKING

from shared.github_app import GitHubAppAuth
from shared.logging.console import log

if TYPE_CHECKING:
    from bot0_gitcode_sync.config import Bot0Config

_APP_AUTH: Optional[GitHubAppAuth] = None
_APP_AUTH_KEY: str = ""


def _app_auth_for(config: "Bot0Config") -> Optional[GitHubAppAuth]:
    global _APP_AUTH, _APP_AUTH_KEY
    creds = config.github_app
    if creds is None:
        return None
    key = (
        f"{creds.app_id}|{creds.installation_id}|{creds.account_login}|"
        f"{hash(creds.private_key_pem)}"
    )
    if _APP_AUTH is not None and _APP_AUTH_KEY == key:
        return _APP_AUTH
    if _APP_AUTH is not None:
        _APP_AUTH.close()
    _APP_AUTH = GitHubAppAuth(creds)
    _APP_AUTH_KEY = key
    log(
        "bot0",
        f"github auth=app app_id={creds.app_id} "
        f"installation_id={creds.installation_id or '(resolve)'} "
        f"account={creds.account_login or '-'} "
        f"(openjiuwen-release-bot)",
    )
    return _APP_AUTH


def resolve_github_token(config: "Bot0Config") -> str:
    """Return a current GitHub token for upstream (main) repo API/git."""
    app_auth = _app_auth_for(config)
    if app_auth is not None:
        return app_auth.get_token()
    return config.github_token
```

- [ ] **Step 4: Run tests**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/test_github_auth.py -v`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add bot0/bot0_gitcode_sync/github_auth.py bot0/tests/test_github_auth.py
git commit -m "$(cat <<'EOF'
Add Bot0 GitHub App token resolution helper.

EOF
)"
```

---

### Task 3: `GitHubSyncClient` token provider

**Files:**
- Modify: `bot0/bot0_gitcode_sync/github_client.py`
- Modify: `bot0/tests/test_github_client.py`

**Interfaces:**
- Consumes: `Callable[[], str]` provider
- Produces: `GitHubSyncClient(token: str | Callable[[], str], ...)` injects Bearer on each request

- [ ] **Step 1: Write failing provider test**

Append to `bot0/tests/test_github_client.py`:

```python
def test_github_sync_client_accepts_token_provider() -> None:
    calls: list[str] = []

    def provider() -> str:
        calls.append("called")
        return "provider-token"

    client = GitHubSyncClient(provider)
    request = httpx.Request("GET", "https://api.github.com/rate_limit")
    # Exercise the same hook httpx will call
    for hook in client._http.event_hooks["request"]:
        hook(request)
    assert request.headers["Authorization"] == "Bearer provider-token"
    assert calls == ["called"]
    client.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/test_github_client.py::test_github_sync_client_accepts_token_provider -v`

Expected: FAIL (Authorization missing or constructor type error)

- [ ] **Step 3: Implement provider support**

Replace `GitHubSyncClient.__init__` in `bot0/bot0_gitcode_sync/github_client.py` with Bot 2-style auth (keep all methods unchanged):

```python
from typing import Any, Callable, Union

TokenProvider = Callable[[], str]


class GitHubSyncClient:
    def __init__(self, token: Union[str, TokenProvider], *, timeout: float = 60.0) -> None:
        if callable(token):
            self._token_provider: TokenProvider = token
        else:
            static = str(token)
            self._token_provider = lambda: static
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            event_hooks={"request": [self._inject_auth]},
        )

    def _inject_auth(self, request: httpx.Request) -> None:
        request.headers["Authorization"] = f"Bearer {self._token_provider()}"
```

Remove the old static `Authorization` header from the client constructor headers.

- [ ] **Step 4: Run github_client tests**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/test_github_client.py -v`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add bot0/bot0_gitcode_sync/github_client.py bot0/tests/test_github_client.py
git commit -m "$(cat <<'EOF'
Allow Bot0 GitHub client to refresh App installation tokens.

EOF
)"
```

---

### Task 4: Wire call sites + startup log

**Files:**
- Modify: `bot0/bot0_gitcode_sync/handler.py`
- Modify: `bot0/bot0_gitcode_sync/comment_sync/worker.py`
- Modify: `bot0/bot0_gitcode_sync/native_pr_exporter.py`
- Modify: `bot0/bot0_gitcode_sync/__main__.py`

**Interfaces:**
- Consumes: `resolve_github_token(config)`, `GitHubSyncClient(provider)`, `config.github_remote_url(..., token=...)`, `config.github_fork_token_configured`
- Produces: All upstream GitHub API/git uses App or PAT; fork path unchanged

- [ ] **Step 1: Update handler**

In `handler.py`:

```python
from bot0_gitcode_sync.github_auth import resolve_github_token
```

In `__init__`:

```python
        self._github = GitHubSyncClient(lambda: resolve_github_token(config))
```

Wherever `github_remote_url(github_repo)` is called, change to:

```python
            github_remote_url=self._config.github_remote_url(
                github_repo,
                token=resolve_github_token(self._config),
            ),
```

(Search the file for all `github_remote_url` call sites.)

- [ ] **Step 2: Update comment_sync worker**

In `comment_sync/worker.py`, change the `GitHubSyncClient(...)` construction to:

```python
from bot0_gitcode_sync.github_auth import resolve_github_token
...
        with GitCode(api_key=self._config.gitcode_token) as gitcode, GitHubSyncClient(
            lambda: resolve_github_token(self._config),
        ) as github:
```

- [ ] **Step 3: Update native_pr_exporter**

1. Import `resolve_github_token`.
2. Upstream `GitHubSyncClient` (the one constructed with `config.github_token` / passed in) must use the provider. If the exporter receives an already-built client from the handler, handler change is enough for that path — also fix any place that does `GitHubSyncClient(self._config.github_token)`.
3. Keep `_github_fork_client` on `self._config.github_fork_token` (static PAT).
4. Change fork-vs-main equality check:

```python
        if not self._config.github_fork_token_configured:
            # reuse upstream client only when fork token falls back to main PAT
            if self._config.github_fork_token and self._config.github_fork_token == self._config.github_token:
                return self._github
```

Safer explicit rule from spec:

```python
    def _github_fork_client(self) -> GitHubSyncClient:
        if not self._config.github_fork_token:
            # no fork credentials; callers should already guard, but avoid App token
            raise ValueError("GITHUB_FORK_TOKEN is required for fork-repo operations when using GitHub App")
        if (
            not self._config.github_fork_token_configured
            and self._config.github_fork_token == self._config.github_token
            and self._config.github_token
        ):
            return self._github
        if self._github_fork is None:
            self._github_fork = GitHubSyncClient(self._config.github_fork_token)
        return self._github_fork
```

5. Any `github_remote_url(github_repo)` inside exporter → pass `token=resolve_github_token(self._config)`.

- [ ] **Step 4: Update startup log in `__main__.py`**

Replace `_log_startup_config`:

```python
def _log_startup_config(config: Bot0Config) -> None:
    if config.uses_github_app and config.github_app is not None:
        log(
            "bot0",
            f"github auth=app app_id={config.github_app.app_id} "
            f"(openjiuwen-release-bot)",
        )
    else:
        log("bot0", "github auth=pat")
    log(
        "bot0",
        "startup config "
        f"export_gitcode_native_pr={config.export_gitcode_native_pr} "
        f"delete_exported_branch_after_merge={config.delete_exported_branch_after_merge} "
        f"comment_sync_enabled={config.comment_sync_enabled} "
        f"github_fork_token_separate={config.github_fork_token_configured} "
        f"comment_sync_transport_filters={config.comment_sync_transport_filters}",
    )
```

- [ ] **Step 5: Run bot0 tests**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/ -v`

Expected: PASS (update any `Bot0Config(...)` helpers only if new required fields lack defaults — they should not).

If a test constructs remote URLs and asserts the old PAT-in-URL form, update expected token to match `resolve_github_token` / explicit token.

- [ ] **Step 6: Commit**

```bash
git add bot0/bot0_gitcode_sync/handler.py \
  bot0/bot0_gitcode_sync/comment_sync/worker.py \
  bot0/bot0_gitcode_sync/native_pr_exporter.py \
  bot0/bot0_gitcode_sync/__main__.py
git commit -m "$(cat <<'EOF'
Wire Bot0 handlers to GitHub App installation tokens.

EOF
)"
```

---

### Task 5: Deploy manifests + docs

**Files:**
- Modify: `bot0/deploy/bot0-deploy.yaml`
- Modify: `bot0/deploy/bot0-deploy-studio.yaml`
- Modify: `bot0/bot0.env.example`
- Modify: `bot0/DEPLOY-UBUNTU-K8S.md`

**Interfaces:**
- Consumes: Secret `bot0-github-app` keys `app-id`, `installation-id`, `account`, `private-key.pem`
- Produces: Both Deployments mount the same App Secret; PAT volume optional

- [ ] **Step 1: Update `bot0-deploy.yaml`**

In the container `env` list, **after** `GITHUB_TOKEN_FILE` (keep the env var for fallback), add App env (mirror bot1-deploy):

```yaml
            - name: GITHUB_TOKEN_FILE
              value: /secrets/github-token/token
            - name: GITHUB_APP_ID
              valueFrom:
                secretKeyRef:
                  name: bot0-github-app
                  key: app-id
                  optional: true
            - name: GITHUB_APP_INSTALLATION_ID
              valueFrom:
                secretKeyRef:
                  name: bot0-github-app
                  key: installation-id
                  optional: true
            - name: GITHUB_APP_ACCOUNT
              valueFrom:
                secretKeyRef:
                  name: bot0-github-app
                  key: account
                  optional: true
            - name: GITHUB_APP_PRIVATE_KEY_FILE
              value: /secrets/github-app/private-key.pem
```

Add volumeMount:

```yaml
            - name: github-app
              mountPath: /secrets/github-app
              readOnly: true
```

Make github-token volume optional:

```yaml
        - name: github-token
          secret:
            secretName: bot0-github-token
            optional: true
        - name: github-app
          secret:
            secretName: bot0-github-app
            optional: true
            items:
              - key: private-key.pem
                path: private-key.pem
```

Update the file header comment to mention GitHub App (`openjiuwen-release-bot`) preferred over PAT.

- [ ] **Step 2: Update `bot0-deploy-studio.yaml` the same way**

Share **`bot0-github-app`** (do not create a studio-specific App secret). Keep separate webhook secret / PVC / ConfigMap. Comment at top: shares GitHub App with main Bot 0.

- [ ] **Step 3: Update `bot0.env.example`**

Near the credential section, replace/add:

```bash
# --- GitHub 鉴权（推荐 App；PAT 仅作回退）---
# K8s: Secret bot0-github-app ← /opt/prowx-secrets/openjiuwen-release-bot.pem
# GITHUB_APP_ID=
# GITHUB_APP_INSTALLATION_ID=
# GITHUB_APP_ACCOUNT=openJiuwen-ai
# GITHUB_APP_PRIVATE_KEY_FILE=/secrets/github-app/private-key.pem
# PAT 回退（App 未配置时）：
# GITHUB_TOKEN_FILE=/secrets/github-token/token
# Fork 仓 push/删分支仍用独立 PAT（App 不管 fork）：
# GITHUB_FORK_TOKEN_FILE=/secrets/github-fork-token/token
```

- [ ] **Step 4: Update `DEPLOY-UBUNTU-K8S.md`**

1. In §4 credentials table, change `github-token` row to “可选回退 PAT”, add App rows:

| 文件 | Bot 0 用途 |
|------|------------|
| `openjiuwen-release-bot.pem` | **推荐** GitHub App 私钥（prod+studio 共用） |
| `bot0-github-app-id` 等 | App ID / Installation ID |
| `github-token` | 可选 PAT 回退 |
| `bot0-github-fork` | 个人 fork 仓 PAT（原生 MR 导出） |

2. Add subsection **§4.1 GitHub App（推荐）** with the kubectl create secret block from the spec (PEM path `openjiuwen-release-bot.pem`, Secret name `bot0-github-app`).

3. In studio section “共用 Secret” table, list `bot0-github-app` as shared.

4. Troubleshooting: CrashLoop auth → check App Secret mount / `github auth=app` log line.

- [ ] **Step 5: Commit**

```bash
git add bot0/deploy/bot0-deploy.yaml bot0/deploy/bot0-deploy-studio.yaml \
  bot0/bot0.env.example bot0/DEPLOY-UBUNTU-K8S.md
git commit -m "$(cat <<'EOF'
Deploy Bot0 with shared openjiuwen-release-bot GitHub App secret.

EOF
)"
```

---

### Task 6: Full verification

**Files:** none (verification only)

- [ ] **Step 1: Run full bot0 suite**

Run: `cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -m pytest tests/ -v`

Expected: all PASS

- [ ] **Step 2: Quick import smoke**

Run:

```bash
cd /Users/harmonyos/Desktop/github-gitcode-pr/bot0 && python -c "
from bot0_gitcode_sync.github_auth import resolve_github_token
from bot0_gitcode_sync.github_client import GitHubSyncClient
from bot0_gitcode_sync.config import Bot0Config
print('ok', resolve_github_token, GitHubSyncClient)
"
```

Expected: prints `ok ...`

- [ ] **Step 3: Confirm no leftover PAT-only requirement in deploy**

Run: `rg -n "bot0-github-token|GITHUB_APP_|openjiuwen-release-bot" bot0/deploy bot0/DEPLOY-UBUNTU-K8S.md bot0/bot0.env.example`

Expected: App secret present on both deploy YAMLs; docs mention release-bot PEM.

- [ ] **Step 4: Final commit only if Step 1–3 caused fixes**

If fixes were needed, commit them with a clear message; otherwise stop.

---

## Self-review (plan vs spec)

| Spec requirement | Task |
|------------------|------|
| Prefer App over PAT; shared helper | Task 1 |
| openjiuwen-release-bot / shared Secret | Task 5 |
| Fork PAT retained; no App fallback to fork | Task 1 + Task 4 |
| Token provider + fresh remote URL token | Task 2–4 |
| Startup log | Task 4 |
| Deploy both prod + studio | Task 5 |
| Tests for config / client / auth | Tasks 1–3, 6 |
| PyJWT dependency | Task 1 |

No TBD placeholders. Interfaces use consistent names: `resolve_github_token`, `github_fork_token_configured`, `uses_github_app`, Secret `bot0-github-app`.
