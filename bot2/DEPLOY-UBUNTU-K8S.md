# Ubuntu 远程 K8s 部署 Bot 2（GitCode CI 结果 → GitHub PR 回写）

面向：**已有 Kubernetes**（与 Bot 0 / Bot 1 同一套集群）、**不想在服务器上 git merge**，用 **拷贝目录 + 构建镜像** 上线 Bot 2。

Bot 2 生产与 Studio 均跑 **`serve`**（Webhook + 低频 reconcile）。Webhook Secret **共用** `bot2-webhook`（源文件见 §11B）。与 Bot 1 共用 `prow` 命名空间、Token / App Secret 与 `prow-config` ConfigMap。**Ingress URL 路径**生产与 Studio 必须分开。

---

## 0. 上线前须知


| 已具备                                          | 已知限制（可后续迭代）                              |
| -------------------------------------------- | ---------------------------------------- |
| 轮询 GitCode 镜像仓 open MR，读 CI 结果评论 + `ci-`* 标签 | 默认 JSON 状态文件，**仅支持 replicas: 1**         |
| 校验 `head_sha` 后回写 GitHub PR 评论 + 标签          | Pod 无 PVC 时，重建会丢去重 / pending 队列          |
| `/health` 探针（8081）                           | 轮询间隔默认 60s，CI 结果有最多约 1 轮延迟               |
| 回写成功后可清理镜像 MR/分支                             | GitHub Token 需有 PR 评论、标签、可选 Check Run 权限 |


**前置条件**：Bot 1 已在运行，GitCode 镜像仓里存在带 `bot1-mirror-meta` 的 open MR，且 CodeArts 通过 `check.py` 在 MR 下写入 CI 结果评论并打 `ci-`* 标签。

上线前建议：GitHub PAT 能读写目标仓 PR；GitCode Token 能读 MR/标签/评论、关 MR、删分支。

---



## 1. 架构：单 Pod serve + 持久卷

```text
GitCode / GitHub webhooks
        │  Ingress（生产路径 ≠ studio 路径）
        ▼
K8s namespace: prow
  ├── Deployment bot2-ci-writeback   command=serve  replicas: 1
  │     └── Pod :8081  /health + /gitcode/webhook + /github/webhook
  ├── PVC bot2-data  → /data/bot2  (去重 + pending + 评论映射)
  ├── Secret bot2-webhook（与 studio 共用）、gitcode-token、github-app / PAT
  └── ConfigMap config (prow-config), bot2-env
        │
        ▼
GitHub 源仓 PR  ← CI 回写 / 评论同步
```

- **replicas 必须 1**：去重与 pending 队列在本地 JSON，多 Pod 会重复回写。
- **需要 Ingress**：平台 webhook URL 指向本 Service；Secret 值可与 studio 相同，**路径不能撞车**。
- 与 Bot 1 **共用** Token / App 与 `prow-config`，**独立** PVC `bot2-data`。

---



## 2. 服务器与工具准备（Ubuntu）

在**能执行 kubectl 的机器**上：

```bash
sudo apt-get update
sudo apt-get install -y docker.io git curl

kubectl version --client
docker version
kubectl get nodes
```

---



## 3. 把代码弄到服务器（不用 git merge）

在**开发机**打包 monorepo（Bot 2 依赖 `shared/` + `GitCode-API/` + `bot2/`）：

```bash
cd /path/to/github-gitcode-pr
tar czf github-gitcode-pr-bot2.tgz \
  --exclude='bot2/data' \
  --exclude='**/__pycache__' \
  --exclude='**/.pytest_cache' \
  --exclude='GitCode-API/.git' \
  shared GitCode-API bot2
scp github-gitcode-pr-bot2.tgz root@111.119.247.215:/opt/
```

若 Bot 1 已在同一目录，可直接 rsync / 覆盖 `bot2/` 子目录，无需重复传 `shared` 与 `GitCode-API`。

在**服务器**上：

```bash
sudo mkdir -p /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot2.tgz -C /opt/github-gitcode-pr-src
cd /opt/github-gitcode-pr-src
```

---



## 4. 准备凭据（与 Bot 0 / Bot 1 相同）

