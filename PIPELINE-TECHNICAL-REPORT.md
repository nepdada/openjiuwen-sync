# GitHub ↔ GitCode CI Mirror Pipeline — Technical Report

## 1. Purpose

This system keeps a **GitHub** repository and a **GitCode** repository in sync so that
Pull Requests opened on GitHub can be validated by **CodeArts CI** (which runs against
GitCode), and the results flow back to the original GitHub PR.

GitCode is treated as the **source of truth for merged code**; GitHub is the surface where
external contributors open PRs and where CI status is ultimately shown.

Three independent bots cooperate to form the pipeline. Each bot is a single-purpose,
single-replica service; they communicate **only through Git/PR state and structured
metadata embedded in mirror PR descriptions** — never through a shared database or direct
RPC.

| Bot | Direction | Responsibility |
|-----|-----------|----------------|
| **Bot 1** | GitHub → GitCode | Mirror an open GitHub PR into a GitCode "mirror MR" and trigger CI |
| **Bot 2** | GitCode → GitHub | Read CI results from the mirror MR and write them back onto the GitHub PR |
| **Bot 0** | GitCode → GitHub | After a GitCode MR is merged, sync the merged code back to GitHub and close/merge the GitHub PR |

---

## 2. High-Level Architecture

```
   Contributor
       │  opens / updates PR
       ▼
┌──────────────┐    (1) mirror open PR          ┌──────────────┐
│              │ ─────────────────────────────► │              │
│   GitHub     │            Bot 1               │   GitCode    │
│   PR #N      │                                │  mirror MR   │
│              │ ◄───────────────────────────── │              │
└──────────────┘    (3) write back CI result    └──────────────┘
       ▲                    Bot 2                       │
       │                                                │ CodeArts CI
       │            (4) on GitCode merge                │ runs, check.py
       │                sync code + close/merge PR      ▼ posts result comment
       └───────────────────── Bot 0 ◄──────────── (2) CI comment + labels
```

Numbered flow:

1. **Bot 1** detects an open GitHub PR, pushes its head commit to a GitCode branch, and
   creates a GitCode **mirror MR**. Creating the MR triggers the CodeArts CI pipeline.
2. **CodeArts CI** runs and, via `check.py`, posts an HTML result comment
   (`ci-successful` / `ci-failed`) and labels on the **GitCode mirror MR**.
3. **Bot 2** reads that comment/label from the mirror MR and writes it back onto the
   **GitHub PR** (comment + `ci-*` labels, optionally a Check Run).
4. When the GitCode MR is **merged**, **Bot 0** syncs the merged target branch back to
   GitHub and finalizes the GitHub PR (comment + label, then close or merge).

---

## 3. The Shared Contract: Mirror Metadata

The bots are decoupled by a metadata block that **Bot 1 embeds in the GitCode mirror MR
description**. Bot 0 and Bot 2 parse it to recover the originating GitHub PR — there is no
external mapping table required at runtime for reverse lookups.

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

Defined in `bot1/bot1_pr_mirror/metadata.py`; consumed by
`bot0/bot0_gitcode_sync/metadata.py` and
`bot2/bot2_ci_writeback/metadata.py`. The `github_repo` / `base_branch` aliases exist for
backward compatibility with older mirror MRs and Bot 2's parser.

### Repository mapping

Forward mapping (GitHub repo → GitCode repo) is configured once via `BOT_MIRROR_MAP`
(shared by all three bots), parsed in `shared/config/mirror_map.py`:

```
BOT_MIRROR_MAP=openJiuwen-ai/agent-core:openJiuwen/agent-core openJiuwen-ai/test-sync:openJiuwen/test-sync
```

An optional extended form routes **mirror branches to a separate GitCode repo/account**
(useful when the CI repo cannot host contributor branches directly):

```
github_org/repo:gitcode_org/mr_repo@branch_org/branch_repo
```

When the `@branch_org/branch_repo` suffix is present, `MirrorTarget.uses_external_branch_repo`
is `True`, and Bot 1 forks/pushes branches (and can create MRs) using a dedicated
`GITCODE_BRANCH_TOKEN`.

---

## 4. Bot 1 — GitHub PR → GitCode Mirror

**Package:** `bot1/bot1_pr_mirror/`

### Trigger

