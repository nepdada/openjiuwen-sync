# Ubuntu 远程 K8s 部署 Bot 3（GitCode Issue → GitHub Issue 同步）

面向：**已有 Kubernetes**（与 Bot 0 / Bot 1 / Bot 2 同一套集群）、**不想在服务器上 git merge**，用 **拷贝目录 + 构建镜像** 上线 Bot 3 Webhook 服务。

Bot 3 **默认 `serve` 模式**，**必须** 公网 HTTPS 供 GitCode 投递 Issue / Issue Comment webhook。GitHub 侧使用 **GitHub App installation token**（与 Bot 2 Studio 同类），**不用 PAT**。与其他 Bot 共用 `prow` 命名空间与可选的 `prow-config` ConfigMap。

---

## 0. 上线前须知

| 已具备 | 已知限制（可后续迭代） |
| ------ | ---------------------- |
| 监听 GitCode Issue / Comment webhook，单向镜像到 GitHub | **必须** 公网 HTTPS；无域名可用 §8a `IP.nip.io` + Let's Encrypt |
| GitHub App Issues 读写 + Metadata 读 | 默认 JSON 状态文件，**仅支持 replicas: 1** |
| 幂等映射 + 隐藏 metadata 恢复 | `once` / `poll` 协调模式尚未实现（CLI 仅 TODO） |
| `/healthz` 探针（默认 8085） | 反向 GitHub→GitCode、标签/经办人/里程碑不同步 |
| 与 Bot 0/1/2 相同的 `BOT_MIRROR_MAP`（反向唯一解析） | 同一 GitCode 仓映射到多个 GitHub 仓时会跳过并打 `ambiguous` 日志 |

**前置条件**：

- `BOT_MIRROR_MAP` 已配置（与 Bot 0 / Bot 1 / Bot 2 一致；Bot 3 做 **GitCode → GitHub** 反向唯一查找）
- GitHub App 已安装到目标 org，权限至少：**Issues** Read&Write、**Metadata** Read
- GitCode 项目已配置 Issue / Note（评论）类 webhook，Secret 与 K8s `bot0-webhook` / 文件 `gitcode-webhook-secret` 一致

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

| 文件 / Secret | Bot 3 用途 |
| ------------- | ---------- |
| `/opt/prowx-secrets/openjiuwen-ai-bot.pem` + App ID / Installation ID | Issues API（与 Bot2 Studio 同一 App） |
| K8s Secret `bot2-studio-github-app` | Deployment 挂载的 App 凭据（**复用 Bot2**） |
| `/opt/prowx-secrets/gitcode-webhook-secret` | GitCode Webhook shared token（**复用 Bot0 文件**） |
| K8s Secret `bot0-webhook` | Deployment 注入 `BOT3_WEBHOOK_SECRET`（**复用 Bot0**） |
| （可选）`gitcode-token` | 纯 webhook 路径不用；预留给未来 reconcile |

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
BOT3_API_RETRY_ATTEMPTS=3
BOT3_API_TIMEOUT_SECONDS=60

# 可选：从 prow-config 解析 org/repo
PROW_CONFIG=/config/config.yaml
```

**不要**在 `bot3.env` 里写明文 App PEM、token 或 webhook secret（会进明文 ConfigMap）。  
Webhook Secret 复用 Bot0 的 Secret `bot0-webhook`（文件：`gitcode-webhook-secret`，§7.3）。  
GitHub App 凭据复用 Bot2 的 Secret `bot2-studio-github-app`（PEM：`openjiuwen-ai-bot.pem`，§7.2）。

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

# 7.3 Webhook Secret — 与 Bot0 共用（文件: gitcode-webhook-secret）
# 若 bot0-webhook 已存在，可整段跳过。
kubectl -n prow create secret generic bot0-webhook \
  --from-literal=secret="$(tr -d '[:space:]' < /opt/prowx-secrets/gitcode-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.4 （可选）GitCode token — 当前 webhook 路径不用
# kubectl -n prow create secret generic bot3-gitcode-token \
#   --from-file=token=/opt/prowx-secrets/gitcode-token \
#   --dry-run=client -o yaml | kubectl apply -f -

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

| 项 | 值 |
| -- | -- |
| URL | §8a 或 §8b 的 `/gitcode/webhook` |
| Secret Token | 与 `bot0-webhook` / `gitcode-webhook-secret` 一致（与 Bot0 相同） |
| 触发 | Issue 创建/更新/关闭/重开；Issue 评论创建/更新（按平台实际事件名勾选） |

Bot 3 校验请求头 `X-GitCode-Token` 或 `X-Gitlab-Token`（shared-token 比较）。

---

## 9. 与其他 Bot 的关系

| 步骤 | Bot 0 / Bot 1 / Bot 2 | Bot 3 |
| ---- | -------------------- | ----- |
| GitHub PR / GitCode MR | 各自同步代码与评论 | — |
| GitCode Issue 打开/更新/关闭 | — | 镜像到 GitHub Issue |
| GitCode Issue 评论 | — | 镜像到 GitHub Issue 评论 |
| 仓库映射 | `BOT_MIRROR_MAP` | **同一映射**，反向唯一解析 |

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

只改配置时：

```bash
kubectl -n prow create configmap bot3-env \
  --from-env-file=/opt/prowx-deploy/bot3.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot3-issue-sync