若已按 Bot 0 / Bot 1 文档建好 `/opt/prowx-secrets`，**Bot 2 无需新增 Secret 文件**：


| 文件              | Bot 2 用途                              |
| --------------- | ------------------------------------- |
| `github-token`  | 读 GitHub PR head_sha、写评论/标签/Check Run |
| `gitcode-token` | 扫镜像 MR、读评论、关 MR、删分支                   |


```bash
sudo chmod 600 /opt/prowx-secrets/*
```

---



## 5. 生产配置 bot2.env

```bash
sudo mkdir -p /opt/prowx-deploy
sudo cp /opt/github-gitcode-pr-src/bot2/bot2.env.example /opt/prowx-deploy/bot2.env
sudo nano /opt/prowx-deploy/bot2.env
```

必改项示例：

```bash
# 与 Bot 1 相同的镜像仓（或靠 prow-config 解析）
GITCODE_OWNER=your-gitcode-org
GITCODE_REPO=your-ci-mirror-repo
PROW_CONFIG=/config/config.yaml

BOT2_DATA_DIR=/data/bot2
BOT2_POLL_INTERVAL_SECONDS=60
BOT2_ENABLE_CLEANUP=true
BOT2_ENABLE_CHECK_RUN=false
```

**不要**在 `bot2.env` 里写明文 token（Pod 内用挂载文件，见第 7 节）。

---



## 6. 构建镜像并导入集群

构建上下文为 **仓库根目录**（不是 `bot2/` 子目录）：

```bash
cd /opt/github-gitcode-pr-src
export BUILD_ID="$(date +%Y%m%d-%H%M%S)"
docker build --no-cache -f bot2/Dockerfile \
  --build-arg BOT2_BUILD_ID="${BUILD_ID}" \
  -t "bot2-ci-writeback:${BUILD_ID}" .
export BOT2_IMAGE="bot2-ci-writeback:${BUILD_ID}"
# 或：bash bot2/scripts/build-image.sh
```



### 6a. 单节点 / k3s（镜像只在本地）

```bash
docker save bot2-ci-writeback:${BUILD_ID} | sudo k3s ctr images import -
export BOT2_IMAGE="bot2-ci-writeback:${BUILD_ID}"
```



### 6b. 多节点集群（推送到仓库）

```bash
export REGISTRY="docker.io/YOUR_USER"
docker tag bot2-ci-writeback:${BUILD_ID} ${REGISTRY}/bot2-ci-writeback:${BUILD_ID}
docker push ${REGISTRY}/bot2-ci-writeback:${BUILD_ID}
export BOT2_IMAGE="${REGISTRY}/bot2-ci-writeback:${BUILD_ID}"
```

---



## 7. 安装 K8s 对象

若 Bot 0 / Bot 1 已部署，**跳过** 7.1–7.4 中已存在的资源，只补 Bot 2 部分。

```bash
cd /opt/github-gitcode-pr-src

# 7.1 命名空间（与 Bot 0 / Bot 1 共用 prow）
kubectl create namespace prow --dry-run=client -o yaml | kubectl apply -f -

# 7.2 Token Secret（若已存在可跳过）
kubectl -n prow create secret generic github-token \
  --from-file=token=/opt/prowx-secrets/github-token \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow create secret generic gitcode-token \
  --from-file=token=/opt/prowx-secrets/gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.3 prow-config ConfigMap（若已有 config 可跳过）
kubectl -n prow create configmap config \
  --from-file=prow-config.yaml=/opt/prowx-deploy/prow-config.yaml \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.4 非敏感环境变量
kubectl -n prow create configmap bot2-env \
  --from-env-file=/opt/prowx-deploy/bot2.env \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.5 Bot 2 Deployment + PVC + Service
sed "s|REPLACE_ME_IMAGE|${BOT2_IMAGE}|g" bot2/deploy/bot2-deploy.yaml | kubectl apply -f -
```

---



## 8. 生产 Bot 2 上线（对齐 Studio：serve + Ingress + 共用 Secret）

与 Studio 能力一致：`command=serve`、GitHub App、双向评论同步、共用 `bot2-webhook`。  
**差异只有：** Deployment / PVC / ConfigMap / Ingress **主机或路径** 不同；`BOT_MIRROR_MAP` 不得与 studio 重叠。