Production runs in **poll mode** (`python -m bot1_pr_mirror poll`): Bot 1 scans GitHub for
open PRs via the API, so no public webhook endpoint is required. A `serve` (webhook) mode
also exists. The webhook, when used, only gates immediate processing; a slow retry loop
re-checks PRs that are still "waiting".

### Core flow (`handler.py::_execute_sync`)

For each open PR `#N` at head `sha`:

1. **Resolve target** repo from `BOT_MIRROR_MAP`. Unmapped repos are skipped.
2. **Idempotency check** — if state already has an active mirror MR for this
   `state_key` at the same `head_sha`, the mirror branch points to that SHA, and the MR is
   still open, Bot 1 only refreshes the MR metadata and returns `already_synced`.
3. **Readiness gate** (`github_pr_gate.py`) — the PR must be mergeable (no conflict), CLA
   signed, and required checks green before mirroring. Not-ready PRs return a `waiting`
   reason and are retried later.
4. **(Optional) external branch repo fork** — if `uses_external_branch_repo`, ensure the
   branch fork exists (deferred on rate-limit).
5. **Push mirror branch** — fetch `pull/N/head` and force-push to a per-sync branch:

   ```
   github-pr-{N}-{sha7}
   ```

   If the branch is missing when creating the MR, Bot 1 re-pushes and retries
   (`_ensure_mirror_branch_pushed`, `_create_mirror_pr_with_branch_retry`).
6. **Create or reuse the GitCode mirror MR**, writing the metadata block into its
   description. Creating the MR is what starts CodeArts CI. If configured
   (`BOT1_TRIGGER_CODEARTS_CI=1`), Bot 1 additionally calls `pulls.request_test`.
7. **Label** the mirror MR (`mark_github_mirror_label`) and mark the **GitHub PR**
   `ci-running` (removing terminal `ci-*` labels first).
8. **Persist state** — append a `MirrorSnapshot` and upsert a `MirrorSyncRecord`
   (`snapshots[]`, `last_head_sha`, `gitcode_pr_number`, `status=active`).

### PR update / close semantics

- A **new head_sha** produces a **new branch + new mirror MR** (snapshots accumulate).
- On PR **close**, Bot 1 closes all mirror MRs and deletes snapshot branches
  (`_handle_cleanup`).

### State

`JsonFileStateStore` at `BOT1_DATA_DIR` (K8s PVC). Key structures: per-PR
`MirrorSyncRecord` with a history of `snapshots`, a `pending_prs` queue for PRs waiting on
the readiness gate, and delivery dedup.

### Reliability additions

- **GitHub API retry with token rotation** (`github_retry.py`): transient errors
  (timeouts, 5xx, 429) are retried, rotating across `GITHUB_TOKEN` + `GITHUB_POLL_TOKENS`.
  Applied to the readiness gate, `ci-running` labeling, `conflicted` label sync, and orphan
  pruning. Tunable via `BOT1_GITHUB_API_RETRY_ATTEMPTS` (default 3) and
  `BOT1_GITHUB_API_TIMEOUT_SECONDS` (default 60).
- **`conflicted` label sync**: adds the label only when `mergeable_state == "dirty"`,
  removes it only for definite non-conflict states (`clean`/`blocked`/`behind`/`unstable`),
  and does **nothing** while `mergeable_state == "unknown"` (avoids add/remove flapping).

---

## 5. CodeArts CI + `check.py` (the bridge)

Not a bot, but part of the contract. The CodeArts pipeline (triggered when Bot 1 creates
the mirror MR) runs the build/tests and then `check.py` posts, **on the GitCode mirror
MR**:

- an HTML comment containing a success/failure marker (`✅ SUCCESS` / `❌ FAILED`) and a
  "jump to details" link, and
- the corresponding label: `ci-successful` or `ci-failed`.

Bot 2's comment recognizer (`bot2_ci_writeback/scanner/ci_comment.py`) is aligned with this
output format.

---

## 6. Bot 2 — GitCode CI Result → GitHub PR

**Package:** `bot2/bot2_ci_writeback/`

### Trigger

Production runs in **poll mode** (`python -m bot2_ci_writeback poll`, default interval
`60s`). A `serve` (webhook) mode and one-shot `once` mode also exist.

