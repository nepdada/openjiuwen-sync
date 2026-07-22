# Ubuntu 远程 K8s 部署 Bot 3（GitCode Issue → GitHub Issue 同步）

面向：**已有 Kubernetes**（与 Bot 0 / Bot 1 / Bot 2 同一套集群）、**不想在服务器上 git merge**，用 **拷贝目录 + 构建镜像** 上线 Bot 3 Webhook 服务。

Bot 3 **默认** `serve` **模式**，**必须** 公网 HTTPS 供 GitCode 与 GitHub 投递 Issue / Issue Comment webhook。GitHub 侧使用 **GitHub App installation token**（与 Bot 2 Studio 同类），**不用 PAT**。与其他 Bot 共用 `prow` 命名空间与可选的 `prow-config` ConfigMap。

---

## 0. 上线前须知


| 已具备                                            | 已知限制（可后续迭代）                                           |
| ---------------------------------------------- | ----------------------------------------------------- |
| 监听 GitCode / GitHub Issue、Comment webhook，双向镜像 | **必须** 公网 HTTPS；无域名可用 §8a `IP.nip.io` + Let's Encrypt |
| GitHub App Issues 读写 + Metadata 读              | 默认 JSON 状态文件，**仅支持 replicas: 1**                      |
| 幂等映射 + 隐藏 metadata 恢复                          | `once` / `poll` 协调模式尚未实现（CLI 仅 TODO）                  |
| `/healthz` 探针（默认 8085）                         | 标签/经办人/里程碑不同步；反向关闭/重开默认关闭                             |
| 与 Bot 0/1/2 相同的 `BOT_MIRROR_MAP`（反向唯一解析）       | 同一 GitCode 仓映射到多个 GitHub 仓时会跳过并打 `ambiguous` 日志       |


**前置条件**：

- `BOT_MIRROR_MAP` 已配置（与 Bot 0 / Bot 1 / Bot 2 一致；Bot 3 做 **GitCode → GitHub** 反向唯一查找）
- GitHub App 已安装到目标 org，权限至少：**Issues** Read&Write、**Metadata** Read
- GitCode 项目已配置 Issue / Note（评论）类 webhook，Secret 与 K8s `bot0-webhook` / 文件 `gitcode-webhook-secret` 一致
- 若启用 GitHub → GitCode 同步：准备 GitCode API token（`bot3-gitcode-token`）；GitHub webhook HMAC **复用 Bot1** 的 `/opt/prowx-secrets/github-webhook-secret` / Secret `bot1-webhook`（见 §4、§7.4、§8d）

上线前建议：用测试仓验证「开 Issue → GitHub 出现镜像 Issue，且带 `bot3-issue-sync-meta`」。

---



## 1. 架构：单 Pod Webhook + 持久卷

```text
GitCode (Issue / Comment Webhook)
        │ HTTPS
        ▼
Ingress / NodePort / LB
        │
K8s namespace: prow
  ├── Deployment bot3-issue-sync   replicas: 1  （不要扩多副本）
  │     └── Pod :8085  /gitcode/webhook  /healthz
  ├── PVC bot3-data  → /data/bot3  (issue/comment 映射 JSON)
  ├── Secret bot2-studio-github-app (共用 Bot2), bot0-webhook (共用 Bot0)
  └── ConfigMap config (prow-config 可选), bot3-env
        │
        ▼
GitHub 目标仓 Issues / Comments  ← App installation token
```

- **replicas 必须 1**：映射状态为本地 JSON，多 Pod 会重复建 Issue / 评论。
- **需要 Ingress**：生产默认 `CMD serve`。
- 与其他 Bot **共用** `prow`；**独立** PVC `bot3-data`；**GitHub App 与 Bot2 共用** `bot2-studio-github-app`（PEM：`openjiuwen-ai-bot.pem`）；**Webhook Secret 与 Bot0 共用** `bot0-webhook`（文件：`gitcode-webhook-secret`）。
- 若与 Bot 0 共用同一 nip.io 主机，**不要**占用 Bot 0 的 `/gitcode/webhook`，请用独立主机名（§8a）或路径 `/bot3/gitcode/webhook`（§8b）。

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

在**开发机**打包 monorepo（Bot 3 依赖 `shared/` + `GitCode-API/` + `bot3/`）：

```bash
cd /path/to/github-gitcode-pr
tar czf github-gitcode-pr-bot3.tgz \
  --exclude='bot3/data' \
  --exclude='**/__pycache__' \
  --exclude='**/.pytest_cache' \
  --exclude='**/.venv' \
  --exclude='GitCode-API/.git' \
  shared GitCode-API bot3
scp github-gitcode-pr-bot3.tgz root@111.119.247.215:/opt/
```

若 Bot 0 / Bot 1 / Bot 2 已在同一目录，可直接 rsync / 覆盖 `bot3/`，无需重复传 `shared` 与 `GitCode-API`。

在**服务器**上：

```bash
sudo mkdir -p /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot3.tgz -C /opt/github-gitcode-pr-src
cd /opt/github-gitcode-pr-src
```

---



## 4. 准备凭据

Bot 3 **不使用** GitHub PAT。GitHub App **与 Bot 2 共用**同一套凭据（PEM 文件名 `openjiuwen-ai-bot.pem`，K8s Secret `bot2-studio-github-app`）。**不要**再单独准备 `bot3-github-app.pem`。


