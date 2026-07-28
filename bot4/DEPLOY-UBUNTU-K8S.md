# Bot 4 — Ubuntu + Kubernetes（生产 + studio）

Bot4 把满足 CLA 条件的 **GitCode open PR** 搬到 GitHub（fork branch `sync/pr-{n}`）。
不做历史 backfill / 全仓 poll。

| 资源 | 生产 | Studio |
| --- | --- | --- |
| Deployment / Service | `bot4-pr-sync` | `bot4-pr-sync-studio` |
| ConfigMap | `bot4-env`（`bot4.env`） | `bot4-studio-env` |
| 容器端口 `BOT4_PORT` | **8089** | **8088** |
| Ingress path | `/bot4/...` | `/bot4-studio/...` |
| PVC | **共用** `bot4-data` | **共用** `bot4-data` |
| Bot0 state 挂载 | `bot0-data` → `/data/bot0` | `bot0-studio-data` → `/data/bot0-studio` |
| Secrets | 共用 `bot4-studio-github-app` / `github-fork-token` / `bot0-webhook` / `bot4-gitcode-token` | 同左 |
| `BOT_MIRROR_MAP` | 生产仓（如 agent-core） | 仅 test-sync；**不得重叠** |

## 前置

- 独立 GitHub App（sync bot）：Contents / Pull requests / Issues write
- `GITHUB_FORK_TOKEN`：推 fork 仓库分支（与 Bot0 相同）
- GitCode webhook secret（可与 Bot0 共用 `bot0-webhook`）
- `BOT_MIRROR_MAP` 含 fork：`upstream@fork:gitcode`

## 把代码弄到服务器（不用 git merge）

在**开发机**打包 monorepo（Bot 4 依赖 `shared/` + `GitCode-API/` + `bot4/`）：

```bash
cd /path/to/github-gitcode-pr
tar czf github-gitcode-pr-bot4.tgz \
  --exclude='bot4/data' \
  --exclude='**/__pycache__' \
  --exclude='**/.pytest_cache' \
  --exclude='GitCode-API/.git' \
  shared GitCode-API bot4
scp github-gitcode-pr-bot4.tgz root@111.119.247.215:/opt/
```

若 Bot 0 / Bot 1 / Bot 2 已在同一目录，可直接 rsync / 覆盖 `bot4/`，无需重复传 `shared` 与 `GitCode-API`。

在**服务器**上：

```bash
sudo mkdir -p /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot4.tgz -C /opt/github-gitcode-pr-src
cd /opt/github-gitcode-pr-src
```

Studio 源码目录若独立：

```bash
sudo mkdir -p /opt/github-gitcode-pr-src-bot4-studio
sudo tar xzf /opt/github-gitcode-pr-bot4.tgz -C /opt/github-gitcode-pr-src-bot4-studio
cd /opt/github-gitcode-pr-src-bot4-studio
```



## Studio 快速部署

1. 准备 env：

```bash
sudo cp bot4/bot4-studio.env.example /opt/prowx-deploy/bot4-studio.env
# 编辑 BOT_MIRROR_MAP（建议只挂 test-sync）
kubectl -n prow create configmap bot4-studio-env \
  --from-env-file=/opt/prowx-deploy/bot4-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

1. 准备 Secret（示例名）：

- `bot4-studio-github-app`：`app-id` / `installation-id` / `account` / `private-key.pem`
- `github-fork-token`：`token`
- `bot0-webhook`：`secret`（GitCode）
- `bot4-gitcode-token`：`token`（主机文件 `/opt/prowx-secrets/bot4-gitcode-token`）

创建 / 更新 GitCode token Secret：

```bash
# 先把 PAT 写到主机文件（若还没有）
# sudo nano /opt/prowx-secrets/bot4-gitcode-token
# sudo chmod 600 /opt/prowx-secrets/bot4-gitcode-token

kubectl -n prow create secret generic bot4-gitcode-token \
  --from-file=token=/opt/prowx-secrets/bot4-gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -
