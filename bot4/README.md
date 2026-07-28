# Bot 4 — GitCode open PR → GitHub PR

Bot 4 listens for GitCode PR webhooks (no historical backfill). When a PR is
`open`, has `openJiuwen-cla/yes`, and is not `conflicted`, it:

1. Pushes the GitCode PR head to a GitHub fork branch `sync/pr-{mr}`
2. Creates or updates an upstream GitHub PR from that fork branch
3. Writes `bot4-pr-sync-meta` on both PR bodies and labels the GitHub PR `sync-managed`

On unmerged `close`/`closed`, Bot4 reverses that: closes the GitHub PR, deletes the
fork branch, and clears the mapping from `bot4-pr-state.json`. On `merge`/`merged`,
Bot4 only clears its own mapping (GitHub merge cleanup stays with Bot 0).

Comments stay with Bot 2. Merge cleanup on GitHub stays with Bot 0 (which recognizes Bot4 meta).

**Issue links:** When `BOT4_ENABLE_ISSUE_LINK_SYNC=true`, Bot4 keeps GitHub PR ↔ GitCode MR
issue links in sync for PRs it manages. Reconciliation uses Bot3's issue mapping state
(`BOT3_STATE_FILE`); without a ready Bot3 registry, issue-link sync stays disabled. Sync is
driven entirely by a background poller (`BOT4_ISSUE_LINK_POLL_SECONDS`, default 600s)
that reconciles known mappings in round-robin batches
(`BOT4_ISSUE_LINK_RECONCILE_BATCH_SIZE`), so edits on either side are picked up without
needing a PR webhook. Each reconcile runs under the same per-MR queue lane as webhook-triggered PR sync, so the two
can never race for a given MR.

**PR body link rewrite:** When syncing GitCode MR descriptions to GitHub, Bot4 rewrites
mapped issue links via Bot3 state and PR/MR links via its own mappings plus read-only
Bot1 / Bot0 state (`BOT1_STATE_FILE`, `BOT0_STATE_FILE`) so mirrored and native-export
MRs resolve to GitHub `#N`.

```bash
python -m bot4_pr_sync serve
```

Configure from [`bot4.env.example`](./bot4.env.example) (生产) or
[`bot4-studio.env.example`](./bot4-studio.env.example) (test-sync).

**K8s 部署**（生产 + studio）见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。