### Core flow (`processor.py::run_once`)

1. **Drain pending queue** — retry any writebacks that previously failed.
2. For each GitCode target, **scan mirror MRs** (`gitcode_scanner.py`). Only MRs carrying
   the Bot 1 metadata block are considered.
3. For each active mirror MR snapshot:
   - Parse metadata → recover `github_repo`, `github_pr`, `head_sha`.
   - Read **all comments** and pick the **latest CI result comment**; resolve status from
     labels (`ci-running` → skip; `ci-successful`/`ci-failed` → terminal).
   - **Validate head_sha** (`validator.py`): compare mirror `head_sha` to the current
     GitHub PR head.
4. **Writeback** (`writeback/github_writeback.py`):
   - **Fresh** (`head_sha` matches): post the CI comment verbatim onto the GitHub PR, sync
     `ci-*` labels, and remove `ci-running`. Optionally create a GitHub **Check Run**
     (`BOT2_ENABLE_CHECK_RUN`).
   - **Stale** (`head_sha` no longer matches — the PR moved on): write the comment (with
     the mirror `head_sha` noted) but **do not touch `ci-running`** labels.
   - **Deduplication**: a persistent dedup key prevents re-posting the same result.
5. **Cleanup** (optional, `BOT2_ENABLE_CLEANUP=true`): after a successful writeback, close
   the mirror MR and delete its branch.
6. **Incremental comment sync** (when enabled in scanner/processor): non-CI discussion
   comments on mirror MRs are filtered via **`shared/gitcode_comments/`**
   (`BOT2_COMMENT_SYNC_MODE`: blacklist/whitelist) and posted to the linked GitHub PR.
   Bot 0 does **not** sync comments for mirror MRs.

Bot 2 also flips GitCode-side CLA labels on mirror MRs (`cla_labels.py`) during polling.

### State

`state/store.py` at `BOT2_DATA_DIR` (K8s PVC): a **dedup set** (already-written results)
and a **pending retry queue** (failed writebacks). Because both are local JSON, Bot 2 must
run with **`replicas: 1`**.

### Reliability

- Immediate retry via `shared/retry.retry_call` on transient GitHub errors
  (`BOT2_WRITEBACK_RETRY_ATTEMPTS`, default 3).
- On exhausted retries, the writeback is **enqueued to pending** and retried on the next
  poll cycle — so Bot 2 recovers from GitHub outages without losing results.

Bot 2 is deliberately **stateless with respect to Bot 1**: it never reads Bot 1's state
file; it reconstructs everything from the mirror MR metadata.

---

## 7. Bot 0 — GitCode Merge → GitHub Code Sync

**Package:** `bot0/`

### Trigger

Bot 0 supports both a **GitCode merge webhook** (`serve`, `POST /webhook` or
`/gitcode/webhook`) and a **poll mode** (`poll`, scanning recently merged MRs). It reacts
to a **GitCode MR/PR being merged**.

### Two merge paths

After parsing the merge event (`merge_request_id`, `target_branch`, `merge_commit_sha`),
Bot 0 branches on whether the GitCode MR carries **Bot 1 mirror metadata**
(`<!-- bot1-mirror-meta -->` in the description):

| Path | Detection | GitHub PR actions | Comment sync |
|------|-----------|-------------------|--------------|
| **Mirror MR** | Bot 1 metadata present | Merge or close linked GitHub PR + label | **Bot 2** (not Bot 0) |
| **Native GitCode MR** | No metadata + `BOT0_EXPORT_GITCODE_NATIVE_PR=true` | Export fork branch → create PR → merge → optional fork branch delete | **Bot 0** background worker (optional) |

Both paths always run **code sync** (GitCode `target_branch` → GitHub same branch, force-push
by default).

### Core flow (`handler.py::handle`)

1. **Idempotency** — dedup key `repo:mr_id:merge_sha`.
2. **Per-repo serial queue** (`repo_queue.py`) — same GitCode repo processes merges
   sequentially; different repos may run in parallel.
3. **Mirror MR** (`_load_github_mirror_ref`):
   - If `BOT0_MERGE_GITHUB_PR=true`, merge the linked GitHub PR **before** push.
   - Code sync: `git fetch gitcode <target>` → `reset --hard` → `git push github <target>`.
   - Post-sync: comment + `merged` label; close PR if still open (close mode).