```
1. 构建并导入镜像：

```bash
bash bot4/scripts/build-image-studio.sh
# 脚本会打印：export BOT4_IMAGE=bot4-pr-sync-studio:<BUILD_ID>
# 复制执行该行，或：
# export BOT4_IMAGE=bot4-pr-sync-studio:20260724-121530   # 用脚本输出的真实 tag
docker save "${BOT4_IMAGE}" | sudo k3s ctr images import -
```

1. 应用 Deployment / Ingress：

```bash
# BOT4_IMAGE 必须是上一步的真实 tag，不要写字面量 TAG
sed "s|REPLACE_ME_IMAGE|${BOT4_IMAGE}|g" bot4/deploy/bot4-deploy-studio.yaml | kubectl apply -f -

export NIPIO_HOST="${PUBLIC_IP}.nip.io"
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot4/deploy/nipio/ingress-bot4-studio-shared-path.yaml | kubectl apply -f -
```

1. 在 GitCode `test-sync` 配置 webhook：

`https://${NIPIO_HOST}/bot4-studio/gitcode/webhook`

触发：Merge Request / Pull Request 事件。

## 更新代码（与 Bot0 / Bot1 / Bot2 类似）

`kubectl set image` **只换镜像**，不会更新 Deployment 里的 `env` / `containerPort` / volume（例如 `BOT4_PORT`、`bot3-data` / `bot1-data` 挂载、`BOT3_STATE_FILE` / `BOT1_STATE_FILE`）。代码或 deploy yaml 有变更时，务必 **重新 apply** `bot4-deploy-studio.yaml`。

在**开发机**重新打包并上传最新 Bot4（必须含 `shared/`，issue-link 依赖 `shared/issue_links`）：

```bash
cd /path/to/github-gitcode-pr
tar czf github-gitcode-pr-bot4.tgz \
  --exclude='bot4/data' \
  --exclude='**/__pycache__' \
  --exclude='**/.pytest_cache' \
  --exclude='GitCode-API/.git' \
  shared GitCode-API bot4
scp github-gitcode-pr-bot4.tgz root@111.119.247.215:/opt/
```

在**服务器**解压（按实际源码目录二选一）：

```bash
# 与其它 bot 共用源码树
sudo tar xzf /opt/github-gitcode-pr-bot4.tgz -C /opt/github-gitcode-pr-src

# 或 studio 独立目录
sudo tar xzf /opt/github-gitcode-pr-bot4.tgz -C /opt/github-gitcode-pr-src-bot4-studio
```

然后在源码目录重建镜像、导入 k3s，并 **apply Deployment**（脚本会打印真实 tag，形如 `bot4-pr-sync-studio:20260724-123456`；**不要**字面写 `TAG`）：

```bash
cd /opt/github-gitcode-pr-src-bot4-studio   # 或 /opt/github-gitcode-pr-src

# 1) 若改过 env 文件，先刷 ConfigMap（可选但推荐）
# sudo cp bot4/bot4-studio.env.example /opt/prowx-deploy/bot4-studio.env  # 仅首次
# 编辑 /opt/prowx-deploy/bot4-studio.env 后：
kubectl -n prow create configmap bot4-studio-env \
  --from-env-file=/opt/prowx-deploy/bot4-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -

# 2) 构建并导入镜像
bash bot4/scripts/build-image-studio.sh
# 脚本结束会打印：export BOT4_IMAGE=bot4-pr-sync-studio:<BUILD_ID>
# 复制执行该行，或手动：
# export BOT4_IMAGE=bot4-pr-sync-studio:20260724-123456

docker save "${BOT4_IMAGE}" | sudo k3s ctr images import -

# 3) 用完整 yaml 更新 Deployment（含 image、端口、bot3-data 等）
sed "s|REPLACE_ME_IMAGE|${BOT4_IMAGE}|g" bot4/deploy/bot4-deploy-studio.yaml | kubectl apply -f -

kubectl -n prow rollout restart deployment/bot4-pr-sync-studio
kubectl -n prow rollout status deployment/bot4-pr-sync-studio

# 4) 冒烟：端口 / Bot3 挂载 / healthz
kubectl -n prow get deploy bot4-pr-sync-studio -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="BOT4_PORT")].value}{"\n"}{.spec.template.spec.containers[0].env[?(@.name=="BOT3_STATE_FILE")].value}{"\n"}{.spec.template.spec.containers[0].env[?(@.name=="BOT1_STATE_FILE")].value}{"\n"}'
kubectl -n prow exec deploy/bot4-pr-sync-studio -- printenv BOT4_PORT BOT3_STATE_FILE BOT1_STATE_FILE BOT4_ENABLE_ISSUE_LINK_SYNC
kubectl -n prow exec deploy/bot4-pr-sync-studio -- ls -la /data/bot3/ || true
kubectl -n prow exec deploy/bot4-pr-sync-studio -- \
  python -c "import os,urllib.request; print(urllib.request.urlopen('http://127.0.0.1:'+os.environ['BOT4_PORT']+'/healthz').read().decode())"
```