| 文件 / Secret                                                           | Bot 3 用途                                                                   |
| --------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| `/opt/prowx-secrets/openjiuwen-ai-bot.pem` + App ID / Installation ID | Issues API（与 Bot2 Studio 同一 App）                                           |
| K8s Secret `bot2-studio-github-app`                                   | Deployment 挂载的 App 凭据（**复用 Bot2**）                                         |
| `/opt/prowx-secrets/gitcode-webhook-secret`                           | GitCode Webhook shared token（**复用 Bot0 文件**）                               |
| K8s Secret `bot0-webhook`                                             | Deployment 注入 `BOT3_WEBHOOK_SECRET`（**复用 Bot0**）                           |
| `/opt/prowx-secrets/github-webhook-secret`                            | GitHub Webhook HMAC（**复用 Bot1 文件**；不可与 GitCode token / GitCode webhook 混用） |
| K8s Secret `bot1-webhook`                                             | Deployment 注入 `BOT3_GITHUB_WEBHOOK_SECRET`（**复用 Bot1**）                    |
| `/opt/prowx-secrets/bot3-gitcode-token`                               | GitHub → GitCode 反向同步的 GitCode API token                                   |
| K8s Secret `bot3-gitcode-token`                                       | Deployment 挂载为 `GITCODE_TOKEN_FILE=/secrets/gitcode-token/token`           |


```bash
sudo mkdir -p /opt/prowx-secrets

# GitHub App PEM — 与 Bot2 共用，不要复制成 bot3-*.pem
# 若服务器上已有 openjiuwen-ai-bot.pem，跳过 cp：
# sudo cp /path/to/openjiuwen-ai-bot.pem /opt/prowx-secrets/openjiuwen-ai-bot.pem
sudo chmod 600 /opt/prowx-secrets/openjiuwen-ai-bot.pem

# App ID / Installation ID（与 Bot2 Studio 相同即可）
echo -n 'YOUR_APP_ID' | sudo tee /opt/prowx-secrets/bot2-studio-github-app-id
echo -n 'YOUR_INSTALLATION_ID' | sudo tee /opt/prowx-secrets/bot2-studio-github-app-installation-id
# 或不用 installation-id，改写 org 登录名：
# echo -n 'openJiuwen-ai' | sudo tee /opt/prowx-secrets/bot2-studio-github-app-account

# Webhook shared token — 与 Bot0 共用，不要新建 bot3-*-webhook-secret
# 若已有 /opt/prowx-secrets/gitcode-webhook-secret，跳过：
# openssl rand -hex 24 | sudo tee /opt/prowx-secrets/gitcode-webhook-secret
sudo chmod 600 /opt/prowx-secrets/gitcode-webhook-secret

sudo chmod 600 /opt/prowx-secrets/openjiuwen-ai-bot.pem \
  /opt/prowx-secrets/bot2-studio-github-app-* \
  /opt/prowx-secrets/gitcode-webhook-secret
```

**App 权限建议：** Issues = Read&Write；Metadata = Read（Bot2 若已装好同一 App，通常已具备）。安装到目标 GitHub org。

**Installation ID：** GitHub → App → Install App → 点 org，浏览器 URL 中 `.../installations/<数字>`。

启用 GitHub → GitCode 反向同步时，将具有目标 GitCode 项目 API 权限的 token 写入独立文件：

```bash
sudo install -m 600 /dev/null /opt/prowx-secrets/bot3-gitcode-token
sudo nano /opt/prowx-secrets/bot3-gitcode-token
```

若 Bot2 Studio 的 Secret `bot2-studio-github-app` **已经存在**，§7.2 可直接跳过。  
若 Bot0 的 Secret `bot0-webhook` **已经存在**，§7.3 可直接跳过。

---



## 5. 生产配置 bot3.env

```bash
sudo mkdir -p /opt/prowx-deploy
sudo cp /opt/github-gitcode-pr-src/bot3/bot3.env.example /opt/prowx-deploy/bot3.env
sudo nano /opt/prowx-deploy/bot3.env
```

必改项示例：

```bash
# 与 Bot 0 / Bot 1 / Bot 2 相同格式（Bot 3 反向唯一解析）
BOT_MIRROR_MAP=openJiuwen-ai/test-sync:openJiuwen/test-sync openJiuwen-ai/agent-core:openJiuwen/agent-core

BOT3_DATA_DIR=/data/bot3
BOT3_HOST=0.0.0.0
BOT3_PORT=8085
BOT3_ENABLE_REOPEN_SYNC=true
# 默认 false；true 时将 GitHub Issue 的关闭/重开同步到 GitCode
BOT3_ENABLE_REVERSE_STATE_SYNC=false
BOT3_API_RETRY_ATTEMPTS=3
BOT3_API_TIMEOUT_SECONDS=60

# 反向同步回环抑制（GitHub → GitCode）——启用反向同步时强烈建议设置：
# 本 bot 通过 GitHub App 写回时的登录名（形如 my-app[bot]）；设置后反向处理
# 跳过该 actor 的事件，避免把 bot 自己的写入当成人类改动再镜像回去。
BOT3_GITHUB_APP_BOT_LOGIN=
# 额外忽略的 GitHub 登录名（逗号分隔），例如其它自动化机器人。
BOT3_IGNORE_GITHUB_ACTORS=

# 可选：从 prow-config 解析 org/repo
PROW_CONFIG=/config/config.yaml
```