### 8A. env（ConfigMap）

编辑 `/opt/prowx-deploy/bot2.env`（模板：`bot2/bot2.env.example`）：

```bash
# 生产仓示例（不要写 test-sync；那是 studio）
BOT_MIRROR_MAP=openJiuwen-ai/agent-core:openJiuwen/agent-core
BOT2_ENABLE_GITHUB_COMMENT_SYNC=true
BOT2_RECONCILE_INTERVAL_SECONDS=900
BOT2_COMMENT_SYNC_MODE=blacklist
BOT2_ENABLE_CLEANUP=true
BOT2_LISTEN_PORT=8081
```

**不要**把 webhook secret 写进 env。

```bash
kubectl -n prow create configmap bot2-env \
  --from-env-file=/opt/prowx-deploy/bot2.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 8B. GitHub App + Token（与 Studio 共用）

若 Studio 已创建 Secret `bot2-studio-github-app` / `bot2-gitcode-token`，生产 **直接复用**，无需再建。  
若尚未创建，按 §11.1 A.1 建 App Secret，并：

```bash
kubectl -n prow create secret generic bot2-gitcode-token \
  --from-file=token=/opt/prowx-secrets/gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -
# PAT 兜底（有 App 时可省略）：
# kubectl -n prow create secret generic bot2-github-token \
#   --from-file=token=/opt/prowx-secrets/github-token \
#   --dry-run=client -o yaml | kubectl apply -f -
```

### 8C. Webhook Secret（与 Studio **共用**）

```bash
kubectl -n prow create secret generic bot2-webhook \
  --from-literal=gitcode="$(tr -d '[:space:]' < /opt/prowx-secrets/gitcode-webhook-secret)" \
  --from-literal=github="$(tr -d '[:space:]' < /opt/prowx-secrets/github-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 8D. 构建镜像并 apply Deployment

```bash
cd /opt/github-gitcode-pr-src   # 或你的生产源码目录
export BUILD_ID="v2-$(date +%Y%m%d-%H%M%S)"
bash bot2/scripts/build-image.sh
export BOT2_IMAGE="bot2-ci-writeback:${BUILD_ID}"
docker save "${BOT2_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT2_IMAGE}|g" \
  bot2/deploy/bot2-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot2-ci-writeback

kubectl -n prow logs deployment/bot2-ci-writeback --tail=40
# 期望：webhook server listening … / reconcile loop started
# 期望：github auth=app app_id=...
```

探针：

```bash
kubectl -n prow exec deploy/bot2-ci-writeback -- \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8081/health').read().decode())"
```

### 8E. Ingress（与 Studio **分开**；二选一）

**推荐：独立主机名**（与 `bot2-studio.${IP}.nip.io` 对称）

```bash
export PUBLIC_IP=111.119.247.215   # 换成公网 IP
export NIPIO_HOST="bot2.${PUBLIC_IP}.nip.io"
export INGRESS_CLASS=traefik
export CLUSTER_ISSUER=letsencrypt-prod

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot2/deploy/nipio/ingress-bot2.yaml | kubectl apply -f -

# GitCode: https://bot2.${PUBLIC_IP}.nip.io/gitcode/webhook
# GitHub:  https://bot2.${PUBLIC_IP}.nip.io/github/webhook
curl -sS "https://${NIPIO_HOST}/health"
```

**备选：与 Bot 1 共用** `${PUBLIC_IP}.nip.io`（path `/bot2/...`；勿占 `/bot2-studio/...`）

```bash
export NIPIO_HOST="${PUBLIC_IP}.nip.io"
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot2/deploy/nipio/ingress-bot2-shared-path.yaml | kubectl apply -f -

# GitCode: https://${NIPIO_HOST}/bot2/gitcode/webhook
# GitHub:  https://${NIPIO_HOST}/bot2/github/webhook
```

| | 生产 | Studio |
| --- | --- | --- |
| 推荐 Host | `bot2.${IP}.nip.io` | `bot2-studio.${IP}.nip.io` |
| 共用 Host 时 path | `/bot2/...` | `/bot2-studio/...` |
| Secret | 同一 `bot2-webhook` | 同一 `bot2-webhook` |

