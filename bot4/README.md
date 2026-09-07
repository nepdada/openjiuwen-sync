# Bot 4 — GitCode 原生 open PR → GitHub

听 GitCode PR webhook（不做历史回填）。当 PR 为 `open`、带 `openJiuwen-cla/yes`、且无 `conflicted` 时：

1. 把 GitCode PR head 推到 GitHub fork 分支 `sync/pr-{n}`
2. 在 upstream 创建或更新 GitHub PR
3. 两侧正文写入 `bot4-pr-sync-meta`，GitHub PR 打 `sync-managed`

`BOT_MIRROR_MAP` 必须是 **`upstream@fork:gitcode`**。

未合入关闭：关 GitHub PR、删 fork 分支、清映射。合入后**只清自己的映射**；GitHub 合入清理归 Bot 0。

标题含 **「回合」** 的 PR 一般先由 Bot 2 把 `openJiuwen-cla/no` 翻成 `yes`，本 bot 才会搬。评论归 Bot 2。

## Issue 关联

`BOT4_ENABLE_ISSUE_LINK_SYNC` 默认 **开**。用 Bot 3 的映射做 GitHub PR ↔ GitCode PR 的 Issue 关联同步；Bot 3 注册表未就绪则不做。由后台 poller 驱动（默认 600s），不依赖 PR webhook。每次 reconcile 与 webhook 走同一条 per-PR 队列，避免抢同一 PR。

同步描述时改写 Issue / PR 链接（Bot3 映射 + 只读 Bot1 / Bot0 状态）。

能力对照见 [`docs/bot-capabilities.md`](../docs/bot-capabilities.md)。  
**K8s 部署**（生产 + studio）见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

如果只有 Jenkins 节点能访问 GitHub / GitCode 外网，不要在普通内网服务器部署 Bot4 服务；改由 Jenkins webhook job 执行 `scripts/jenkins-run-pr-sync.sh`。该脚本调用 `python -m bot4_pr_sync handle <payload>` 单次处理 GitCode PR webhook。

```bash
python -m bot4_pr_sync serve
bot4/scripts/jenkins-run-pr-sync.sh
```

配置：[`bot4.env.example`](./bot4.env.example)（生产）、[`bot4-studio.env.example`](./bot4-studio.env.example)（测试仓）。