**不要**在 `bot3.env` 里写明文 App PEM、token 或 webhook secret（会进明文 ConfigMap）。  
GitCode Webhook Secret 复用 Bot0 的 Secret `bot0-webhook`（文件：`gitcode-webhook-secret`，§7.3）。  
GitHub Webhook Secret 复用 Bot1 的 Secret `bot1-webhook`（文件：`/opt/prowx-secrets/github-webhook-secret`）；Deployment 注入为 `BOT3_GITHUB_WEBHOOK_SECRET`，**不要**写入 `bot3.env`，也**不要**另建 bot3 专用 GitHub webhook secret。  
GitHub App 凭据复用 Bot2 的 Secret `bot2-studio-github-app`（PEM：`openjiuwen-ai-bot.pem`，§7.2）。  
反向同步需要 `GITCODE_TOKEN_FILE=/secrets/gitcode-token/token`（由 §7.4 的 Secret 挂载）。启用反向同步（`GITCODE_TOKEN` 存在）却未注入 `BOT3_GITHUB_WEBHOOK_SECRET` 时，`/github/webhook` 会接受未经验证的请求并执行 GitCode 写入，启动日志会打印 WARNING——生产 / studio 必须确保 `bot1-webhook` 已存在。

回环抑制额外依赖两个可选环境变量：`BOT3_GITHUB_APP_BOT_LOGIN`（本 bot 写回 GitHub 时的登录名，形如 `my-app[bot]`）与 `BOT3_IGNORE_GITHUB_ACTORS`（逗号分隔的其它需忽略登录名）。设置后反向处理会跳过这些 actor 触发的 issue/评论事件；留空时仅靠正文哈希兜底，bot 自身写回可能产生额外的一次冗余写入。

---



## 6. 构建镜像并导入集群

构建上下文为 **仓库根目录**（不是 `bot3/` 子目录）：

```bash
cd /opt/github-gitcode-pr-src
export BUILD_ID="$(date +%Y%m%d-%H%M%S)"
docker build --no-cache -f bot3/Dockerfile \
  --build-arg BOT3_BUILD_ID="${BUILD_ID}" \
  -t "bot3-issue-sync:${BUILD_ID}" .
export BOT3_IMAGE="bot3-issue-sync:${BUILD_ID}"
# 或：bash bot3/scripts/build-image.sh
```



### 6a. 单节点 / k3s（镜像只在本地）

```bash
docker save bot3-issue-sync:${BUILD_ID} | sudo k3s ctr images import -
export BOT3_IMAGE="bot3-issue-sync:${BUILD_ID}"
```



### 6b. 多节点集群（推送到仓库）

```bash
export REGISTRY="docker.io/YOUR_USER"
docker tag bot3-issue-sync:${BUILD_ID} ${REGISTRY}/bot3-issue-sync:${BUILD_ID}
docker push ${REGISTRY}/bot3-issue-sync:${BUILD_ID}
export BOT3_IMAGE="${REGISTRY}/bot3-issue-sync:${BUILD_ID}"
```

---



## 7. 安装 K8s 对象

若 Bot 0 / Bot 1 / Bot 2 已部署，**跳过** 已存在的 namespace / prow-config，只补 Bot 3 部分。

```bash
cd /opt/github-gitcode-pr-src

# 7.1 命名空间（共用 prow）
kubectl create namespace prow --dry-run=client -o yaml | kubectl apply -f -

# 7.2 GitHub App Secret — 与 Bot2 共用（PEM: openjiuwen-ai-bot.pem）
# 若 bot2-studio-github-app 已存在，可整段跳过。
kubectl -n prow create secret generic bot2-studio-github-app \
  --from-literal=app-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot2-studio-github-app-id)" \
  --from-literal=installation-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot2-studio-github-app-installation-id)" \
  --from-file=private-key.pem=/opt/prowx-secrets/openjiuwen-ai-bot.pem \
  --dry-run=client -o yaml | kubectl apply -f -
# 若用 account 代替 installation-id：
#   --from-literal=account="$(tr -d '[:space:]' < /opt/prowx-secrets/bot2-studio-github-app-account)"
#
# 若 Secret 已存在但 PEM 仍是旧文件名，可强制更新私钥：
# kubectl -n prow create secret generic bot2-studio-github-app \
#   --from-literal=app-id=... --from-literal=installation-id=... \
#   --from-file=private-key.pem=/opt/prowx-secrets/openjiuwen-ai-bot.pem \
#   --dry-run=client -o yaml | kubectl apply -f -

# 7.3 GitCode Webhook Secret — 与 Bot0 共用（文件: gitcode-webhook-secret）
# 若 bot0-webhook 已存在，可整段跳过。
kubectl -n prow create secret generic bot0-webhook \
  --from-literal=secret="$(tr -d '[:space:]' < /opt/prowx-secrets/gitcode-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.3b GitHub Webhook Secret — 与 Bot1 共用（文件: github-webhook-secret）
# 若 bot1-webhook 已存在，可整段跳过。不要新建 bot3-github-webhook。
kubectl -n prow create secret generic bot1-webhook \
  --from-literal=secret="$(tr -d '[:space:]' < /opt/prowx-secrets/github-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.4 GitCode API token — GitHub → GitCode 反向同步必需
kubectl -n prow create secret generic bot3-gitcode-token \
  --from-file=token=/opt/prowx-secrets/bot3-gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.5 prow-config ConfigMap（若已有 config 可跳过）
kubectl -n prow create configmap config \
  --from-file=config.yaml=/opt/prowx-deploy/prow-config.yaml \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.6 非敏感环境变量
kubectl -n prow create configmap bot3-env \
  --from-env-file=/opt/prowx-deploy/bot3.env \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.7 Bot 3 Deployment + PVC + Service
sed "s|REPLACE_ME_IMAGE|${BOT3_IMAGE}|g" bot3/deploy/bot3-deploy.yaml | kubectl apply -f -
```