### 8F. 平台侧 webhook（只绑**生产仓**）

Secret 值与 Studio 相同（文件内容），**URL 用上面生产 Ingress**。

**GitCode**（生产镜像仓，如 `openJiuwen/agent-core`）：

| 项 | 值 |
| --- | --- |
| URL | `https://bot2.<IP>.nip.io/gitcode/webhook`（或 shared `/bot2/gitcode/webhook`） |
| Secret | `cat /opt/prowx-secrets/gitcode-webhook-secret` |
| 事件 | 评论 / Note（与 studio 一致，能触发评论变更即可） |

**GitHub**（生产源仓，如 `openJiuwen-ai/agent-core`）：

| 项 | 值 |
| --- | --- |
| URL | `https://bot2.<IP>.nip.io/github/webhook`（或 shared `/bot2/github/webhook`） |
| Secret | `cat /opt/prowx-secrets/github-webhook-secret` |
| Content type | `application/json` |
| 事件 | **Issue comments**、**Pull request review comments**、**Pull request reviews**（submitted） |

测试仓 webhook **继续指向 studio**，不要改成生产 URL。

### 8G. 冒烟

```bash
kubectl -n prow logs -f deployment/bot2-ci-writeback | grep -E 'webhook|writeback|sync|audit'
```

在生产 GitHub PR / GitCode MR 互留人类评论，确认双向同步；或等 CodeArts 终态标签后确认 CI 回写。

---



## 9. 与 Bot 1 的协作关系


| 步骤              | Bot 1                                   | Bot 2                               |
| --------------- | --------------------------------------- | ----------------------------------- |
| GitHub PR 打开/更新 | 同步 head 到 GitCode，建镜像 MR，触发 CI          | —                                   |
| CodeArts 跑完     | `check.py` 在镜像 MR 写 CI 结果评论 + `ci-`* 标签 | 轮询识别并原样回写 GitHub                    |
| 回写 GitHub       | —                                       | 校验 head_sha → 评论 + 标签               |
| 清理              | PR closed 时清理                           | 回写成功后可关镜像 MR（`BOT2_ENABLE_CLEANUP`） |


Bot 2 **不读** Bot 1 的 `bot1-state.json`，只解析镜像 MR 描述里的元数据块。

---



## 10. 验证 Bot 2 已运行

```bash
kubectl -n prow get pods -l app=bot2-ci-writeback -w
# 期望：1/1 Running

kubectl -n prow logs deployment/bot2-ci-writeback --tail=50
# 期望：
# [bot2] webhook server listening …
# [bot2] reconcile loop started …
```

触发一次 Bot 1 同步并让 CodeArts 产出 `ci-successful` 或 `ci-failed` 后，观察：

```bash
kubectl -n prow logs -f deployment/bot2-ci-writeback | grep -E 'audit|writeback|stale'
```

期望审计 JSON 含：

- `writeback_ok: true`
- `stale: false`
- `github_repo` / `github_pr` / `head_sha` 与 GitHub PR 一致

在 GitHub PR 上应出现 `<!-- bot2-ci-writeback -->` 评论及 `ci-successful` / `ci-failed` 标签。

单次手动扫描（调试）：

```bash
kubectl -n prow exec deploy/bot2-ci-writeback -- \
  python -m bot2_ci_writeback once
```

---



## 11. 更新版本

```bash
# 开发机重新打包 bot2（或整仓）
tar czf github-gitcode-pr-bot2.tgz shared GitCode-API bot2
scp github-gitcode-pr-bot2.tgz root@111.119.247.215:/opt/

# --- 生产 ---
cd /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot2.tgz -C /opt/github-gitcode-pr-src
export BUILD_ID="v2-$(date +%Y%m%d-%H%M%S)"
bash bot2/scripts/build-image.sh
export BOT2_IMAGE="bot2-ci-writeback:${BUILD_ID}"
docker save "${BOT2_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT2_IMAGE}|g" bot2/deploy/bot2-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot2-ci-writeback

# --- Studio（若需要一并升级）---
cd /opt/github-gitcode-pr-src-bot2-studio
sudo tar xzf /opt/github-gitcode-pr-bot2.tgz -C /opt/github-gitcode-pr-src-bot2-studio
export BUILD_ID="v2-$(date +%Y%m%d-%H%M%S)"
bash bot2/scripts/build-image-studio.sh
export BOT2_IMAGE="bot2-ci-writeback-studio:${BUILD_ID}"
docker save "${BOT2_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT2_IMAGE}|g" \
  bot2/deploy/bot2-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot2-ci-writeback-studio
```

