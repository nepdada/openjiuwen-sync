# GitHub ↔ GitCode Sync Pipeline — Technical Report

Capability overview: [中文](bot-capabilities.md) · [English](bot-capabilities_en.md)

## 1. Purpose

This system keeps **GitHub** and **GitCode** repositories aligned so that:

- External contributors can open PRs on GitHub and get **CodeArts CI** results (which run against GitCode mirrors).
- Merged code on GitCode remains the **source of truth** for target branches on GitHub.
- Native GitCode issues, open PRs, discussion comments, and releases stay usable across both sides.

Six single-purpose bots cooperate. They do **not** call each other over RPC. Coordination happens through:

1. **Structured metadata** in mirror / sync PR bodies (`bot1-mirror-meta`, `bot4-pr-sync-meta`).
2. **Labels** (`ci-*`, `merged`, `sync-managed`, …).
3. **Read-only mounts of peer state JSON** on shared PVCs (issue/PR link rewrite, Bot1/Bot4 registries) — still no shared mutable business DB.

| Bot | Direction | Responsibility |
|-----|-----------|----------------|
| **Bot 1** | GitHub → GitCode | Mirror eligible GitHub PRs into GitCode mirror PRs and start CI |
| **Bot 2** | GitCode ↔ GitHub | CI label/result writeback; default **blacklist** comment sync (anything not denylisted); bidirectional discussion/review when enabled (mirror + Bot4 PRs) |
| **Bot 0** | GitCode → GitHub | After GitCode merge: sync branch; finalize Bot1/Bot4 linked GitHub PRs; optionally export **native PRs that Bot 4 never synced** |
| **Bot 3** | GitCode ↔ GitHub | Mirror **native GitCode issues** (+ comments/fields) to GitHub; optional reverse; durable webhook queue |
| **Bot 4** | GitCode → GitHub | Open native GitCode PRs → GitHub fork PRs (`sync/pr-{n}`); optional issue-link sync |
| **Bot 5** | GitCode → GitHub | Release + asset sync (CronJob) |

Production entry mode for Bot 0–4 is **`serve`**. Bot 0 is **webhook-only** in prod (no merged-PR poller). Bot 1 / 2 / 4 add background timers (pending retry / reconcile / issue-link). Bot 5 is a **CronJob**. Older docs that say Bot 1 / Bot 2 “default to `poll`” are outdated relative to current images/deploy.

---

## 2. High-Level Architecture

### 2.1 Core PR + CI loop (Bot 1 → CI → Bot 2 → Bot 0)

```
   Contributor
       │  opens / updates PR
       ▼
┌──────────────┐    (1) mirror open PR          ┌──────────────┐
│              │ ─────────────────────────────► │              │
│   GitHub     │            Bot 1               │   GitCode    │
│   PR #N      │                                │  mirror PR   │
│              │ ◄───────────────────────────── │              │
└──────────────┘    (3) CI writeback + comments └──────────────┘
       ▲                    Bot 2                       │
       │                                                │ CodeArts CI
       │            (4) on GitCode merge                │ check.py
       │                sync code + close/merge PR      ▼
       └───────────────────── Bot 0 ◄──────────── (2) CI comment + labels
```

1. **Bot 1** mirrors an open GitHub PR to a GitCode **mirror PR** (metadata embedded). Creating the PR triggers CodeArts CI.
2. **CodeArts / `check.py`** posts an HTML CI comment and `ci-successful` / `ci-failed` on the **GitCode** PR.
3. **Bot 2** writes the CI result back to the **GitHub** PR (`ci-*` labels when `head_sha` is fresh). Separately, with default **`BOT2_COMMENT_SYNC_MODE=blacklist`**, it syncs **any** mirror/Bot4 PR comment that is **not** denylisted (not CI-only). Bidirectional create/edit/delete/review when `BOT2_ENABLE_GITHUB_COMMENT_SYNC` is on (typical in prod).
4. When the GitCode PR is **merged**, **Bot 0** syncs the target branch to GitHub and finalizes the linked GitHub PR.