4. **Native MR** (`native_pr_exporter.py`, when enabled):
   - Push export branch to **GitHub fork** (`GITHUB_FORK_TOKEN` for personal forks).
   - Default push SHA is **MR head** (`resolve_export_push_sha`); falls back to
     `merge_commit_sha` when head is already in base (avoids empty PR / extra merge commit).
   - Create upstream PR, merge via GitHub API (`BOT0_NATIVE_PR_MERGE_METHOD`).
   - Optionally delete fork export branch (`BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE`).
   - Export failure is **non-fatal** by default (`BOT0_EXPORT_NATIVE_PR_NON_FATAL=true`).
   - Enqueue **comment sync job** only for this path (not mirror MRs).
5. **Code sync** runs for both paths (native export may run before or in parallel with sync
   depending on config; merge finalization is non-fatal on API errors).

### GitHub merge method with fallback (mirror + native export PR)

`github_client.py::merge_pull_request` **always tries `merge` first**, and on `405`/`422`
(e.g. repo disallows merge commits, or "this branch can't be rebased") **falls back to
`BOT0_GITHUB_PR_MERGE_METHOD`** (mirror) or configured native method. A `405` that turns out
to be "already merged" is treated as success.

> Note: Merge/close failures are **non-fatal** — Bot 0 logs a WARN and still completes the
> code sync. Code consistency (force-push from GitCode) is prioritized over PR state.

### GitCode squash vs merge commit

Bot 0 **does not currently read** how GitCode merged the MR (squash / merge / rebase).
`MergeEvent` only carries `merge_commit_sha` and branch fields. The GitCode REST API returns
`squash: bool` on `PullRequest` after merge; webhook `object_attributes` may include similar
fields, but Bot 0 does not parse them yet. Native export pushes **MR head** by default so
GitHub PR commits align with GitCode MR commits; squash merges on GitCode collapse history
and are not specially handled.

### Background comment sync (`comment_sync/`)

When `BOT0_COMMENT_SYNC_ENABLED=true`, a worker polls GitCode MR comments and posts them to
the exported GitHub PR. Filtering uses **`shared/gitcode_comments/`** (same denylist/allowlist
as Bot 2). `BOT0_COMMENT_SYNC_TRANSPORT_FILTERS=true` (default) adds Bot0-specific skips
(issue comments, system messages, bot authors); set `false` to use only shared rules.

### State

`StateStore` at `BOT0_DATA_DIR` (K8s PVC): processed dedup records, comment-sync job queue,
plus a per-repo Git working directory for fetch/push.

### Reliability

- **Push retry** (`BOT0_PUSH_RETRY_ATTEMPTS`) on transient git errors.
- **GitHub API retry** (`BOT0_API_RETRY_ATTEMPTS`) on transient errors for
  comment/label/merge/close, via `shared/retry.retry_call`.
- **Fork operations** use `GITHUB_FORK_TOKEN` / `GITHUB_FORK_TOKEN_FILE` when set (required
  for deleting branches on personal fork repos).
- Bot 0 does **not** currently rotate `GITHUB_POLL_TOKENS` (single-token retry).

---

## 8. End-to-End Lifecycle of One PR

```
Contributor opens GitHub PR #123 (agent-core, base=main)
        │
        ▼  Bot 1 (poll)
   gate: mergeable + CLA + checks green?
        │ yes
        ▼
   push branch  github-pr-123-<sha7>  → GitCode
   create GitCode mirror MR (embeds metadata: github_pr=123, head_sha=...)
   label GitHub PR: ci-running
        │
        ▼  CodeArts CI runs (triggered by MR creation)
   check.py posts on the mirror MR:
     comment "✅ SUCCESS / ❌ FAILED"  +  label ci-successful / ci-failed
        │
        ▼  Bot 2 (poll)
   read mirror MR comment + label
   validate mirror head_sha == GitHub PR head?
     ├─ fresh → comment onto PR #123, set ci-successful, remove ci-running
     └─ stale → comment only, leave ci-running untouched
   (optional) close mirror MR + delete branch
        │
        ▼  human/automation merges the GitCode MR
        ▼  Bot 0 (webhook or poll on GitCode merge)
   mirror MR? ──yes──► resolve GitHub PR #123 from metadata
   │                    (merge mode) merge PR #123  [try merge → fallback]
   │                    git push target branch  GitCode → GitHub main
   │                    comment + label 'merged'  (+ close if close mode)
   │
   └── native MR + export enabled ──► push head to fork → GitHub export PR
                                        merge export PR → delete fork branch (opt)
                                        git push target branch
                                        enqueue comment sync (opt, Bot0 worker)
        │
        ▼
   GitHub main == GitCode main; mirror PR closed/merged; native export PR merged
```