---



## 8. 对外暴露（Ingress，必需）



### 8a. 推荐：独立主机名

避免与 Bot 0 的 `/gitcode/webhook` 冲突：

```bash
export PUBLIC_IP=111.119.247.215   # 换成公网 IP
export NIPIO_HOST="bot3.${PUBLIC_IP}.nip.io"
export INGRESS_CLASS=traefik       # 或 nginx
export CLUSTER_ISSUER=letsencrypt-prod

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot3/deploy/nipio/ingress-bot3.yaml | kubectl apply -f -

# GitCode Payload URL:
#   https://${NIPIO_HOST}/gitcode/webhook
curl -sS "https://${NIPIO_HOST}/healthz"
# 期望：{"ok": true, "service": "bot3-issue-sync"}
```



### 8b. 备选：与 Bot 1 共用 `${PUBLIC_IP}.nip.io`（path `/bot3/...`）

```bash
export NIPIO_HOST="${PUBLIC_IP}.nip.io"
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot3/deploy/nipio/ingress-bot3-shared-path.yaml | kubectl apply -f -

# GitCode: https://${NIPIO_HOST}/bot3/gitcode/webhook
# Health:  https://${NIPIO_HOST}/bot3/healthz
```



### 8c. GitCode 平台侧 webhook

在目标 GitCode 仓库（或 org）添加 Webhook：


| 项            | 值                                                         |
| ------------ | --------------------------------------------------------- |
| URL          | §8a 或 §8b 的 `/gitcode/webhook`                            |
| Secret Token | 与 `bot0-webhook` / `gitcode-webhook-secret` 一致（与 Bot0 相同） |
| 触发           | Issue 创建/更新/关闭/重开；Issue 评论创建/更新（按平台实际事件名勾选）               |


Bot 3 校验请求头 `X-GitCode-Token` 或 `X-Gitlab-Token`（shared-token 比较）。

### 8d. GitHub 平台侧 webhook（启用反向同步）

Ingress 模板已包含 GitHub 路径（§8a `/github/webhook`，§8b `/bot3/github/webhook`；studio 见 §11）。重新 `kubectl apply` Ingress 后即可。

在每个目标 GitHub 仓库的 **Settings → Webhooks** 添加（或用已安装的 GitHub App 订阅 `Issues` / `Issue comments`，Payload URL 指向 Bot3）：


| 项            | 值                                                                                                                |
| ------------ | ---------------------------------------------------------------------------------------------------------------- |
| Payload URL  | `https://${NIPIO_HOST}/github/webhook`（若用 §8b：`/bot3/github/webhook`；studio 共用路径：`/bot3-studio/github/webhook`）  |
| Content type | `application/json`                                                                                               |
| Secret       | 与 Bot1 相同：主机文件 `/opt/prowx-secrets/github-webhook-secret` 的内容（K8s `bot1-webhook` → `BOT3_GITHUB_WEBHOOK_SECRET`） |
| Events       | 选择 **Let me select individual events**，勾选 `Issues` 和 `Issue comments`                                            |


GitHub 使用 `X-Hub-Signature-256`（HMAC SHA-256）验签；Secret **必须**与 Bot1 / `bot1-webhook` 一致。没有 `bot3-gitcode-token` Secret 时，GitHub 请求会返回 `reverse_disabled`，GitCode → GitHub 同步不受影响。

---



## 9. 与其他 Bot 的关系


| 步骤                     | Bot 0 / Bot 1 / Bot 2 | Bot 3               |
| ---------------------- | --------------------- | ------------------- |
| GitHub PR / GitCode MR | 各自同步代码与评论             | —                   |
| GitCode Issue 打开/更新/关闭 | —                     | 镜像到 GitHub Issue    |
| GitCode Issue 评论       | —                     | 镜像到 GitHub Issue 评论 |
| 仓库映射                   | `BOT_MIRROR_MAP`      | **同一映射**，反向唯一解析     |


Bot 3 **不读** Bot 1 / Bot 2 的 state 文件；Issue 映射只写在 `bot3-issue-state.json`。

---



## 10. 验证 Bot 3 已运行

```bash
kubectl -n prow get pods -l app=bot3-issue-sync -w
# 期望：1/1 Running

kubectl -n prow logs deployment/bot3-issue-sync --tail=50
# 期望：
# [bot3] webhook server listening on http://0.0.0.0:8085
```