只改配置时：

```bash
kubectl -n prow create configmap bot2-env \
  --from-env-file=/opt/prowx-deploy/bot2.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot2-ci-writeback

kubectl -n prow create configmap bot2-studio-env \
  --from-env-file=/opt/prowx-deploy/bot2-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot2-ci-writeback-studio
```

**去重 / pending / 评论映射**在 PVC `/data/bot2`（studio：`/data/bot2-studio`）中，滚动升级不丢（勿删 PVC）。

---



## 11.1 Studio / 测试仓第二实例（可选）

与 Bot 0 studio 同模式：单独 Deployment / PVC / ConfigMap，**复用** `bot2-github-token` / `bot2-gitcode-token`，用窄的 `BOT_MIRROR_MAP` 只盯测试仓。生产 bot2 与 studio **不得**映射同一仓，否则会重复写回。

Studio 默认跑 `serve`（Ingress 收双向 webhook + 低频 reconcile），用于测 GitHub↔GitCode 评论同步。


| 资源             | 生产                         | Studio                                           |
| -------------- | -------------------------- | ------------------------------------------------ |
| Deployment     | `bot2-ci-writeback`        | `bot2-ci-writeback-studio`                       |
| Ingress Host（推荐） | `bot2.${IP}.nip.io` | `bot2-studio.${IP}.nip.io` |
| Ingress path（共用 Host） | `/bot2/...` | `/bot2-studio/...` |
| CMD            | `serve`（deploy YAML）                  | `serve`（deploy YAML）                          |
| PVC            | `bot2-data` → `/data/bot2` | `bot2-studio-data` → `/data/bot2-studio`         |
| ConfigMap      | `bot2-env` ← `bot2.env`    | `bot2-studio-env` ← `bot2-studio.env`            |
| Webhook Secret | **共用** `bot2-webhook`（keys: `gitcode`, `github`） | 同左 |
| 健康检查端口         | 8081                       | 8084                                             |
| Token / App    | `bot2-gitcode-token` + `bot2-studio-github-app` | **复用同一套**                                        |




### A. env（ConfigMap）

编辑 `/opt/prowx-deploy/bot2-studio.env`（模板：`bot2/bot2-studio.env.example`）：

```bash
BOT_MIRROR_MAP=openJiuwen-ai/test-sync:openJiuwen/test-sync
BOT2_ENABLE_GITHUB_COMMENT_SYNC=true
BOT2_RECONCILE_INTERVAL_SECONDS=900
BOT2_COMMENT_SYNC_MODE=blacklist
BOT2_ENABLE_CLEANUP=true
BOT2_LISTEN_PORT=8084
```

**不要**把 webhook secret 写进 env（会进明文 ConfigMap）。

```bash
# 生产 bot2.env 先去掉测试仓，再：
kubectl -n prow create configmap bot2-env \
  --from-env-file=/opt/prowx-deploy/bot2.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot2-ci-writeback

kubectl -n prow create configmap bot2-studio-env \
  --from-env-file=/opt/prowx-deploy/bot2-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### A.1 GitHub App（Studio 推荐，替代 PAT）

设了 `GITHUB_APP_ID` + PEM 后优先生效，可不再依赖 `bot2-github-token`。

**App 权限建议：** Issues + Pull requests = Read&Write；Metadata = Read。安装到测试 org（如 `openJiuwen-ai`）。

**Installation ID：** GitHub → App → Install App → 点 org，浏览器 URL 中 `.../installations/<数字>` 即为 ID。

在 server 上放好 PEM（勿提交 git）。推荐与 Bot3 共用文件名：

```bash
sudo mkdir -p /opt/prowx-secrets
sudo cp /path/to/openjiuwen-ai-bot.pem /opt/prowx-secrets/openjiuwen-ai-bot.pem
sudo chmod 600 /opt/prowx-secrets/openjiuwen-ai-bot.pem
echo -n 'YOUR_APP_ID' | sudo tee /opt/prowx-secrets/bot2-studio-github-app-id
echo -n 'YOUR_INSTALLATION_ID' | sudo tee /opt/prowx-secrets/bot2-studio-github-app-installation-id
```

```bash
kubectl -n prow create secret generic bot2-studio-github-app \
  --from-literal=app-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot2-studio-github-app-id)" \
  --from-literal=installation-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot2-studio-github-app-installation-id)" \
  --from-literal=account=openJiuwen-ai \
  --from-file=private-key.pem=/opt/prowx-secrets/openjiuwen-ai-bot.pem \
  --dry-run=client -o yaml | kubectl apply -f -
