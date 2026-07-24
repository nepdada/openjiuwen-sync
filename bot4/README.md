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
driven entirely by a background poller (`BOT4_ISSUE_LINK_POLL_SECONDS`) that sweeps all known
mappings on an interval, so edits on either side are picked up without needing a PR webhook.
Each reconcile runs under the same per-MR queue lane as webhook-triggered PR sync, so the two
can never race for a given MR.

```bash
python -m bot4_pr_sync serve
```

Configure from [`bot4-studio.env.example`](./bot4-studio.env.example) for test-sync.

**Studio K8s deploy**见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**.