### 2.2 Adjacent surfaces (Bot 3 / 4 / 5)

```
GitCode native Issue/comments ──Bot3──► GitHub Issue   (reverse optional)
GitCode open native PR        ──Bot4──► GitHub sync PR (fork sync/pr-N)
GitCode Release               ──Bot5──► GitHub Release (every ~2h CronJob)
```

Bot 1 and Bot 4 use **Bot 3** state for PR↔issue link rewrite/reconcile. Bot 2 / Bot 0 / Bot 5 may **read** Bot1/Bot3/Bot4 state for targeting or body rewrite — they do not write into each other’s primary stores as owners.

---

## 3. Shared contracts

### 3.1 Mirror metadata (Bot 1 → Bot 0 / Bot 2)

Bot 1 embeds a block in the GitCode mirror PR description. Bot 0 and Bot 2 parse it for reverse lookup (no runtime mapping table required for that path):

```html
<!-- bot1-mirror-meta -->
github_pr: 123
head_repo: contributor/agent-core
head_ref: feature-x
head_sha: abc123def456...
base_repo: openJiuwen-ai/agent-core
base_ref: main
github_repo: openJiuwen-ai/agent-core   # legacy alias of base_repo
base_branch: main                        # legacy alias of base_ref
base_sha: 0011223344...
github_user: contributor
<!-- /bot1-mirror-meta -->
```

Defined in `bot1/bot1_pr_mirror/metadata.py`; consumed by `bot0` / `bot2` metadata parsers.

Bot 4 uses a separate `<!-- bot4-pr-sync-meta -->` block on both sides. Bot 0 prefers Bot 1 meta, then Bot 4 meta, when finalizing merges.

### 3.2 Repository mapping

`BOT_MIRROR_MAP` (all bots), parsed in `shared/config/mirror_map.py`:

```
BOT_MIRROR_MAP=openJiuwen-ai/agent-core:openJiuwen/agent-core
```

Variants:

| Form | Use |
|------|-----|
| `gh:gc` | Standard mirror |
| `gh:gc@branch_org/branch_repo` | External GitCode branch repo (`GITCODE_BRANCH_TOKEN`) |
| `upstream@fork:gc` | **Required for Bot 4** (GitHub upstream + fork for `sync/pr-*`) |

**Prod vs studio:** when Bot1 / Bot3 / Bot4 share a PVC, `BOT_MIRROR_MAP` entries must **not overlap** across environments.

### 3.3 `shared/` libraries

| Package | Role |
|---------|------|
| `shared/config/` | Env helpers + `MirrorMap` |
| `shared/gitcode_comments/` | Denylist/allowlist, CI comment detect, GitHub formatting (Bot 0 / Bot 2) |
| `shared/issue_links/` | Fenced Related Issues, reconcile planner, **tombstones** (Bot 1 / Bot 4) |
| `shared/cross_platform_links/` | Issue/PR URL rewrite GH↔GC |
| `shared/state_lock.py` | fcntl flock for shared-PVC RMW |
| `shared/github_app/` | Installation tokens |
| `shared/retry/`, `shared/logging/` | Transient retries, console/notify |

---

## 4. Bot 1 — GitHub PR → GitCode Mirror

**Package:** `bot1/bot1_pr_mirror/` · **Mode:** `serve` (webhook + poller timers); `poll` still available.

### Core flow

1. Resolve repo from `BOT_MIRROR_MAP`; skip Bot0 export PRs and Bot4 `sync-managed` PRs.
2. Idempotency: same `state_key` + `head_sha` + open PR → refresh meta only (`already_synced`).
3. Readiness gate (`github_pr_gate.py`): mergeable, CLA, required checks; else enqueue **pending** retry.
4. Optional external branch-repo fork; push `github-pr-{N}-{sha7}`; create/reuse mirror PR with metadata; optional `request_test`.
5. Label GitHub PR `ci-running` (clear terminal `ci-*` first); persist `MirrorSyncRecord` + snapshots.

### Extra capabilities

