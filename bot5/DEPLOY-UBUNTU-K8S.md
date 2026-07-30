# Ubuntu 远程 K8s 部署 Bot 5（GitCode → GitHub Release 同步）

面向：与 Bot 0–4 同一 `prow` 命名空间；**CronJob 批处理**，无 Ingress / webhook。

## 0. 上线前须知


| 已具备                  | 说明                                                                            |
| -------------------- | ----------------------------------------------------------------------------- |
| 与 Bot0 共用 GitHub App | Secret `bot0-github-app`（Contents 读写，创建 release / 上传附件）                       |
| `BOT_MIRROR_MAP`     | **必填**；Bot5 **不读** `PROW_CONFIG`                                              |
| GitCode token        | 默认复用 Secret `bot0-gitcode-token`                                              |
| 防重叠                  | CronJob `concurrencyPolicy: Forbid`；`activeDeadlineSeconds: 21600`            |
| 大附件落盘                | `emptyDir` → `/tmp/bot5-assets`（`BOT5_TMP_DIR`），`sizeLimit: 3Gi`；内存 limit 1Gi |
| 正文链接转义               | CronJob **需**挂载 `bot1-data`/`bot3-data`/`bot4-data`（与 bot2 相同，否则 Pod 起不来）；卷内 state **文件**缺失时仍跑 sync（不做 Issue/PR 映射，但裸 `#N` 仍会 neutralize） |


## 1. 把代码弄到服务器（不用 git merge）

在**开发机**打包 monorepo（Bot 5 依赖 `shared/` + `GitCode-API/` + `bot5/`）：

```bash
cd /path/to/github-gitcode-pr
tar czf github-gitcode-pr-bot5.tgz \
  --exclude='**/__pycache__' \
  --exclude='**/.pytest_cache' \
  --exclude='GitCode-API/.git' \
  shared GitCode-API bot5
scp github-gitcode-pr-bot5.tgz root@111.119.247.215:/opt/
```

若 Bot 0–4 已在同一目录，可直接 rsync / 覆盖 `bot5/`，无需重复传 `shared` 与 `GitCode-API`。

在**服务器**上：

```bash
sudo mkdir -p /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot5.tgz -C /opt/github-gitcode-pr-src
cd /opt/github-gitcode-pr-src
```



## 2. 构建镜像

在服务器源码目录（`/opt/github-gitcode-pr-src`）：

```bash
./bot5/scripts/build-image.sh
# 记下 export BOT5_IMAGE=bot5-release-sync:TIMESTAMP
docker save "${BOT5_IMAGE}" | sudo k3s ctr images import -
```



## 3. ConfigMap `bot5-env`

至少包含 `BOT_MIRROR_MAP`（与生产 bot0/bot1 映射一致的仓）：

```bash
kubectl -n prow create configmap bot5-env \
  --from-literal=BOT_MIRROR_MAP='openJiuwen-ai/agent-core:openJiuwen/agent-core' \
  --from-literal=SKIP_TAGS_OLDER_THAN_DAYS=10 \
  --dry-run=client -o yaml | kubectl apply -f -
```

也可从 env 文件生成（模板：`bot5/bot5.env.example`）：

```bash
sudo mkdir -p /opt/prowx-deploy
sudo cp /opt/github-gitcode-pr-src/bot5/bot5.env.example /opt/prowx-deploy/bot5.env
sudo nano /opt/prowx-deploy/bot5.env   # 至少填 BOT_MIRROR_MAP
kubectl -n prow create configmap bot5-env \
  --from-env-file=/opt/prowx-deploy/bot5.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

可选：`UPLOAD_TIMEOUT`、`REQUIRE_TAG_SHA_MATCH`、`SYNC_SOURCE_PACKAGES`、`DINGTALK_WEBHOOK` 等（见 `bot5.env.example`）。

## 4. 应用 CronJob

```bash
export BOT5_IMAGE=bot5-release-sync:TAG
sed "s|REPLACE_ME_IMAGE|${BOT5_IMAGE}|g" bot5/deploy/bot5-cron.yaml | kubectl apply -f -
```

默认每 2 小时跑一次（`schedule: "0 */2 * * *"`）。改间隔编辑 `[bot5/deploy/bot5-cron.yaml](./deploy/bot5-cron.yaml)` 里的 `spec.schedule`，然后重新 apply，或：

```bash
kubectl -n prow edit cronjob bot5-release-sync
```



## 5. 手动试跑

```bash
kubectl -n prow create job --from=cronjob/bot5-release-sync "bot5-manual-$(date +%s)"
kubectl -n prow logs -l job-name=bot5-manual-... --timestamps --tail=-1
```

日志开头应有：`[bot5] GitHub auth: GitHub App (shared with bot0)`。

## 6. 更新代码后再发版

开发机重新打包并上传后，在服务器解压并重建镜像：

```bash
# 开发机
tar czf github-gitcode-pr-bot5.tgz shared GitCode-API bot5
scp github-gitcode-pr-bot5.tgz root@111.119.247.215:/opt/

# 服务器
cd /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot5.tgz -C /opt/github-gitcode-pr-src
./bot5/scripts/build-image.sh
docker save "${BOT5_IMAGE}" | sudo k3s ctr images import -
kubectl -n prow set image cronjob/bot5-release-sync bot5="${BOT5_IMAGE}"
# 若改了 deploy yaml（emptyDir / state 卷 / 内存 / BOT*_STATE_FILE），必须再 apply：
# sed "s|REPLACE_ME_IMAGE|${BOT5_IMAGE}|g" bot5/deploy/bot5-cron.yaml | kubectl apply -f -
```



## 7. 退出码


| Code | 含义                                         |
| ---- | ------------------------------------------ |
| 0    | 全部成功                                       |
| 1    | 配置错误                                       |
| 2    | 同步失败 / tag SHA 阻塞 / 缺 commit（会触发通知渠道，若已配置） |