若刚才已经 build 成功但忘了记下 tag：

```bash
docker images 'bot4-pr-sync-studio' --format '{{.Repository}}:{{.Tag}}' | head
# 选最新一行，例如 bot4-pr-sync-studio:20260724-121530
export BOT4_IMAGE=bot4-pr-sync-studio:20260724-121530
docker save "${BOT4_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT4_IMAGE}|g" bot4/deploy/bot4-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot4-pr-sync-studio
```

看日志：

```bash
kubectl -n prow logs -f deployment/bot4-pr-sync-studio
```



## 生产快速部署

与 Studio 能力一致：`serve` + Ingress + 共用 Secret。差异只有 Deployment / ConfigMap / Ingress 路径，以及 `BOT0_STATE_FILE` 挂生产 `bot0-data`。`BOT_MIRROR_MAP` 不得与 studio 重叠。

### 1. env（ConfigMap）

```bash
sudo cp bot4/bot4.env.example /opt/prowx-deploy/bot4.env
sudo nano /opt/prowx-deploy/bot4.env
```

生产仓示例（**不要**写 test-sync；fork 仓按实际填写）：

```bash
BOT_MIRROR_MAP=openJiuwen-ai/agent-core@openjiuwenai/agent-core:openJiuwen/agent-core
BOT4_ENABLE_ISSUE_LINK_SYNC=true
BOT4_ISSUE_LINK_POLL_SECONDS=600
```

```bash
kubectl -n prow create configmap bot4-env \
  --from-env-file=/opt/prowx-deploy/bot4.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 2. Secrets（与 Studio **共用**，跳过已存在的）

若 studio 已创建，**直接复用**，无需再建：

- `bot4-studio-github-app`
- `github-fork-token`
- `bot0-webhook`
- `bot4-gitcode-token`

缺 GitCode token 时：

```bash
kubectl -n prow create secret generic bot4-gitcode-token \
  --from-file=token=/opt/prowx-secrets/bot4-gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 3. 构建镜像并 apply Deployment

```bash
cd /opt/github-gitcode-pr-src
bash bot4/scripts/build-image.sh
# 脚本结束会打印：export BOT4_IMAGE=bot4-pr-sync:<BUILD_ID>
# 复制执行该行

docker save "${BOT4_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT4_IMAGE}|g" bot4/deploy/bot4-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot4-pr-sync

kubectl -n prow exec deploy/bot4-pr-sync -- \
  python -c "import os,urllib.request; print(urllib.request.urlopen('http://127.0.0.1:'+os.environ['BOT4_PORT']+'/healthz').read().decode())"
kubectl -n prow exec deploy/bot4-pr-sync -- printenv BOT_MIRROR_MAP BOT0_STATE_FILE BOT3_STATE_FILE
```

### 4. Ingress（与 Studio **分开**）

```bash
export PUBLIC_IP=111.119.247.215   # 换成公网 IP
export NIPIO_HOST="${PUBLIC_IP}.nip.io"
export INGRESS_CLASS=traefik
export CLUSTER_ISSUER=letsencrypt-prod

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot4/deploy/nipio/ingress-bot4-shared-path.yaml | kubectl apply -f -

curl -sS "https://${NIPIO_HOST}/bot4/healthz"
```

| | 生产 | Studio |
| --- | --- | --- |
| 共用 Host path | `/bot4/...` | `/bot4-studio/...` |
| Webhook URL | `https://${NIPIO_HOST}/bot4/gitcode/webhook` | `.../bot4-studio/gitcode/webhook` |