- **`conflicted` label sync** — ignore `mergeable_state=unknown` to avoid flapping.
- **Bidirectional issue links** — fenced Related Issues + closing links via Bot3 mappings; **tombstones** preserve intentional unlinks; pending when Bot3 map missing. Reconcile timer (default 600s, batch + 429 backoff) is separate from the main pending poll.
- **Active-sync cleanup** (serve mode): reclaim syncs whose GitHub PR closed while status stayed `active`.
- Durable webhook accept when concurrency is saturated (`BOT1_WEBHOOK_MAX_CONCURRENT`).
- GitHub App: **`bot1-github-app`** (mirror bot), distinct from Bot 2/3.

### State

`JsonFileStateStore` on `bot1-data` (**shared** prod↔studio). Always load-under-flock RMW (not merge-on-save).

---

## 5. CodeArts CI + `check.py`

CodeArts (triggered by Bot 1’s mirror PR) runs tests, then `check.py` posts on the **GitCode** PR:

- HTML comment with success/failure markers and a details link
- Label `ci-successful` or `ci-failed`

Bot 2’s recognizer (`scanner/ci_comment.py` / writeback path) aligns with that format. Terminal GitHub labels are owned by Bot 2 writeback (not Bot 1).

---

## 6. Bot 2 — Comment Sync + CI Writeback

**Package:** `bot2/bot2_ci_writeback/` · **Mode:** `serve` (GitCode + GitHub webhooks + reconcile timer).

### Comment sync (default blacklist)

Production default is **`BOT2_COMMENT_SYNC_MODE=blacklist`** (denylist in code): for mirror PRs and Bot4-managed PRs, **sync every comment that is not denylisted** — human discussion, CI result bodies, etc. Denylist drops noise such as welcome bots, CLA guides, embedded meta, slash-only / bare `ci-pipeline` commands, and Bot2’s own sync markers (`shared/gitcode_comments`). Legacy **`whitelist` / allowlist** mode still exists for CI-author-only filtering.

When `BOT2_ENABLE_GITHUB_COMMENT_SYNC=true` (typical in prod): create / edit / delete and review threads (including resolve state) both ways. Reverse denylist covers bot actors; optional bare `ci-pipeline` / `ci-pipeline-enterprise` posts use `CI_PIPELINE_TOKEN` when configured.

### GitCode CLA labels (`cla_labels.py`)

Not “stamp `cla/yes` on every Bot 1 mirror.” Bot 2 only **flips** `openJiuwen-cla/no` → `openJiuwen-cla/yes` when the GitCode CLA bot has already applied **no**, and the PR is eligible:

- **Bot 1 mirror PRs** (`bot1-mirror-meta` in the body), or
- **Backport PRs** (GitCode title contains `回合`; often native PRs that Bot 4 should later pick up)

Webhook-targeted runs flip any matching open PR; full reconcile also walks Bot 1 active mirrors plus Bot 4 mappings flagged `backport_pr`. Ordinary native PRs that are not backports are left alone (Bot 4 still requires `openJiuwen-cla/yes` as an eligibility gate).

### CI writeback

Separate path for terminal CI **labels** / latest CI comment selection:

1. Drain pending writeback queue; scan/process mirror PRs (metadata and/or Bot1/Bot4 registries).
2. Resolve latest CI comment + labels; skip while GitCode still `ci-running`.
3. Validate mirror `head_sha` vs current GitHub head:
   - **Fresh** → post comment, sync `ci-*`, remove `ci-running` (optional Check Run).
   - **Stale** → comment only; **do not** clear `ci-running`.
4. Dedup set prevents double posts; optional cleanup closes mirror PR / deletes branch.
5. **Label stability:** after a terminal writeback in the same pass, do not let a stale `ci-running` snapshot undo `ci-failed` / `ci-successful` (refresh GitCode labels when needed).

Manual GitHub `ci-*` edits are **not** mirrored back to GitCode (CI direction is GitCode → GitHub).

### State / deploy

