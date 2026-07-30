# Bot 5 — GitCode → GitHub Release Sync

Bot 5 定时把 GitCode Release（标题、描述、附件）同步到对应的 GitHub 镜像仓。

- **调度**：K8s CronJob（默认每 2 小时），`concurrencyPolicy: Forbid`
- **鉴权**：与 **Bot 0** 共用 GitHub App（`openjiuwen-release-bot` / Secret `bot0-github-app`）
- **仓库列表**：只读 **`BOT_MIRROR_MAP`**（不读 `PROW_CONFIG`）
- **无 webhook / 无 studio**；一次性进程，跑完退出

```bash
python -m bot5_release_sync
```

配置见 [`bot5.env.example`](./bot5.env.example)。K8s 部署见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。

对照期仍保留仓库内 [`github-gitcode/`](../github-gitcode/) 旧脚本，便于与 bot5 行为对比；确认一致后再下线宿主 cron。