```

`installation-id` 与 `account` 二选一即可。重建 studio 镜像并 apply `bot2-deploy-studio.yaml` 后，日志应出现 `github auth=app app_id=...`。  
同一 Secret 也会被 **Bot3**（`bot3-issue-sync`）挂载，无需再复制一份 PEM。

### B. Webhook Secret（生产与 Studio **共用**）

源文件（你已放好即可，勿提交 git）：

- `/opt/prowx-secrets/gitcode-webhook-secret`
- `/opt/prowx-secrets/github-webhook-secret`

```bash
kubectl -n prow create secret generic bot2-webhook \
  --from-literal=gitcode="$(tr -d '[:space:]' < /opt/prowx-secrets/gitcode-webhook-secret)" \
  --from-literal=github="$(tr -d '[:space:]' < /opt/prowx-secrets/github-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -
```

`bot2-deploy.yaml` 与 `bot2-deploy-studio.yaml` 都从 Secret `bot2-webhook` 读 `GITCODE_WEBHOOK_SECRET` / `GITHUB_WEBHOOK_SECRET`。

若以前建过 `bot2-studio-webhook`，可迁移后删掉旧 Secret（可选）：

```bash
kubectl -n prow delete secret bot2-studio-webhook --ignore-not-found
```

**注意：** Secret **值**可以共用，但 GitHub/GitCode 上的 webhook **URL 不能指向同一 Ingress 路径**——测试仓 → studio Ingress，生产仓 → 生产 bot2 Ingress，否则两边抢事件。



### C. 构建并 apply Deployment（已固定 `command: serve`）

```bash
cd /opt/github-gitcode-pr-src-bot2-studio
export BUILD_ID="v2-$(date +%Y%m%d-%H%M%S)"
bash bot2/scripts/build-image-studio.sh
export BOT2_IMAGE="bot2-ci-writeback-studio:${BUILD_ID}"
docker save "${BOT2_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT2_IMAGE}|g" \
  bot2/deploy/bot2-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot2-ci-writeback-studio
# 日志应有：webhook server listening … / reconcile loop started
```



### D. Ingress（二选一）

**推荐：独立主机名**

```bash
export PUBLIC_IP=111.119.247.215   # 换成公网 IP
export NIPIO_HOST="bot2-studio.${PUBLIC_IP}.nip.io"
export INGRESS_CLASS=traefik
export CLUSTER_ISSUER=letsencrypt-prod

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot2/deploy/nipio/ingress-bot2-studio.yaml | kubectl apply -f -

# GitCode: https://${NIPIO_HOST}/gitcode/webhook
# GitHub:  https://${NIPIO_HOST}/github/webhook
curl -sS "https://${NIPIO_HOST}/health"
```

**备选：与 Bot 1 共用** `${PUBLIC_IP}.nip.io`（path `/bot2-studio/...`）

```bash
export NIPIO_HOST="${PUBLIC_IP}.nip.io"
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot2/deploy/nipio/ingress-bot2-studio-shared-path.yaml | kubectl apply -f -