Local JSON on **`bot2-data`** (studio: **`bot2-studio-data`**, separate). RO mounts of bot1 / bot3 / bot4 for registries and rewrite. **`replicas: 1`**. Docs that say “Bot 2 never reads Bot 1 state” are outdated.

---

## 7. Bot 0 — GitCode Merge → GitHub

**Package:** `bot0/bot0_gitcode_sync/` · **Mode:** production **`serve`** (GitCode merge webhook). `poll` / `poll-once` exist for no-webhook fallback and are **not** used in prod.

### Paths after merge

| Path | Detection | GitHub PR | Comments |
|------|-----------|-----------|----------|
| **Mirror PR** | `bot1-mirror-meta` | Merge or close + `merged` label | **Bot 2** (not Bot 0) |
| **Bot4 sync PR** | `bot4-pr-sync-meta` | Finalize + cleanup fork `sync/pr-*` / labels | Bot 2 for discussion |
| **Native PR (not Bot4)** | No `bot1-mirror-meta` / `bot4-pr-sync-meta` + `BOT0_EXPORT_GITCODE_NATIVE_PR` | Export fork → PR → merge (only if Bot 4 never synced this PR) | Optional Bot 0 comment worker |

Both mirror and native paths **always** sync GitCode `target_branch` → GitHub (force-push by default).

### Notable behavior

- Per-repo serial queue (`repo_queue.py`); dedup `repo:mr_id:merge_sha`.
- Merge API: try `merge`, fallback to configured method; merge/close failures **non-fatal** vs code sync.
- Native export is the **Bot4 miss path**: merged GitCode-native PRs that never got `bot4-pr-sync-meta`. If Bot 4 already opened a GitHub `sync/pr-*` PR, Bot 0 finalizes that PR instead of creating a second export.
- Native export may push PR **head** SHA (avoids empty PR after squash-ish histories); export failure non-fatal by default.
- Comment sync (native-export only): `shared/gitcode_comments` + optional Bot0 transport filters. Bot 2 still owns comments on Bot1/Bot4 PRs.
- PVC: **`bot0-data`** vs **`bot0-studio-data`** (separate). GitHub App shared with Bot 5.

Bot 0 does **not** parse whether GitCode used squash vs merge commit beyond the SHAs it already receives.

---

## 8. Bot 3 — Issue Sync

**Package:** `bot3/bot3_issue_sync/` · **Mode:** `serve`.

### Direction

- **Forward (default):** Mirror **native GitCode issues** onto GitHub (create / update / close / reopen) plus comments, labels / priority / type.
- **Do not sync** security-bug issues or **private** / confidential issues.
- **Reverse:** When GitCode token + GitHub Issue webhooks are wired, native GitHub issues/comments can be mirrored to GitCode. **State** close/reopen/delete is separately gated by `BOT3_ENABLE_REVERSE_STATE_SYNC` (default **false**).
- Body link rewrite via RO Bot1 / Bot4 / Bot0 state.

### Reliability / shared PVC

- **Durable `pending_webhooks`** on disk; HTTP 202 can accept when the in-memory queue is full; restart + periodic drain; deferred retry with backoff.
- Prod↔studio share **`bot3-data`**: merge-on-save with tombstones + `locally_added_*` so peer memory cannot resurrect finished pendings or pruned comments (`BOT3_STATE_RELOAD_ON_SAVE`).
- **Comment prune:** `BOT3_COMMENT_PRUNE_RETENTION_DAYS` (default 90) drops comment mappings for issues closed longer than the window and compacts sync meta; **does not** delete issue pairings or close remote issues.
- Same GitHub App secret family as Bot 2 (`openjiuwen-ai-bot` / studio App); GitCode webhook secret often shared with Bot 0.

---

## 9. Bot 4 — Native Open PR → GitHub

**Package:** `bot4/bot4_pr_sync/` · **Mode:** `serve` + issue-link poller.