探针：

```bash
kubectl -n prow exec deploy/bot3-issue-sync -- \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8085/healthz').read().decode())"
```

在已映射的 GitCode 仓开一个 Issue，观察：

```bash
kubectl -n prow logs -f deployment/bot3-issue-sync | grep -E 'action=|ambiguous|skipped'
```

期望 GitHub 对应仓出现同标题 Issue，正文末尾含：

- `<!-- bot3-issue-sync-meta`（含 `schema_version: 1` / `source: gitcode`）
- 不显示可见的 `Mirrored from GitCode` 来源提示（URL 只在隐藏 metadata 中）

---



## 11. 更新版本

```bash
# 开发机重新打包
tar czf github-gitcode-pr-bot3.tgz shared GitCode-API bot3
scp github-gitcode-pr-bot3.tgz root@111.119.247.215:/opt/

cd /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot3.tgz -C /opt/github-gitcode-pr-src

export BUILD_ID="v3-$(date +%Y%m%d-%H%M%S)"
bash bot3/scripts/build-image.sh
export BOT3_IMAGE="bot3-issue-sync:${BUILD_ID}"
docker save "${BOT3_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT3_IMAGE}|g" bot3/deploy/bot3-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot3-issue-sync
kubectl -n prow rollout status deployment/bot3-issue-sync

kubectl -n prow get pod -l app=bot3-issue-sync \
  -o jsonpath='{.items[0].spec.containers[0].image}'; echo
```

```bash
cd /opt/github-gitcode-pr-src-bot3-studio
sudo tar xzf /opt/github-gitcode-pr-bot3.tgz -C /opt/github-gitcode-pr-src-bot3-studio

export BUILD_ID="v3-$(date +%Y%m%d-%H%M%S)"
bash bot3/scripts/build-image-studio.sh
export BOT3_IMAGE="bot3-issue-sync-studio:${BUILD_ID}"
docker save "${BOT3_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT3_IMAGE}|g" bot3/deploy/bot3-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot3-issue-sync-studio
kubectl -n prow rollout status deployment/bot3-issue-sync-studio

kubectl -n prow get pod -l app=bot3-issue-sync-studio \
  -o jsonpath='{.items[0].spec.containers[0].image}'; echo
```

只改配置时：

```bash
kubectl -n prow create configmap bot3-env \
  --from-env-file=/opt/prowx-deploy/bot3.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot3-issue-sync
```

```bash
kubectl -n prow create configmap bot3-studio-env \
  --from-env-file=/opt/prowx-deploy/bot3-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot3-issue-sync-studio
```

**Issue 映射状态**在 PVC `/data/bot3` 中，滚动升级不会丢失（只要不删 PVC）。

---



## 11.1 Studio / 测试仓第二实例（可选）

与 Bot 0 / Bot 2 studio 同模式：单独 Deployment / ConfigMap，用窄的 `BOT_MIRROR_MAP` 只盯测试仓。生产 bot3 与 studio **不得**映射同一仓，否则会重复镜像。State **共用** PVC `bot3-data`（`/data/bot3`），写入带 flock；首次改为共用前请把旧 `bot3-studio-data` 里的 mapping merge 进 `/data/bot3`。


| 资源                | 生产                                                           | Studio                                   |
| ----------------- | ------------------------------------------------------------ | ---------------------------------------- |
| Deployment        | `bot3-issue-sync`                                            | `bot3-issue-sync-studio`                 |
| CMD               | `serve`                                                      | `serve`                                  |
| PVC               | `bot3-data` → `/data/bot3`                                   | **共用** `bot3-data` → `/data/bot3`（写入 flock；map 勿重叠） |
| ConfigMap         | `bot3-env` ← `bot3.env`                                      | `bot3-studio-env` ← `bot3-studio.env`    |
| Webhook Secret    | **共用** `bot0-webhook`（`gitcode-webhook-secret`）              | **同一 Secret**                            |
| 健康检查端口            | 8085                                                         | 8086                                     |
| GitHub App Secret | **共用** `bot2-studio-github-app`（PEM：`openjiuwen-ai-bot.pem`） | **同一 Secret**                            |




### A. env

编辑 `/opt/prowx-deploy/bot3-studio.env`（模板：`bot3/bot3-studio.env.example`）：

```bash
BOT_MIRROR_MAP=openJiuwen-ai/test-sync:openJiuwen/test-sync
BOT3_PORT=8086
BOT3_ENABLE_REOPEN_SYNC=true
```

```bash
# 生产 bot3.env 先去掉测试仓，再：
kubectl -n prow create configmap bot3-env \
  --from-env-file=/opt/prowx-deploy/bot3.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot3-issue-sync

kubectl -n prow create configmap bot3-studio-env \
  --from-env-file=/opt/prowx-deploy/bot3-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
```



### B. Secrets

```bash
# GitHub App：复用 bot2-studio-github-app（见 §4 / §7.2）
kubectl -n prow get secret bot2-studio-github-app

# GitCode webhook：复用 bot0-webhook（文件 gitcode-webhook-secret），不要新建 bot3-studio-webhook
kubectl -n prow get secret bot0-webhook

# GitHub webhook：复用 bot1-webhook（文件 github-webhook-secret），不要新建 bot3 专用 secret
kubectl -n prow get secret bot1-webhook

# 反向写 GitCode：独立 token
kubectl -n prow get secret bot3-gitcode-token || \
  kubectl -n prow create secret generic bot3-gitcode-token \
    --from-file=token=/opt/prowx-secrets/bot3-gitcode-token \
    --dry-run=client -o yaml | kubectl apply -f -
```