# GitCode: https://${NIPIO_HOST}/bot2-studio/gitcode/webhook
# GitHub:  https://${NIPIO_HOST}/bot2-studio/github/webhook
```



### E. 平台侧 webhook（只绑测试仓）

**GitCode**（例 `openJiuwen/test-sync`）：URL = 上面的 `/gitcode/webhook`；Secret = Secret `gitcode` 值；触发评论/Note 类事件。

**GitHub**（例 `openJiuwen-ai/test-sync`）：URL = `/github/webhook`；Secret = Secret `github` 值；事件勾选 **Issue comments** + **Pull request review comments**。

### F. 冒烟

在测试 GitHub PR / GitCode MR 互留人类评论，确认双向出现同步 marker；或看 studio 日志。

---



## 12. 与 Bot 0 / Bot 1 的关系


| 项目                    | Bot 0                   | Bot 1                  | Bot 2           |
| --------------------- | ----------------------- | ---------------------- | --------------- |
| 命名空间                  | `prow`                  | `prow`                 | `prow`          |
| replicas              | **必须 1**                | **必须 1**               | **必须 1**        |
| github/gitcode Secret | 需要                      | **复用**                 | **复用**          |
| prow-config           | 可选                      | 可选                     | 可选              |
| 对外 Ingress            | **必须**（GitCode Webhook） | **必须**（GitHub Webhook） | **必须**（与 studio 分路径） |
| 持久化                   | PVC `bot0-data`         | PVC `bot1-data`        | PVC `bot2-data` |


三者可同时运行，互不影响。

---



## 13. 上线检查清单

- [ ] `bot2-ci-writeback` Pod `1/1 Running`，`/health` 探针通过
- [ ] PVC `bot2-data` 已绑定；Secret `bot2-webhook` 已创建
- [ ] Ingress `bot2-webhook`（或 shared）已 apply；`curl https://bot2.<IP>.nip.io/health` 正常
- [ ] 日志可见 `webhook server listening` / `reconcile loop started` / `github auth=app`
- [ ] 生产仓 GitHub/GitCode webhook URL 指向**生产** Ingress（非 studio）
- [ ] `BOT_MIRROR_MAP` 与 studio **无重叠**
- [ ] Bot 1 已创建镜像 MR 且 CodeArts 产出终态 `ci-successful` / `ci-failed`
- [ ] GitHub PR 出现 Bot 2 回写评论与标签；评论双向同步可用
- [ ] 审计日志 `writeback_ok: true`；过期 push 时 `stale: true` 仍写回评论并 `cleaned_up: true`
- [ ] （可选）`BOT2_ENABLE_CLEANUP=true` 时镜像 MR 已关闭

---



## 14. 常见问题


| 现象                                         | 处理                                                                   |
| ------------------------------------------ | -------------------------------------------------------------------- |
| CrashLoop `ValueError: token`              | Secret 未挂载或 `GITHUB_TOKEN_FILE` 路径错误                                 |
| CrashLoop `GITCODE_OWNER and GITCODE_REPO` | 在 `bot2-env` 写明镜像仓，或挂载可用 `prow-config`                               |
| 一直 `no_ci_comment`                         | CodeArts 尚未在 GitCode MR 写入 CI 结果评论（见 `check.py`）                     |
| 一直 `no_ci_status`                          | 有 CI 评论但尚未打 `ci-successful` / `ci-failed` 标签                         |
| `stale: true` + `writeback_ok: true`       | 正常：GitHub PR 已前进，旧 commit 的 CI 结果仍写回（不改 `ci-running`），GitCode MR 会关闭 |
| `duplicate: true`                          | 正常：同一 head_sha + 状态已回写过                                              |
| `writeback failed` + pending               | GitHub API 限流/权限；看 pending 下次轮询重试                                    |
| GitHub 无评论但日志 writeback ok                 | Token 权限不足写评论；检查 PAT scope                                           |
| 重复回写 GitHub                                | 是否误设 `replicas > 1`；或 PVC 未挂载                                        |
| ImagePullBackOff                           | 多节点未 push 镜像到仓库                                                      |


---



## 15. 不用 K8s 时（单机 systemd，可选）

```bash
cd /opt/github-gitcode-pr-src
pip install -e GitCode-API -e bot2
export PYTHONPATH=/opt/github-gitcode-pr-src
export ENV_FILE=/opt/prowx-deploy/bot2.env
export BOT2_DATA_DIR=/var/lib/bot2
python -m bot2_ci_writeback poll
```

生产更推荐 K8s + PVC + 探针，与 Bot 1 运维方式一致。