- Eligibility: open, **`openJiuwen-cla/yes`**, not conflicted; map form **`upstream@fork:gitcode`**. Backport PRs typically get `cla/no` → `cla/yes` from **Bot 2** first.
- Push fork branch `sync/pr-{n}`, open/update GitHub PR, label `sync-managed`, write `bot4-pr-sync-meta`.
- Unmerged close → close GH PR, delete fork branch, clear mapping.
- Merged → clear Bot4 mapping only; **Bot 0** owns post-merge code sync and fork cleanup.
- Optional **bidirectional issue links** (`BOT4_ENABLE_ISSUE_LINK_SYNC`) via Bot3 registry; poller cadence (default 600s), same PR queue as webhooks; tombstones via `shared.issue_links`.
- Merge tombstones for body rewrite after merge (`BOT4_MERGE_TOMBSTONE_*`).
- Comments remain **Bot 2**’s job. PVC **`bot4-data`** shared prod↔studio.

---

## 10. Bot 5 — Release Sync

**Package:** `bot5/bot5_release_sync/` · **CronJob** (~every 2h, `Forbid`).

- GitCode → GitHub releases (title, body, assets) for mapped repos.
- Tag SHA match (`REQUIRE_TAG_SHA_MATCH`); skip old tags; skip auto source packages by default.
- Body rewrite/neutralize using RO Bot1/Bot3/Bot4 indexes when present.
- GitHub App shared with Bot 0; **no** Bot5 PVC / no studio Deployment.

---

## 11. End-to-End Lifecycle of One GitHub PR

```
Contributor opens GitHub PR #123
        │
        ▼  Bot 1 (serve / poller)
   gate: mergeable + CLA + checks?
        │ yes
        ▼
   push github-pr-123-<sha7> → GitCode
   create mirror PR (bot1-mirror-meta)
   label GitHub: ci-running
        │
        ▼  CodeArts + check.py
   GitCode: CI comment + ci-successful|ci-failed
        │
        ▼  Bot 2
   fresh SHA → GitHub comment + ci-* ; clear ci-running
   stale SHA → comment only
   (+ blacklist comment sync when enabled; prod typically on)
        │
        ▼  GitCode PR merged
        ▼  Bot 0
   sync target branch GitCode → GitHub
   merge/close GitHub PR #123 + merged label
```

PR updates create a **new** mirror branch/PR for the new `head_sha`. Bot 2’s SHA check keeps late CI results from clobbering a newer `ci-running` state.

---

## 12. Deployment Topology

Namespace `prow` (k3s). Prefer **single replica** wherever durable JSON queues live on a PVC.

| Bot | Default mode | PVC | Prod↔studio |
|-----|--------------|-----|-------------|
| Bot 0 | `serve` (webhook; no PR poller) | `bot0-data` | **Separate** studio PVC |
| Bot 1 | `serve` | `bot1-data` | **Shared** (non-overlapping maps) |
| Bot 2 | `serve` | `bot2-data` | **Separate** studio PVC |
| Bot 3 | `serve` | `bot3-data` | **Shared** (+ merge/tombstone guards) |
| Bot 4 | `serve` | `bot4-data` | **Shared** |
| Bot 5 | CronJob | none (RO peers + emptyDir tmp) | no studio |

Credentials are file-mounted Secrets (tokens / GitHub App PEMs). Image updates need node import + rollout on this k3s setup.

---

## 13. Reliability & Idempotency (summary)

| Mechanism | Bot 0 | Bot 1 | Bot 2 | Bot 3 | Bot 4 | Bot 5 |
|-----------|-------|-------|-------|------|------|------|
| Dedup | merge sha | delivery + head_sha | result dedup | delivery + pending id | delivery / mapping | tag/release identity |
| Retry | push + API | GitHub token rotate | pending queue | durable pending + backoff | PR queue | upload retries |
| Cross-cycle | comment worker | pending + reconcile | pending + reconcile | pending drain | issue-link poller | next Cron |
| Shared-PVC safe write | separate studio | flock RMW | separate studio | merge + tombstones | flock RMW | RO only |

---

## 14. Common Failure Modes