If the PR is **updated** while CI is running, Bot 1 creates a **new** mirror branch/MR for
the new `head_sha`; Bot 2's `head_sha` validation ensures a late CI result for the old SHA
is written as **stale** rather than overwriting the fresh `ci-running` state.

---

## 9. Deployment Topology

All three bots run in the Kubernetes namespace `prow` (k3s), each as a **single-replica**
Deployment with its own PVC for state.

| Bot | Default mode | Env prefix | Data dir (PVC) | Replicas |
|-----|--------------|------------|----------------|----------|
| Bot 0 | webhook `serve` or `poll` | `BOT0_` | `/data/bot0` | 1 |
| Bot 1 | `poll` | `BOT1_` | `/data/bot1` | 1 |
| Bot 2 | `poll` | `BOT2_` | `/data/bot2` | 1 |

Shared conventions:

- **Credentials** are mounted as files (K8s Secrets): `GITHUB_TOKEN_FILE`,
  `GITCODE_TOKEN_FILE` (and optionally `GITCODE_BRANCH_TOKEN` for Bot 1's external branch
  repo).
- **Single replica is mandatory** for Bot 1 and Bot 2 because dedup/queue state is local
  JSON on the PVC; multiple replicas would double-process.
- **Image updates** must be loaded into the node's containerd
  (`docker save | k3s ctr images import -`) since the cluster is k3s without an external
  registry pull path in this setup; then `kubectl rollout restart`.
- Code changes are **not live** until the image is rebuilt and rolled out — changing env
  vars alone is insufficient for behavior implemented in code.

Shared libraries live at repo root: `shared/` (config, retry, logging, mirror map,
GitHub/GitCode helpers, **`gitcode_comments/`** — comment sync rules shared by Bot 0 and
Bot 2) and `GitCode-API/` (GitCode SDK).

---

## 10. Reliability & Idempotency Summary

| Mechanism | Bot 0 | Bot 1 | Bot 2 |
|-----------|-------|-------|-------|
| Event/result dedup | `repo:mr_id:merge_sha` | delivery id + `head_sha` | dedup set on result |
| In-request retry | push + API (`retry_call`) | `call_github_with_retry` | `retry_call` |
| Cross-cycle retry | comment-sync worker + poll | pending queue + active scan | **pending queue** |
| Token rotation | ✗ (single token) | ✓ `GITHUB_POLL_TOKENS` | ✗ (single token) |
| Persistent state | processed + comment jobs | snapshots + pending | dedup + pending |
| Per-repo serialization | ✓ `repo_queue` | — | — |

Key idempotency guarantees:

- Bot 1 will not create a duplicate mirror MR for an unchanged `head_sha`.
- Bot 2 will not post the same CI result twice, and correctly classifies late results as
  **stale**.
- Bot 0 will not re-process the same merge, and treats "already merged/closed" as success.

---

## 11. Common Failure Modes & Where to Look

| Symptom | Likely cause | Where |
|---------|--------------|-------|
| Repeated `conflicted` add/remove on a PR | `mergeable_state` flapping via `unknown` | Bot 1 `github_client.sync_conflicted_label` (fixed: ignore `unknown`) |
| `... transient error ... timed out; retry` then silence | retry succeeded silently (no-op result) | Bot 1 `github_retry` (now logs `ok after N attempts` / `failed after N`) |
| `405 Method Not Allowed` on merge | repo disallows the chosen merge method, or `mergeable_state=blocked` (branch protection / ruleset) | Bot 0 `merge_pull_request` (now tries `merge` → fallback squash/rebase) |
| `This branch can't be rebased` | PR history not linear (merge commits) | use `squash` fallback (implemented) |
| Merge fails but code still synced | expected — merge is non-fatal | Bot 0 WARN + continued push |
| CI result never appears on GitHub PR | mirror MR missing metadata, or `head_sha` moved (stale) | Bot 2 metadata parse + `validator` |
| Duplicate PR actions / double writeback | more than one replica | ensure `replicas: 1` + PVC mounted |