### C. 构建并 apply

```bash
cd /opt/github-gitcode-pr-src
export BUILD_ID="v3-studio-$(date +%Y%m%d-%H%M%S)"
bash bot3/scripts/build-image-studio.sh
export BOT3_IMAGE="bot3-issue-sync-studio:${BUILD_ID}"
docker save "${BOT3_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT3_IMAGE}|g" \
  bot3/deploy/bot3-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot3-issue-sync-studio
```



### D. Ingress（二选一）

**独立主机名：**

```bash
export NIPIO_HOST="bot3-studio.${PUBLIC_IP}.nip.io"
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot3/deploy/nipio/ingress-bot3-studio.yaml | kubectl apply -f -
# GitCode: https://${NIPIO_HOST}/gitcode/webhook
# GitHub:  https://${NIPIO_HOST}/github/webhook
```

**共用路径：**

```bash
export NIPIO_HOST="${PUBLIC_IP}.nip.io"   # 与 Bot1 等同主机
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot3/deploy/nipio/ingress-bot3-studio-shared-path.yaml | kubectl apply -f -
# GitCode: https://${NIPIO_HOST}/bot3-studio/gitcode/webhook
# GitHub:  https://${NIPIO_HOST}/bot3-studio/github/webhook
```



### E. 平台 webhook（测试仓）


| 方向             | URL（共用路径示例）                     | Secret                                                      |
| -------------- | ------------------------------- | ----------------------------------------------------------- |
| GitCode → Bot3 | `…/bot3-studio/gitcode/webhook` | `/opt/prowx-secrets/gitcode-webhook-secret`（`bot0-webhook`） |
| GitHub → Bot3  | `…/bot3-studio/github/webhook`  | `/opt/prowx-secrets/github-webhook-secret`（`bot1-webhook`）  |


GitHub 事件勾选 `Issues` + `Issue comments`；Content-Type `application/json`。

---



### 11.2 将双向同步版本滚到 `bot3-issue-sync-studio`（推荐先做 studio）

以下假设服务器源码目录为 `/opt/github-gitcode-pr-src`，且已有 studio Deployment / Ingress。只更新 **studio**，不动生产 `bot3-issue-sync`。

#### 1）同步代码到服务器

在本机把含双向同步的 `bot3/`（以及需要的 docs）拷到服务器源码树，例如：

```bash
# 本机
rsync -az --delete \
  bot3/ user@SERVER:/opt/github-gitcode-pr-src/bot3/
```

或在服务器上 `git pull` / 解压你上传的包，确保 `bot3/bot3_issue_sync/`、`bot3/deploy/`、`bot3/scripts/` 已是新版本。

#### 2）确认主机 secret 文件与 K8s Secret

```bash
# 已有即可；不要另建 bot3 专用 GitHub webhook secret
sudo test -s /opt/prowx-secrets/github-webhook-secret
sudo test -s /opt/prowx-secrets/gitcode-webhook-secret
sudo test -s /opt/prowx-secrets/bot3-gitcode-token   # 反向同步必需；没有则先写入

kubectl -n prow get secret bot1-webhook bot0-webhook bot2-studio-github-app bot3-gitcode-token
```

若 `bot1-webhook` 缺失：

```bash
kubectl -n prow create secret generic bot1-webhook \
  --from-literal=secret="$(tr -d '[:space:]' < /opt/prowx-secrets/github-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -
```

若 `bot3-gitcode-token` 缺失：

```bash
kubectl -n prow create secret generic bot3-gitcode-token \
  --from-file=token=/opt/prowx-secrets/bot3-gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -
```

**改 Issue 类型还需要网页 JWT**（PAT 无法写 `issue-extend`）：

```bash
# 用同步账号浏览器登录 gitcode.com → F12 → Application → Local Storage
# 复制 access_token / refresh_token（不要提交到 git / 聊天）
sudo mkdir -p /opt/prowx-secrets/bot3-gitcode-web-token
sudo install -m 600 /dev/null /opt/prowx-secrets/bot3-gitcode-web-token/access_token
sudo install -m 600 /dev/null /opt/prowx-secrets/bot3-gitcode-web-token/refresh_token
sudo nano /opt/prowx-secrets/bot3-gitcode-web-token/access_token    # 粘贴 JWT
sudo nano /opt/prowx-secrets/bot3-gitcode-web-token/refresh_token   # 粘贴 refresh

kubectl -n prow create secret generic bot3-gitcode-web-token \
  --from-file=access_token=/opt/prowx-secrets/bot3-gitcode-web-token/access_token \
  --from-file=refresh_token=/opt/prowx-secrets/bot3-gitcode-web-token/refresh_token \
  --dry-run=client -o yaml | kubectl apply -f -
```

刷新后的 token 会写到 PVC：`/data/bot3/gitcode-web-auth.json`（生产与 studio 共用 `bot3-data`）。



#### 3）更新 studio ConfigMap（回环抑制 + 反向状态策略）

