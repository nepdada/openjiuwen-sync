# Bot 3 — GitCode ↔ GitHub Issue 同步

> 当前生产方向为 GitHub → GitCode，并由 Jenkins 单次脚本触发。`BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC=false` 禁止 GitCode 反向写回 GitHub，`BOT3_ENABLE_REVERSE_STATE_SYNC=true` 会同步 GitHub 的关闭/重开和评论删除。

把 GitCode **原生 Issue** 搬运到映射后的 GitHub 仓（创建 / 更新 / 关闭 / 重开），并同步评论、标签、优先级、Issue 类型。使用 **GitHub App** installation token（与 Bot 2 同一 App 家族，不是 PAT）。

**「安全漏洞」及 private / confidential issue 不同步。**

反向（GitHub 原生 Issue / 评论 → GitCode）在配了 GitCode token 和 GitHub Issue webhook 后可用。关闭 / 重开 / 删除等**状态**另由 `BOT3_ENABLE_REVERSE_STATE_SYNC` 控制（默认关）；未开时 GitHub 关闭 Issue 一般只在 GitCode 留一条状态通知评论。

生产默认 **`serve`**。`once` / `poll` 的全量 reconcile **尚未实现**（直接退出 0）。

如果只有 Jenkins 节点能访问 GitHub / GitCode 外网，不要在普通内网服务器部署 Bot3 服务；改由 Jenkins webhook job 执行 `scripts/jenkins-run-issue-sync.sh`。该脚本调用 `python -m bot3_issue_sync handle <payload>` 单次处理 GitCode / GitHub issue webhook。GitCode -> GitHub 方向需要 GitHub App；GitHub -> GitCode 反向 job 只需要 GitCode token 与镜像映射。

只跑 **单副本**：本地 JSON 状态不支持并发写。prod↔studio 可共用 `bot3-data` PVC（`BOT_MIRROR_MAP` 不可重叠）。

能力对照见 [`docs/bot-capabilities.md`](../docs/bot-capabilities.md)。  
**生产部署**见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

```bash
python -m bot3_issue_sync serve
bot3/scripts/jenkins-run-issue-sync.sh
```

配置见 [`bot3.env.example`](./bot3.env.example)。GitCode webhook 常与 Bot 0 共用 Secret；GitHub webhook 常与 Bot 1 共用 Secret。