| Symptom | Likely cause | Where |
|---------|--------------|-------|
| `conflicted` label flap | `mergeable_state=unknown` | Bot 1 conflicted sync (ignores unknown) |
| GitHub stuck `ci-running` while GitCode terminal | stale running snapshot after terminal writeback | Bot 2 label sync |
| CI never on GitHub | missing meta / stale head_sha | Bot 2 validator |
| Double writeback / double mirror | replicas > 1 or overlapping studio maps on shared PVC | Deploy + `BOT_MIRROR_MAP` |
| Bot3 backlog `queue_depth=0` but pendings remain | orphan `scheduled` / peer resurrection (mitigated) | Bot 3 pending drain + locally_added |
| Release paused for a repo | tag commit missing on GitHub | Bot 5 SHA gate |
| Merge 405 then success via fallback | method not allowed | Bot 0 merge fallback |

### Diagnostics (`prow`)

```bash
kubectl -n prow logs deploy/bot2-ci-writeback --since=6h | grep -E 'ci-failed|ci-running'
kubectl -n prow exec deploy/bot3-issue-sync -- wget -qO- http://127.0.0.1:8080/healthz
kubectl -n prow exec deploy/bot1-pr-mirror -- python -c "
import json; d=json.load(open('/data/bot1/bot1-state.json'))
print('active=', sum(1 for v in d.get('syncs',{}).values() if v.get('status')=='active'))"
```

---

## 15. Configuration Quick Reference

**Shared**

- `BOT_MIRROR_MAP` — mapping (all bots; Bot4 needs `upstream@fork:gc`).
- Token / App file mounts: `GITHUB_*`, `GITCODE_*`.

**Bot 1** — `GITCODE_BRANCH_TOKEN`, `BOT1_TRIGGER_CODEARTS_CI`, GitHub API retry/timeout, issue-link reconcile interval/batch, `BOT1_DATA_DIR`.

**Bot 2** — `BOT2_ENABLE_GITHUB_COMMENT_SYNC`, `BOT2_COMMENT_SYNC_MODE`, `BOT2_ENABLE_CHECK_RUN`, `BOT2_ENABLE_CLEANUP`, `CI_PIPELINE_TOKEN`, reconcile interval, `BOT2_DATA_DIR`.

**Bot 0** — `BOT0_FORCE_PUSH`, `BOT0_MERGE_GITHUB_PR`, merge method fallback, `BOT0_EXPORT_GITCODE_NATIVE_PR`, `BOT0_COMMENT_SYNC_*`, `BOT0_DATA_DIR`.

**Bot 3** — `BOT3_ENABLE_REVERSE_STATE_SYNC`, `BOT3_SKIP_ISSUE_TYPES`, pending/drain settings, `BOT3_COMMENT_PRUNE_RETENTION_DAYS`, `BOT3_STATE_RELOAD_ON_SAVE`, `BOT3_DATA_DIR`.

**Bot 4** — fork map form, `BOT4_ENABLE_ISSUE_LINK_SYNC`, merge tombstone retention, `BOT4_DATA_DIR`.

**Bot 5** — `REQUIRE_TAG_SHA_MATCH`, `SKIP_TAGS_OLDER_THAN_DAYS`, `SYNC_SOURCE_PACKAGES`, notify webhooks.

Per-bot env examples live under each `bot*/` directory (`*.env.example`).

---

## 16. Design Principles

1. **Metadata + labels first** — core PR/CI coupling does not require cross-bot RPC.
2. **GitCode is merge source of truth** — Bot 0 force-aligns GitHub branches after merge.
3. **Idempotent and resumable** — PVC-backed dedup/queues; restarts should not double-apply.
4. **Non-fatal PR finalization** — code sync wins over merge/close API failures.
5. **`head_sha` for CI** — stale results must not overwrite current running/terminal state incorrectly.
6. **Shared PVC only with isolation** — non-overlapping maps; flock or merge/tombstone semantics as implemented per bot.
7. **Filter noise at the edge** — `shared/gitcode_comments` denylist keeps welcome/CLA/bot spam out of mirrors.
