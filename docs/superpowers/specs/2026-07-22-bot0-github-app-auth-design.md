# Bot 0 GitHub App Auth (replace main-repo PAT)

**Date:** 2026-07-22  
**Status:** Approved for planning  
**Scope:** Bot 0 + Bot 0 studio main-repo GitHub auth only

## Problem

Bot 1 / Bot 2 / Bot 3 already authenticate to GitHub with a GitHub App (installation token). Bot 0 still uses a classic `GITHUB_TOKEN` PAT for upstream API calls and `git push` to mapped GitHub repos. PATs are harder to rotate, over-scoped, and inconsistent with the other bots.

Bot 0 uniquely also uses `GITHUB_FORK_TOKEN` for personal fork repos (`openjiuwenai/bot0-branches-*`) used by native MR export (push / delete export branches). Org/App installation tokens often cannot delete refs on personal forks.

## Goals

1. Prefer GitHub App auth for **main / upstream** GitHub repos (API + git clone/push URLs).
2. Use App **`openjiuwen-release-bot`** with PEM at `/opt/prowx-secrets/openjiuwen-release-bot.pem`.
3. Bot 0 production and Bot 0 studio **share one** K8s Secret / App (`bot0-github-app`).
4. Keep **`GITHUB_FORK_TOKEN` as a separate PAT** for fork-repo operations (unchanged behavior).
5. Allow PAT fallback for main repo when App env is unset (local/dev and migration), matching Bot 1 / Bot 2.

## Non-goals

- Migrating fork-repo auth to the App.
- Changing GitCode auth, webhook secrets, or mirror-map semantics.
- Sharing Bot 0’s App with Bot 1 / Bot 2 / Bot 3 (different Apps / PEMs).

## Approach (chosen)

**Scheme 1 — mirror Bot 1 / Bot 2:**

- Reuse `shared.github_app` (`load_github_app_credentials_from_env`, `GitHubAppAuth`).
- Prefer App over PAT when `GITHUB_APP_ID` + private key are present.
- Mint / cache installation tokens on demand for API and git remotes.
- Keep optional main-repo PAT as fallback.
- Keep fork PAT independent.

Rejected alternatives: one-shot token at process start (expiry risk); App-only like Bot 3 (harder local/dev migration).

## Configuration

Extend `Bot0Config`:

| Field | Behavior |
|-------|----------|
| `github_app: Optional[GitHubAppCredentials]` | From env via shared helper |
| `uses_github_app` | `github_app is not None` |
| `github_token` | Empty when App is configured; otherwise PAT |
| `github_fork_token` | From `GITHUB_FORK_TOKEN` / file when set. If unset: fallback to main PAT **only in PAT mode**; in App mode leave empty (never substitute the installation token for fork ops) |

Auth requirement at load:

- Require App **or** main PAT (same message style as Bot 1).
- Still require GitCode token and mirror map.

Env (same names as other bots):

- `GITHUB_APP_ID`
- `GITHUB_APP_PRIVATE_KEY` or `GITHUB_APP_PRIVATE_KEY_FILE`
- `GITHUB_APP_INSTALLATION_ID` and/or `GITHUB_APP_ACCOUNT`
- Optional PAT: `GITHUB_TOKEN` / `GITHUB_TOKEN_FILE`
- Fork: `GITHUB_FORK_TOKEN` / `GITHUB_FORK_TOKEN_FILE` (unchanged)

If App is set but installation id and account are both empty, default account from the first mapped GitHub org in `BOT_MIRROR_MAP` (same helper pattern as Bot 1).

## Runtime behavior

### Token resolution

- `resolve_github_token(config) -> str`: if App → `GitHubAppAuth(config.github_app).get_token()`; else → `config.github_token`.
- Cache `GitHubAppAuth` per process (same idea as Bot 1 `github_retry`); do not log tokens or PEM contents.

### `GitHubSyncClient`

- Accept `str | Callable[[], str]` (Bot 2 writeback client pattern).
- Inject `Authorization: Bearer …` on each request via httpx request hook so tokens refresh after ~1h.

### Call sites

| Path | Auth |
|------|------|
| Merge handler upstream API | App token provider (or PAT) |
| Comment-sync worker upstream API | Same |
| Native export upstream API | Same |
| `github_remote_url(repo)` | Format template with **fresh** installation token each call |
| Fork API + `github_fork_remote_url` | `github_fork_token` PAT only |
| “Fork token separate” startup flag | True when an explicit fork token env/file was set (not `fork_token != github_token` when App clears main PAT) |

### Startup log

- App: `github auth=app app_id=... (openjiuwen-release-bot)`
- Else: `github auth=pat`

## Kubernetes / deploy

### Shared Secret `bot0-github-app`

Create once; mount on **both** `bot0-gitcode-sync` and `bot0-gitcode-sync-studio`:

```bash
# PEM on host: /opt/prowx-secrets/openjiuwen-release-bot.pem
echo -n 'YOUR_APP_ID' | sudo tee /opt/prowx-secrets/bot0-github-app-id
echo -n 'YOUR_INSTALLATION_ID' | sudo tee /opt/prowx-secrets/bot0-github-app-installation-id
# optional instead of installation-id:
# echo -n 'openJiuwen-ai' | sudo tee /opt/prowx-secrets/bot0-github-app-account

kubectl -n prow create secret generic bot0-github-app \
  --from-literal=app-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot0-github-app-id)" \
  --from-literal=installation-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot0-github-app-installation-id)" \
  --from-literal=account=openJiuwen-ai \
  --from-file=private-key.pem=/opt/prowx-secrets/openjiuwen-release-bot.pem \
  --dry-run=client -o yaml | kubectl apply -f -
```

### Deployments

Both `bot0-deploy.yaml` and `bot0-deploy-studio.yaml`:

- Env: `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, `GITHUB_APP_ACCOUNT` from Secret; `GITHUB_APP_PRIVATE_KEY_FILE=/secrets/github-app/private-key.pem`
- Volume mount `/secrets/github-app` from `bot0-github-app`
- Keep `GITHUB_FORK_TOKEN_FILE` + `bot0-github-fork-token`
- Make main `bot0-github-token` / `GITHUB_TOKEN_FILE` **optional** once App is wired

### Docs / examples

Update `bot0/DEPLOY-UBUNTU-K8S.md`, `bot0/bot0.env.example` (and studio env example if present) with App setup, recommended permissions, and note that fork PAT remains required for personal-fork export delete/push.

**Suggested App permissions:** Contents Read&Write; Pull requests Read&Write; Metadata Read. Install on the mapped GitHub org(s) (e.g. `openJiuwen-ai`).

## Testing

- Config: App preferred over PAT; App-only OK; neither → error; fork token still loaded when set.
- `GitHubSyncClient`: static token and callable provider both authorize requests (mock httpx / hook).
- Existing handler / exporter tests keep passing with static PAT fixtures.
- Optional: unit test that `github_remote_url` invokes token provider (not a stale cached string).

## Rollout

1. Create `bot0-github-app` Secret on the cluster.
2. Ship code + updated Deployments (App env + volume).
3. Confirm pod logs show `github auth=app ... (openjiuwen-release-bot)`.
4. Exercise merge sync + (if used) native export with fork PAT still present.
5. Optionally remove / stop mounting `bot0-github-token` after confidence.

## Open inputs (ops, not code)

Operators must supply real App ID and installation ID (or account) for `openjiuwen-release-bot`; placeholders stay in docs until filled on the server.
