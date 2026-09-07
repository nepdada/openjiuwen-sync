# Bot 5 — GitCode → GitHub Release 同步

定时把 GitCode Release（标题、描述、附件）同步到对应的 GitHub 镜像仓（仅 `BOT_MIRROR_MAP`）。

- **调度**：K8s CronJob（默认每 2 小时），`concurrencyPolicy: Forbid`（上一轮未结束则跳过）
- 若只有 Jenkins 节点能访问 GitHub / GitCode 外网，改用 Jenkins 定时 job 执行 `scripts/jenkins-run-release-sync.sh`
- **鉴权**：与 **Bot 0** 共用 GitHub App（`bot0-github-app`）
- **无 webhook / 无 studio**；一次性进程，跑完退出
- 校验 tag SHA；GitHub 上缺对应 commit 则**暂停该仓**
- 默认跳过 GitCode 自动源码包（GitHub 自带 zip/tar.gz）
- 失败可告警；正文里的 Issue / PR 链接可按只读的 Bot1 / Bot3 / Bot4 状态改写

能力对照见 [`docs/bot-capabilities.md`](../docs/bot-capabilities.md)。  
配置见 [`bot5.env.example`](./bot5.env.example)。K8s 部署见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

```bash
python -m bot5_release_sync
bot5/scripts/jenkins-run-release-sync.sh
```
