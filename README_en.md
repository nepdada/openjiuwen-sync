# openJiuwen-sync

[中文](README.md)

GitHub ↔ GitCode mirror sync: six bots cooperate on PR mirroring, comment/CI sync, post-merge branch alignment, issue mirroring, native GitCode open-PR sync, and Release sync.

Production is **webhook `serve`** first (Bot 0 listens only for merge webhooks, no merged-PR poller; Bot 1 / 2 / 4 add background pending / reconcile / issue-link catch-up). Bot 5 is a CronJob. Prod and studio may share or split PVCs; isolate repos with non-overlapping `BOT_MIRROR_MAP`.

| Bot | Directory | Role |
|-----|-----------|------|
| Bot 0 | [`bot0/`](bot0/) | GitCode PR merge → GitHub branch sync; finalize Bot1 mirror PRs / Bot4 sync PRs; optionally export merged native PRs that **Bot 4 never synced** as GitHub PRs |
| Bot 1 | [`bot1/`](bot1/) | GitHub PR → GitCode mirror PR + CI; skip Bot0 export / Bot4 sync PRs; bidirectional PR↔Issue links (with tombstones) |
| Bot 2 | [`bot2/`](bot2/) | Bidirectional comments on mirror PRs / Bot4 PRs (default blacklist); CI result writeback + full GitCode→GitHub label sync (no whitelist); GitCode CLA `no`→`yes` (mirror PRs and backport PRs) |
| Bot 3 | [`bot3/`](bot3/) | Native GitCode issues → GitHub (reverse optional); do not sync security bugs or private issues |
| Bot 4 | [`bot4/`](bot4/) | Open GitCode PRs (`cla/yes`, not conflicted) → GitHub fork `sync/pr-{n}`; bidirectional PR issue-link sync (depends on Bot 3) |
| Bot 5 | [`bot5/`](bot5/) | GitCode Release → GitHub Release (CronJob; shares Bot 0’s GitHub App) |

Full capability table: [`docs/bot-capabilities_en.md`](docs/bot-capabilities_en.md) ([中文](docs/bot-capabilities.md)).

### How they fit together

```
GitHub PR ──Bot1──► GitCode mirror PR ──CI──► Bot2 ──► GitHub CI comment/labels
                │                              ▲
                │                              └── bidirectional comments (mirror PR + Bot4 PR)
GitCode merge ──Bot0──► GitHub branch + PR finalization
GitCode Issue ──Bot3──► GitHub Issue (reverse optional)
GitCode native open PR ──Bot4──► GitHub sync PR
GitCode Release ──Bot5──► GitHub Release
```

### Shared code and state

- Shared libraries: [`shared/`](shared/) (`mirror_map`, `gitcode_comments` filters, `issue_links` tombstones/planner, cross-platform link rewrite, `state_lock`, …)
- Bots mount peer state **read-only** (link rewrite / registries); there is no shared business database
- PVCs: Bot1 / Bot3 / Bot4 prod↔studio **may share** a claim (maps must not overlap); Bot0 / Bot2 studio use **separate** PVCs; Bot5 has no PVC of its own

End-to-end write-up: [`docs/PIPELINE-TECHNICAL-REPORT.md`](docs/PIPELINE-TECHNICAL-REPORT.md).

## Deploy

Per-bot Kubernetes docs:

- [bot0/DEPLOY-UBUNTU-K8S.md](bot0/DEPLOY-UBUNTU-K8S.md)
- [bot1/DEPLOY-UBUNTU-K8S.md](bot1/DEPLOY-UBUNTU-K8S.md)
- [bot2/DEPLOY-UBUNTU-K8S.md](bot2/DEPLOY-UBUNTU-K8S.md)
- [bot3/DEPLOY-UBUNTU-K8S.md](bot3/DEPLOY-UBUNTU-K8S.md)
- [bot4/DEPLOY-UBUNTU-K8S.md](bot4/DEPLOY-UBUNTU-K8S.md)
- [bot5/DEPLOY-UBUNTU-K8S.md](bot5/DEPLOY-UBUNTU-K8S.md)

## Acknowledgments

This repo vendors the [GitCode-API](GitCode-API/) Python SDK for GitCode REST. Upstream:

- **Repository:** [https://github.com/Trenza1ore/GitCode-API](https://github.com/Trenza1ore/GitCode-API)
- **Clone:** `git@github.com:Trenza1ore/GitCode-API.git`

Thanks to the upstream maintainers. Code under `GitCode-API/` keeps its original license (see [GitCode-API/LICENSE](GitCode-API/LICENSE)).