### 5. 平台侧 webhook（只绑**生产仓**）

Secret 值与 Studio 相同，**URL 用生产 Ingress**。

**GitCode**（如 `openJiuwen/agent-core`）：

| 项 | 值 |
| --- | --- |
| URL | `https://<IP>.nip.io/bot4/gitcode/webhook` |
| Secret | 与 `bot0-webhook` / studio 相同 |
| 事件 | Merge Request / Pull Request |

测试仓 webhook **继续指向 studio**，不要改成生产 URL。

### 6. 更新生产代码

```bash
cd /opt/github-gitcode-pr-src

# 若改过 env：
kubectl -n prow create configmap bot4-env \
  --from-env-file=/opt/prowx-deploy/bot4.env \
  --dry-run=client -o yaml | kubectl apply -f -

bash bot4/scripts/build-image.sh
# export BOT4_IMAGE=bot4-pr-sync:<BUILD_ID>
docker save "${BOT4_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT4_IMAGE}|g" bot4/deploy/bot4-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot4-pr-sync
kubectl -n prow rollout status deployment/bot4-pr-sync
```

`kubectl set image` **只换镜像**，不会更新 env / volume；代码或 deploy yaml 有变更时务必 **重新 apply** `bot4-deploy.yaml`。

## 联调注意

- Bot1 必须已部署含 `bot4_sync_filter` 的版本，否则会镜像 Bot4 创建的 GitHub PR。
- Bot0 必须已识别 `bot4-pr-sync-meta`，合入时走收尾而不是 native export。
- Bot2 通过只读挂载 `bot4-data`（`BOT4_STATE_FILE`）发现 Bot4 同步的 GitCode MR；也可通过 webhook / PR body meta 反查。
- 生产与 studio 的 `BOT_MIRROR_MAP` **不得**映射同一仓，否则会重复建 GitHub PR。
- 生产与 studio 可共用 PVC `bot4-data`：webhook / merge tombstone / issue-link poller /
  Bot4 store body-rewrite **都会按本实例 `BOT_MIRROR_MAP` 过滤**，不会处理或改写
  map 外仓库（如 studio 的 jiuwenswarm 映射对生产不可见）。



## 双向 Issue 关联同步（poller）

- `BOT4_ENABLE_ISSUE_LINK_SYNC`（默认 `true`）+ `BOT4_ISSUE_LINK_POLL_SECONDS`（默认 `600`）
- `BOT4_ISSUE_LINK_RECONCILE_BATCH_SIZE`（默认 `20`，round-robin）
- `BOT4_ISSUE_LINK_RECONCILE_429_BACKOFF_SECONDS`（默认 `3600`，撞 GitCode 429 后暂停）
控制后台 poller：每隔 N 秒对所有已知 PR/MR 映射跑一次 issue 关联协调
（`IssueLinkReconciler`），写入双方 neutral fenced Related Issues block。
- 协调任务通过与 webhook 相同的 `MrSyncQueue` 按 MR key 串行执行，避免和
webhook 触发的同步互相竞态。
- 跨平台 issue 映射依赖只读挂载的 Bot3 状态文件：`BOT3_STATE_FILE`
（`/data/bot3/bot3-issue-state.json`，与 Bot1/Bot2 studio 共用同一个
`bot3-data` PVC，部署前请在集群上确认真实 PVC 名）。
- Bot1 搬走的 GitCode MR 链接改写依赖只读挂载：`BOT1_STATE_FILE`
（`/data/bot1/bot1-state.json`，PVC `bot1-data`）。
- Bot0 native export 的 MR 链接改写依赖只读挂载：`BOT0_STATE_FILE`
（studio：`/data/bot0-studio/bot0-state.json`，PVC `bot0-studio-data`；
生产 Bot0 则是 `/data/bot0/bot0-state.json` / `bot0-data`）。
- **仅 apply yaml 不够**：必须重新 build/push Bot4 镜像，否则镜像里没有
`bot0_native_export_registry` / `bot1_registry` 改写代码。
- 开关关闭或 `BOT3_STATE_FILE` 未挂载/不存在时，poller 只打一条日志后
no-op，不会导致 serve 启动失败。

