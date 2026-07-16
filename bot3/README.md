# Bot 3 — GitCode → GitHub issue sync

Bot 3 mirrors GitCode issues and their comments one way into mapped GitHub repositories
using a GitHub App installation token.

Configure from [`bot3.env.example`](./bot3.env.example), then run:

```bash
python -m bot3_issue_sync serve
python -m bot3_issue_sync once   # reconcile TODO (exits 0)
python -m bot3_issue_sync poll   # reconcile TODO (exits 0)
```

Run a **single replica** only: the local JSON state file is not safe for concurrent writers.

**Ubuntu + Kubernetes 生产部署**（与 Bot 0 / Bot 1 / Bot 2 同集群）见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。