编辑 `/opt/prowx-deploy/bot3-studio.env`（参考 `bot3/bot3-studio.env.example`）：

```bash
BOT_MIRROR_MAP=openJiuwen-ai/test-sync:openJiuwen/test-sync
BOT3_PORT=8086
BOT3_ENABLE_REOPEN_SYNC=true
BOT3_ENABLE_REVERSE_STATE_SYNC=false
# 填实际 App bot 登录名，例如：
BOT3_GITHUB_APP_BOT_LOGIN=openjiuwen-ai-bot[bot]
```

```bash
kubectl -n prow create configmap bot3-studio-env \
  --from-env-file=/opt/prowx-deploy/bot3-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

查找 bot 登录名：在测试仓任意由该 App 创建的评论/Issue 上看 `author`，形如 `your-app[bot]`。

#### 4）构建并滚动 studio 镜像

```bash
cd /opt/github-gitcode-pr-src
export BUILD_ID="v3-studio-bidir-$(date +%Y%m%d-%H%M%S)"
bash bot3/scripts/build-image-studio.sh
export BOT3_IMAGE="bot3-issue-sync-studio:${BUILD_ID}"
docker save "${BOT3_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT3_IMAGE}|g" \
  bot3/deploy/bot3-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout status deployment/bot3-issue-sync-studio
kubectl -n prow logs -l app=bot3-issue-sync-studio --tail=80
```

确认日志：

- 有 webhook server listening
- **没有** `BOT3_GITHUB_WEBHOOK_SECRET is empty` 的 WARNING（若有，检查 Deployment 是否已注入 `bot1-webhook`）
- 有 GitCode token 时不应长期 `reverse_disabled`



#### 5）重新 apply Ingress（补上 `/github/webhook`）

若当前用共用路径（常见）：

```bash
export PUBLIC_IP=...          # 公网 IP
export NIPIO_HOST="${PUBLIC_IP}.nip.io"
export INGRESS_CLASS=traefik  # 按集群实际
export CLUSTER_ISSUER=letsencrypt-prod
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot3/deploy/nipio/ingress-bot3-studio-shared-path.yaml | kubectl apply -f -
kubectl -n prow get ingress bot3-studio-webhook-shared -o yaml | grep -A2 github
```

独立主机名则 apply `ingress-bot3-studio.yaml`。

#### 6）配置 GitHub webhook（测试仓）

在 **GitHub 测试仓**（`BOT_MIRROR_MAP` 右侧，如 `openJiuwen/test-sync`）→ Settings → Webhooks → Add webhook：


| 项            | 值                                                                             |
| ------------ | ----------------------------------------------------------------------------- |
| Payload URL  | `https://${NIPIO_HOST}/bot3-studio/github/webhook`（独立主机则为 `…/github/webhook`） |
| Content type | `application/json`                                                            |
| Secret       | `cat /opt/prowx-secrets/github-webhook-secret` 的内容（与 Bot1 完全相同）               |
| SSL          | Enable                                                                        |
| Events       | **Issues** + **Issue comments**                                               |


保存后点 **Recent Deliveries**，应看到 `200`。若 `401`/`invalid signature`，核对 Secret 是否与 `bot1-webhook` 一致。

GitCode 侧测试仓 webhook 仍指向 `…/bot3-studio/gitcode/webhook`，Secret 仍用 `gitcode-webhook-secret`（一般已配好，无需改）。

#### 7）冒烟验证


| 操作                     | 期望                                                                     |
| ---------------------- | ---------------------------------------------------------------------- |
| GitCode 开 Issue        | GitHub 出现镜像 Issue（隐藏 `bot3-issue-sync-meta`，`source: gitcode`）         |
| GitHub 原生开 Issue       | GitCode 出现镜像 Issue（`source: github`）                                   |
| 任一侧改 title/body/labels | 对侧跟上；不应无限回环                                                            |
| 任一侧发评论 / 改评论           | 对侧出现对应评论                                                               |
| GitHub 关闭 Issue（默认）    | GitCode **不**关 Issue，仅一条状态通知评论（`BOT3_ENABLE_REVERSE_STATE_SYNC=false`） |
| GitCode 关闭 Issue       | GitHub 镜像 Issue 关闭                                                     |


```bash
kubectl -n prow logs -l app=bot3-issue-sync-studio -f
```

验证通过后再考虑对生产 `bot3-issue-sync` 做同样的镜像构建 + Ingress + GitHub webhook（生产仓）。

---



## 12. 与 Bot 0 / Bot 1 / Bot 2 对照