### Useful diagnostics (namespace `prow`)

```bash
# tail a bot's logs, filter by a GitHub PR number
kubectl -n prow logs deploy/bot0-gitcode-sync --since=24h | grep -E 'agent-core#15|github_pr=15'

# confirm the merge method a running Bot 0 actually loaded
kubectl -n prow exec deploy/bot0-gitcode-sync -- python -c "
from bot0_gitcode_sync.config import load_config
c = load_config(); print(c.merge_github_pr, c.github_pr_merge_method, c.merged_label)"

# inspect Bot 1 active syncs
kubectl -n prow exec deploy/bot1-pr-mirror -- python -c "
import json; d=json.load(open('/data/bot1/bot1-state.json'))
print('active_syncs=', sum(1 for v in d.get('syncs',{}).values() if v.get('status')=='active'))"
```

---

## 12. Configuration Quick Reference

Shared:

- `BOT_MIRROR_MAP` — GitHub↔GitCode repo mapping (all bots).
- `GITHUB_TOKEN(_FILE)`, `GITCODE_ACCESS_TOKEN` / `GITCODE_TOKEN_FILE`.

Bot 1:

- `GITCODE_BRANCH_TOKEN` — token for external branch repo fork/push/MR.
- `GITHUB_POLL_TOKENS` — extra PATs, also rotated on API retry.
- `BOT1_TRIGGER_CODEARTS_CI` (default `0`), `CODEARTS_TEST_ENV`.
- `BOT1_GITHUB_API_RETRY_ATTEMPTS` (3), `BOT1_GITHUB_API_TIMEOUT_SECONDS` (60).
- `BOT1_DATA_DIR=/data/bot1`.

Bot 2:

- `BOT2_POLL_INTERVAL_SECONDS` (60), `BOT2_WRITEBACK_RETRY_ATTEMPTS` (3).
- `BOT2_ENABLE_CHECK_RUN` (false), `BOT2_ENABLE_CLEANUP` (true).
- `BOT2_DATA_DIR=/data/bot2`.

Bot 0:

- `BOT0_FORCE_PUSH` (true).
- `BOT0_MERGE_GITHUB_PR` (false = close mode; true = merge mode).
- `BOT0_GITHUB_PR_MERGE_METHOD` (fallback after plain `merge` fails: `squash`/`rebase`).
- `BOT0_EXPORT_GITCODE_NATIVE_PR` (false), `BOT0_NATIVE_PR_MERGE_METHOD` (merge).
- `BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE` (true), `GITHUB_FORK_TOKEN(_FILE)`.
- `BOT0_COMMENT_SYNC_ENABLED` (false), `BOT0_COMMENT_SYNC_TRANSPORT_FILTERS` (true).
- `BOT0_MERGED_LABEL` (`merged`), `BOT0_PUSH_RETRY_ATTEMPTS` (3), `BOT0_API_RETRY_ATTEMPTS` (3).
- `BOT0_DATA_DIR=/data/bot0`, `GITCODE_WEBHOOK_SECRET`.

Bot 2 (comment rules shared with Bot 0):

- `BOT2_COMMENT_SYNC_MODE` (`blacklist` / `whitelist`) — same rule module as Bot 0 comment sync.

---

## 13. Design Principles (why it's built this way)

1. **Metadata-in-PR decoupling** — bots never call each other; all cross-bot state lives in
   the mirror MR description and PR labels. Any bot can restart without coordination.
2. **GitCode is the merge source of truth** — GitHub branches are force-aligned to GitCode
   after merge, so divergence self-heals on the next merge event.
3. **Idempotent + resumable** — every bot dedups and persists progress to a PVC, so restarts
   and retries never double-apply.
4. **Non-fatal PR finalization** — code sync succeeds even if GitHub PR merge/close is
   blocked by branch protection; PR state can be reconciled later.
5. **`head_sha` everywhere** — CI results are always tied to a specific commit, so results
   for superseded commits are recognized as stale instead of corrupting current status.
```
