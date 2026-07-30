# Ubuntu 远程 K8s 部署 Bot 5（GitCode → GitHub Release 同步）

面向：与 Bot 0–4 同一 `prow` 命名空间；**CronJob 批处理**，无 Ingress / webhook。

## 0. 上线前须知

| 已具备 | 说明 |
|--------|------|
| 与 Bot0 共用 GitHub App | Secret `bot0-github-app`（Contents 读写，创建 release / 上传附件） |
| `BOT_MIRROR_MAP` | **必填**；Bot5 **不读** `PROW_CONFIG` |
| GitCode token | 默认复用 Secret `bot0-gitcode-token` |
| 防重叠 | CronJob `concurrencyPolicy: Forbid`；`activeDeadlineSeconds: 21600` |

对照期可与宿主旧 `pair-sync-cron.sh` 并存；确认行为一致后再停旧 cron（避免双写同一 release）。

## 1. 构建镜像

在 monorepo 根目录：

```bash
./bot5/scripts/build-image.sh
# 记下 export BOT5_IMAGE=bot5-release-sync:TIMESTAMP
docker save "${BOT5_IMAGE}" | sudo k3s ctr images import -
```

## 2. ConfigMap `bot5-env`

至少包含 `BOT_MIRROR_MAP`（与生产 bot0/bot1 映射一致的仓）：

```bash
kubectl -n prow create configmap bot5-env \
  --from-literal=BOT_MIRROR_MAP='openJiuwen-ai/agent-core:openJiuwen/agent-core' \
  --from-literal=SKIP_TAGS_OLDER_THAN_DAYS=10 \
  --dry-run=client -o yaml | kubectl apply -f -
```

可选：`UPLOAD_TIMEOUT`、`REQUIRE_TAG_SHA_MATCH`、`SYNC_SOURCE_PACKAGES`、`DINGTALK_WEBHOOK` 等（见 `bot5.env.example`）。

## 3. 应用 CronJob

```bash
export BOT5_IMAGE=bot5-release-sync:TAG
sed "s|REPLACE_ME_IMAGE|${BOT5_IMAGE}|g" bot5/deploy/bot5-cron.yaml | kubectl apply -f -
```

## 4. 手动试跑与对照

```bash
kubectl -n prow create job --from=cronjob/bot5-release-sync "bot5-manual-$(date +%s)"
kubectl -n prow logs -l job-name=bot5-manual-... -f
```

日志开头应有：`[bot5] GitHub auth: GitHub App (shared with bot0)`。

与旧脚本对照时，可先只映射测试仓，或错开时间窗，避免两边同时写同一 release。

## 5. 退出码

| Code | 含义 |
|------|------|
| 0 | 全部成功 |
| 1 | 配置错误 |
| 2 | 同步失败 / tag SHA 阻塞 / 缺 commit（会触发通知渠道，若已配置） |