| 项目         | Bot 0           | Bot 1           | Bot 2             | Bot 3                                                                       |
| ---------- | --------------- | --------------- | ----------------- | --------------------------------------------------------------------------- |
| 命名空间       | `prow`          | `prow`          | `prow`            | `prow`                                                                      |
| replicas   | **必须 1**        | **必须 1**        | **必须 1**          | **必须 1**                                                                    |
| GitHub 认证  | PAT             | PAT             | PAT / App(studio) | **App（共用 Bot2：**`bot2-studio-github-app` **/** `openjiuwen-ai-bot.pem`**）** |
| 对外 Ingress | **必须**          | **必须**          | 默认不需要             | **必须**                                                                      |
| 持久化        | PVC `bot0-data` | PVC `bot1-data` | PVC `bot2-data`   | PVC `bot3-data`                                                             |
| 默认端口       | 8082            | 8080            | 8081              | **8085**                                                                    |


四者可同时运行；注意 Ingress 路径 / 主机名不要冲突。

---



## 13. 上线检查清单

- [ ] `bot3-issue-sync` Pod `1/1 Running`，`/healthz` 探针通过
- [ ] PVC `bot3-data` 已绑定
- [ ] Secret `bot2-studio-github-app`（共用 Bot2） / `bot0-webhook`（共用 Bot0，文件 `gitcode-webhook-secret`）已存在
- [ ] Secret `bot1-webhook`（共用 Bot1，文件 `github-webhook-secret`）已存在，并注入为 `BOT3_GITHUB_WEBHOOK_SECRET`
- [ ] 主机 PEM 为 `/opt/prowx-secrets/openjiuwen-ai-bot.pem`（无单独的 `bot3-github-app.pem`）
- [ ] 主机 GitCode webhook 文件为 `/opt/prowx-secrets/gitcode-webhook-secret`（无单独的 `bot3-*-webhook-secret`）
- [ ] 主机 GitHub webhook 文件为 `/opt/prowx-secrets/github-webhook-secret`（与 Bot1 共用，无单独 bot3 GitHub secret）
- [ ] 启用反向同步时，`bot3-gitcode-token` Secret 从 `/opt/prowx-secrets/bot3-gitcode-token` 创建
- [ ] Ingress 已包含 `/github/webhook`（或 studio：`/bot3-studio/github/webhook`）
- [ ] GitHub webhook 已配置 `Issues`、`Issue comments`，Secret = `github-webhook-secret`
- [ ] `BOT3_GITHUB_APP_BOT_LOGIN` 已设为 App bot 登录名
- [ ] `BOT3_ENABLE_REVERSE_STATE_SYNC=false` 保持默认（仅在需要反向关闭/重开时设为 `true`）
- [ ] 日志可见 webhook server listening，且无 GitHub webhook secret empty WARNING
- [ ] Ingress HTTPS 可访问 `/healthz`
- [ ] GitCode Issue webhook 已指向正确 URL + Secret
- [ ] 开一个测试 Issue 后 GitHub 出现镜像 Issue（含 bot3 metadata）
- [ ] 重复投递同一 webhook **不**产生第二个 GitHub Issue
- [ ] （可选）关闭 GitCode Issue → GitHub Issue 同步关闭

---



## 14. 常见问题


| 现象                                     | 处理                                                                                          |
| -------------------------------------- | ------------------------------------------------------------------------------------------- |
| CrashLoop `GitHub App auth required`   | 未挂载 `bot2-studio-github-app`，或 PEM/`app-id` 缺失；确认 Secret 用的是 `openjiuwen-ai-bot.pem`        |
| CrashLoop `BOT_MIRROR_MAP`             | `bot3-env` 未写映射，且无可用 `prow-config`                                                          |
| 401 unauthorized                       | GitCode Webhook Secret 与 `bot0-webhook` / `gitcode-webhook-secret` 不一致；检查 `X-GitCode-Token` |
| 一直 `action=skipped`                    | 事件类型未识别，或 payload 缺 issue number；看日志                                                        |
| `action=ambiguous`                     | 多个 GitHub 仓映射到同一 GitCode 仓；改成 1:1                                                           |
| `action=unmapped`                      | `BOT_MIRROR_MAP` 无该 GitCode 仓                                                               |
| GitHub 无 Issue 但日志 created             | App 未安装到目标 org，或 Issues 写权限不足                                                               |
| 重复镜像 Issue                             | `replicas > 1` 或 PVC 未挂载导致状态丢失                                                              |
| ImagePullBackOff                       | 多节点未 push 镜像到仓库                                                                             |
| Ingress 与 Bot 0 互相抢 `/gitcode/webhook` | 改用 `bot3.*.nip.io` 或 `/bot3/gitcode/webhook`                                                |


---



## 15. 不用 K8s 时（单机 systemd，可选）

```bash
cd /opt/github-gitcode-pr-src
pip install -e GitCode-API -e bot3
export PYTHONPATH=/opt/github-gitcode-pr-src
export ENV_FILE=/opt/prowx-deploy/bot3.env
export BOT3_DATA_DIR=/var/lib/bot3
# 另需：
#   export GITHUB_APP_ID=...
#   export GITHUB_APP_INSTALLATION_ID=...   # 或 GITHUB_APP_ACCOUNT
#   export GITHUB_APP_PRIVATE_KEY_FILE=/opt/prowx-secrets/openjiuwen-ai-bot.pem
#   export BOT3_WEBHOOK_SECRET="$(tr -d '[:space:]' < /opt/prowx-secrets/gitcode-webhook-secret)"
#   export GITCODE_TOKEN_FILE=/opt/prowx-secrets/bot3-gitcode-token
#   export BOT3_GITHUB_WEBHOOK_SECRET="$(tr -d '[:space:]' < /opt/prowx-secrets/github-webhook-secret)"
python -m bot3_issue_sync serve
```

生产更推荐 K8s + PVC + Ingress + 探针，与 Bot 0 / Bot 1 运维方式一致。