```

**Issue 映射状态**在 PVC `/data/bot3` 中，滚动升级不会丢失（只要不删 PVC）。

---

## 11.1 Studio / 测试仓第二实例（可选）

与 Bot 0 / Bot 2 studio 同模式：单独 Deployment / PVC / ConfigMap，用窄的 `BOT_MIRROR_MAP` 只盯测试仓。生产 bot3 与 studio **不得**映射同一仓，否则会重复镜像。

| 资源 | 生产 | Studio |
| ---- | ---- | ------ |
| Deployment | `bot3-issue-sync` | `bot3-issue-sync-studio` |
| CMD | `serve` | `serve` |
| PVC | `bot3-data` → `/data/bot3` | `bot3-studio-data` → `/data/bot3-studio` |
| ConfigMap | `bot3-env` ← `bot3.env` | `bot3-studio-env` ← `bot3-studio.env` |
| Webhook Secret | **共用** `bot0-webhook`（`gitcode-webhook-secret`） | **同一 Secret** |
| 健康检查端口 | 8085 | 8086 |
| GitHub App Secret | **共用** `bot2-studio-github-app`（PEM：`openjiuwen-ai-bot.pem`） | **同一 Secret** |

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

# Webhook：复用 bot0-webhook（文件 gitcode-webhook-secret），不要新建 bot3-studio-webhook
kubectl -n prow get secret bot0-webhook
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
```

**共用路径：** `ingress-bot3-studio-shared-path.yaml` → `/bot3-studio/gitcode/webhook`。

### E. 平台 webhook

只绑测试仓；Secret Token 仍用 `gitcode-webhook-secret`（与 Bot0 / 生产 Bot3 相同）。

---

## 12. 与 Bot 0 / Bot 1 / Bot 2 对照

| 项目 | Bot 0 | Bot 1 | Bot 2 | Bot 3 |
| ---- | ----- | ----- | ----- | ----- |
| 命名空间 | `prow` | `prow` | `prow` | `prow` |
| replicas | **必须 1** | **必须 1** | **必须 1** | **必须 1** |
| GitHub 认证 | PAT | PAT | PAT / App(studio) | **App（共用 Bot2：`bot2-studio-github-app` / `openjiuwen-ai-bot.pem`）** |
| 对外 Ingress | **必须** | **必须** | 默认不需要 | **必须** |
| 持久化 | PVC `bot0-data` | PVC `bot1-data` | PVC `bot2-data` | PVC `bot3-data` |
| 默认端口 | 8082 | 8080 | 8081 | **8085** |

四者可同时运行；注意 Ingress 路径 / 主机名不要冲突。

---

## 13. 上线检查清单

- [ ] `bot3-issue-sync` Pod `1/1 Running`，`/healthz` 探针通过
- [ ] PVC `bot3-data` 已绑定
- [ ] Secret `bot2-studio-github-app`（共用 Bot2） / `bot0-webhook`（共用 Bot0，文件 `gitcode-webhook-secret`）已存在
- [ ] 主机 PEM 为 `/opt/prowx-secrets/openjiuwen-ai-bot.pem`（无单独的 `bot3-github-app.pem`）
- [ ] 主机 webhook 文件为 `/opt/prowx-secrets/gitcode-webhook-secret`（无单独的 `bot3-*-webhook-secret`）
- [ ] 日志可见 webhook server listening
- [ ] Ingress HTTPS 可访问 `/healthz`
- [ ] GitCode Issue webhook 已指向正确 URL + Secret
- [ ] 开一个测试 Issue 后 GitHub 出现镜像 Issue（含 bot3 metadata）
- [ ] 重复投递同一 webhook **不**产生第二个 GitHub Issue
- [ ] （可选）关闭 GitCode Issue → GitHub Issue 同步关闭

---

## 14. 常见问题

| 现象 | 处理 |
| ---- | ---- |
| CrashLoop `GitHub App auth required` | 未挂载 `bot2-studio-github-app`，或 PEM/`app-id` 缺失；确认 Secret 用的是 `openjiuwen-ai-bot.pem` |
| CrashLoop `BOT_MIRROR_MAP` | `bot3-env` 未写映射，且无可用 `prow-config` |
| 401 unauthorized | GitCode Webhook Secret 与 `bot0-webhook` / `gitcode-webhook-secret` 不一致；检查 `X-GitCode-Token` |
| 一直 `action=skipped` | 事件类型未识别，或 payload 缺 issue number；看日志 |
| `action=ambiguous` | 多个 GitHub 仓映射到同一 GitCode 仓；改成 1:1 |
| `action=unmapped` | `BOT_MIRROR_MAP` 无该 GitCode 仓 |
| GitHub 无 Issue 但日志 created | App 未安装到目标 org，或 Issues 写权限不足 |
| 重复镜像 Issue | `replicas > 1` 或 PVC 未挂载导致状态丢失 |
| ImagePullBackOff | 多节点未 push 镜像到仓库 |
| Ingress 与 Bot 0 互相抢 `/gitcode/webhook` | 改用 `bot3.*.nip.io` 或 `/bot3/gitcode/webhook` |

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
python -m bot3_issue_sync serve
```

生产更推荐 K8s + PVC + Ingress + 探针，与 Bot 0 / Bot 1 运维方式一致。
