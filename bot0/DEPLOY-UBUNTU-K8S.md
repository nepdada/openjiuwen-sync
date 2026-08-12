# Ubuntu 远程 K8s 部署 Bot 0（GitCode Merge → GitHub 代码同步）

面向：**已有 Kubernetes**（与 Bot 1 / Bot 2 同一套集群）、**不想在服务器上 git merge**，用 **拷贝目录 + 构建镜像** 上线 Bot 0 Webhook 服务。

Bot 0 与 Bot 1 类似，**必须** 公网 HTTPS 供 GitCode 投递 Merge Request webhook；与 Bot 1 / Bot 2 共用 `prow` 命名空间、`github-token` / `gitcode-token` Secret 。

---

## 0. 上线前须知


| 已具备                                           | 已知限制（可后续迭代）                                           |
| --------------------------------------------- | ----------------------------------------------------- |
| 监听 GitCode MR/PR **merged** webhook           | **必须** 公网 HTTPS；无域名可用 §8a `IP.nip.io` + Let's Encrypt |
| 按 **target_branch** 将 GitCode 同步到 GitHub 同名分支 | 默认 JSON 状态文件，**仅支持 replicas: 1**                      |
| 镜像 MR：Merge/Close 来源 GitHub PR + 评论 + 标签     | git push 可能耗时数分钟，HTTP 立即返回 **202**                    |
| 原生 MR 导出（可选）：fork 分支 → GitHub PR → merge   | 个人 fork 删分支需 `GITHUB_FORK_TOKEN`（§4）                 |
| 原生 MR 后台评论同步（可选，与 Bot2 共用黑白名单）        | **不**同步 Bot1 镜像 MR 评论（由 Bot2 负责）                      |
| 同 GitCode 仓串行处理（`repo_queue`）               | Pod 无 PVC 时，重建会丢状态与 git 缓存                            |
| `/health` 探针（8082）                            | 与 Bot 1 同 host：`/bot0/gitcode/webhook`（见 §8a）              |
| 不区分 GitCode squash / merge 合入方式            | 原生导出默认推 MR head，不读 webhook `squash` 字段              |


**前置条件**：

- Bot 1 已配置 `BOT_MIRROR_MAP`（Bot 0 反向解析 GitCode → GitHub 仓库）
- GitHub PAT 能 **push** 目标分支（含 force push 权限）
- GitCode Token 能 **fetch** 仓库、读 MR 描述（解析 `github_pr` 元数据）

上线前建议：在 GitCode 项目设置中配置 Webhook Secret，与 K8s `bot0-webhook` Secret 一致。

---



## 1. 架构：单 Pod Webhook + 持久卷

```text
GitCode (Merge Request merged Webhook)
        │ HTTPS
        ▼
Ingress / NodePort / LB
        │
K8s namespace: prow
  ├── Deployment bot0-gitcode-sync   replicas: 1  （不要扩多副本）
  │     └── Pod :8082  /bot0/gitcode/webhook（及 legacy /gitcode/webhook）
  ├── PVC bot0-data  → /data/bot0  (幂等状态 + git 缓存)
  ├── Secret github-token, gitcode-token, bot0-webhook
  └── ConfigMap config (prow-config), bot0-env (可选)
        │
        ▼
GitHub 镜像仓 target_branch  ← force push 对齐 GitCode
        │
        └── （可选）Close 来源 GitHub PR + 评论
```

- **replicas 必须 1**：幂等状态为本地 JSON，多 Pod 会重复 push / 重复关 PR。
- 与 Bot 1 **共用** Token Secret；**独立** PVC `bot0-data`。
- 与 Bot 1 共用同一 nip.io 主机时，Bot 0 使用 **`/bot0/gitcode/webhook`**（见 §8a）。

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

在**开发机**打包 monorepo（Bot 0 依赖 `shared/` + `GitCode-API/` + `bot0/`）：

```bash
cd /path/to/github-gitcode-pr
tar czf github-gitcode-pr-bot0.tgz \
  --exclude='bot0/data' \
  --exclude='**/__pycache__' \
  --exclude='**/.pytest_cache' \
  --exclude='GitCode-API/.git' \
  shared GitCode-API bot0
scp github-gitcode-pr-bot0.tgz root@111.119.247.215:/opt/
```

若 Bot 1 / Bot 2 已在同一目录，可直接 rsync / 覆盖 `bot0/`，无需重复传 `shared` 与 `GitCode-API`。

在**服务器**上：

```bash
sudo mkdir -p /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot0.tgz -C /opt/github-gitcode-pr-src
cd /opt/github-gitcode-pr-src
```

---



## 4. 准备凭据（与 Bot 1 / Bot 2 相同）

若已按 Bot 1 文档建好 `/opt/prowx-secrets`，**只需补 GitCode Webhook Secret**：


| 文件                           | Bot 0 用途                               |
| ---------------------------- | -------------------------------------- |
| `openjiuwen-release-bot.pem` | **推荐** GitHub App 私钥（prod+studio 共用） |
| `bot0-github-app-id` 等       | App ID / Installation ID               |
| `github-token`               | 可选 PAT 回退                             |
| `gitcode-token`              | GitCode API + `git fetch`              |
| `bot0-github-fork`           | 个人 fork 仓 PAT（原生 MR 导出）               |
| （新建）`gitcode-webhook-secret` | 与 GitCode Webhook 配置中的 Secret 一致，一行字符串 |


### 4.1 GitHub App（推荐）

Bot 0 使用 **openjiuwen-release-bot** App；生产与 studio **共用** Secret `bot0-github-app`。

**App 权限建议：** Contents = Read&Write；Pull requests = Read&Write；Metadata = Read。安装到映射的 GitHub org（如 `openJiuwen-ai`）。

```bash
# PEM on host: /opt/prowx-secrets/openjiuwen-release-bot.pem
echo -n 'YOUR_APP_ID' | sudo tee /opt/prowx-secrets/bot0-github-app-id
echo -n 'YOUR_INSTALLATION_ID' | sudo tee /opt/prowx-secrets/bot0-github-app-installation-id
# optional instead of installation-id:
# echo -n 'openJiuwen-ai' | sudo tee /opt/prowx-secrets/bot0-github-app-account

kubectl -n prow create secret generic bot0-github-app \
  --from-literal=app-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot0-github-app-id)" \
  --from-literal=installation-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot0-github-app-installation-id)" \
  --from-literal=account=openJiuwen-ai \
  --from-file=private-key.pem=/opt/prowx-secrets/openjiuwen-release-bot.pem \
  --dry-run=client -o yaml | kubectl apply -f -
```

`installation-id` 与 `account` 二选一即可。启动日志应出现 `github auth=app app_id=... (openjiuwen-release-bot)`。

```bash
sudo mkdir -p /opt/prowx-secrets
sudo nano /opt/prowx-secrets/gitcode-webhook-secret
# 若使用个人 fork 仓（如 openjiuwenai/bot0-branches-*），另建 fork 所有者 PAT：
sudo nano /opt/prowx-secrets/bot0-github-fork
sudo chmod 600 /opt/prowx-secrets/*
```

---



## 5. 生产配置 bot0.env

```bash
sudo mkdir -p /opt/prowx-deploy
sudo cp /opt/github-gitcode-pr-src/bot0/bot0.env.example /opt/prowx-deploy/bot0.env
sudo nano /opt/prowx-deploy/bot0.env
```

必改项示例：

```bash
# 与 Bot 1 完全相同的映射（Bot 0 反向解析 GitCode → GitHub）
BOT_MIRROR_MAP=openJiuwen-ai/test-sync:openJiuwen/test-sync openJiuwen-ai/agent-core:openJiuwen/agent-core

BOT0_DATA_DIR=/data/bot0
BOT0_FORCE_PUSH=true

# GitHub PR：push 前 Merge API（需与仓库允许的 merge method 一致）
BOT0_MERGE_GITHUB_PR=true
# openJiuwen-ai/* 若仅 allow_rebase_merge=true，必须设为 rebase
BOT0_GITHUB_PR_MERGE_METHOD=rebase

# --- 原生 GitCode MR 导出（按需开启）---
# BOT0_EXPORT_GITCODE_NATIVE_PR=true
# BOT0_NATIVE_PR_FORK_REPO=openjiuwenai/bot0-branches-test-sync
# BOT0_DELETE_EXPORTED_BRANCH_AFTER_MERGE=true   # 需 bot0-github-fork Secret
# BOT0_COMMENT_SYNC_ENABLED=true
# BOT0_COMMENT_SYNC_TRANSPORT_FILTERS=false      # 仅用 Bot2 黑白名单

# legacy 单仓模式（仅 GITCODE_OWNER/GITCODE_REPO 时）需指定对应 GitHub 仓：
# BOT0_DEFAULT_GITHUB_REPO=openJiuwen-ai/test-sync
```

**env 布尔值**请单独一行，勿写 `true # 注释`（会被解析为 false）。  
**不要**在 `bot0.env` 里写明文 token。  
Webhook Secret 推荐只放在 K8s Secret `bot0-webhook`（见 §7.3），**不要**在 `bot0-env` ConfigMap 里重复写 `GITCODE_WEBHOOK_SECRET`。

---



## 6. 构建镜像并导入集群

构建上下文为 **仓库根目录**（不是 `bot0/` 子目录）：

```bash
cd /opt/github-gitcode-pr-src
export BUILD_ID="$(date +%Y%m%d-%H%M%S)"
docker build --no-cache -f bot0/Dockerfile \
  --build-arg BOT0_BUILD_ID="${BUILD_ID}" \
  -t "bot0-gitcode-sync:${BUILD_ID}" .
export BOT0_IMAGE="bot0-gitcode-sync:${BUILD_ID}"
# 或：bash bot0/scripts/build-image.sh
```



### 6a. 单节点 / k3s（镜像只在本地）

```bash
docker save bot0-gitcode-sync:${BUILD_ID} | sudo k3s ctr images import -
export BOT0_IMAGE="bot0-gitcode-sync:${BUILD_ID}"
```



### 6b. 多节点集群（推送到仓库）

```bash
export REGISTRY="docker.io/YOUR_USER"
docker tag bot0-gitcode-sync:${BUILD_ID} ${REGISTRY}/bot0-gitcode-sync:${BUILD_ID}
docker push ${REGISTRY}/bot0-gitcode-sync:${BUILD_ID}
export BOT0_IMAGE="${REGISTRY}/bot0-gitcode-sync:${BUILD_ID}"
```

---



## 7. 安装 K8s 对象

若 Bot 1 / Bot 2 已部署，**跳过** 7.1–7.4 中已存在的资源，只补 Bot 0 部分。

```bash
cd /opt/github-gitcode-pr-src

# 7.1 命名空间（与 Bot 1 / Bot 2 共用 prow）
kubectl create namespace prow --dry-run=client -o yaml | kubectl apply -f -

# 7.2 Token Secret（若已存在可跳过）
# 推荐先创建 bot0-github-app（完整命令见 §4.1）；github-token 仅作 PAT 回退
kubectl -n prow create secret generic github-token \
  --from-file=token=/opt/prowx-secrets/github-token \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow create secret generic gitcode-token \
  --from-file=token=/opt/prowx-secrets/gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -
# Bot 0 原生 MR 导出：fork 仓 push/删分支（openjiuwenai 个人 PAT，可选）
kubectl -n prow create secret generic bot0-github-fork-token \
  --from-file=token=/opt/prowx-secrets/bot0-github-fork \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.3 Webhook Secret（Bot 0 专用）
kubectl -n prow create secret generic bot0-webhook \
  --from-literal=secret="$(tr -d '[:space:]' < /opt/prowx-secrets/gitcode-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.4 prow-config ConfigMap（若已有 config 可跳过）
kubectl -n prow create configmap config \
  --from-file=config.yaml=/opt/prowx-deploy/prow-config.yaml \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.5 非敏感环境变量
kubectl -n prow create configmap bot0-env \
  --from-env-file=/opt/prowx-deploy/bot0.env \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.6 Bot 0 Deployment + PVC + Service
sed "s|REPLACE_ME_IMAGE|${BOT0_IMAGE}|g" \
  bot0/deploy/bot0-deploy.yaml | kubectl apply -f -
```

---



## 8. 暴露 Webhook（GitCode 必须能访问）

集群内 Service 为 `ClusterIP`，必须再暴露到公网。  
**没有自有域名、只有公网 IP 时，推荐 §8a（nip.io + Let's Encrypt HTTPS）**。

前提（§8a / §8b 共用）：

- 服务器有 **公网 IPv4**（记为 `PUBLIC_IP`）
- 云安全组 / 本机防火墙放行 **80、443** 入站
- GitCode 能访问 `http(s)://PUBLIC_IP`（非公网 IP 不适用）

---



### 8a. nip.io + HTTPS（与 Bot 1 共用主机，path `/bot0/...`）

正式方案：所有 bot 共用 `${PUBLIC_IP}.nip.io` 一张证书。

Bot 1 的 cert-manager / ClusterIssuer 若已安装，**可跳过** issuer 安装，直接 apply Ingress。

```bash
export PUBLIC_IP=111.119.247.215          # ← 改成你的公网 IP
export NIPIO_HOST="${PUBLIC_IP}.nip.io"
export INGRESS_CLASS=traefik           # k3s 默认；nginx 集群见 Bot 1 文档 §8a.2
export CLUSTER_ISSUER=letsencrypt-prod   # 首次测试可用 letsencrypt-staging
cd /opt/github-gitcode-pr-src

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot0/deploy/nipio/ingress-bot0-shared-path.yaml | kubectl apply -f -
```

证书就绪后自测：

```bash
curl -sS "https://${NIPIO_HOST}/bot0/health"
# 期望：{"status":"ok","service":"bot0-gitcode-sync",...}
```

**GitCode Webhook URL（canonical）**：

```text
https://${NIPIO_HOST}/bot0/gitcode/webhook
```

过渡期 Ingress 仍保留 legacy `/gitcode/webhook`；全部仓库改完 canonical URL 后可从 YAML 去掉该 alias。

---



### 8b. Studio Ingress（同一主机，path `/bot0-studio/...`）

```bash
cd /opt/github-gitcode-pr-src

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot0/deploy/nipio/ingress-bot0-studio-shared-path.yaml | kubectl apply -f -

# GitCode: https://${NIPIO_HOST}/bot0-studio/gitcode/webhook
```

验证（无 Secret 时期望 401，不是 404）：

```bash
curl -sS "https://${NIPIO_HOST}/bot0/gitcode/webhook" -X POST -d '{}' -H 'Content-Type: application/json'
```

---



### 8c. 自有域名 + Ingress

若你已有域名，将 §8a 中的 `NIPIO_HOST` 换成你的域名，并改 Ingress TLS hosts（仍建议 path `/bot0/gitcode/webhook`）。

GitCode Webhook URL：`https://<your-host>/bot0/gitcode/webhook`

---



### 8d. NodePort + HTTP（仅临时调试）

无 HTTPS，不适合生产。

```bash
kubectl -n prow patch svc bot0-gitcode-sync -p '{"spec":{"type":"NodePort"}}'
kubectl -n prow get svc bot0-gitcode-sync
# Payload URL: http://PUBLIC_IP:<NodePort>/webhook
```

---



## 9. 配置 GitCode Webhook

在 **GitCode 镜像仓**（`BOT_MIRROR_MAP` 中的 GitCode 侧仓库，每个需合入的仓都要配）：


| 项            | 值                                                                           |
| ------------ | --------------------------------------------------------------------------- |
| URL          | `https://<host>/bot0/gitcode/webhook` |
| Secret Token | 与 `bot0-webhook` Secret / `gitcode-webhook-secret` 一致                       |
| 触发事件         | **Merge Request events** → 勾选 **Merged**；另勾选 **Push events**（Bot0 只处理建/删分支，普通 commit push 秒拒） |
| SSL 验证       | 开启（使用 §8a/8c 正式证书）                                                          |


请求头：GitCode 会发送 `X-Gitcode-Token` 或 `X-GitLab-Token`（Bot 0 均支持）。

**Push 过滤**：仅当 `before`/`after` 一方为全 0（建/删分支）、`refs/heads/*`、且非 `project.default_branch` 时入队同步到 GitHub 同名分支；其余 Push 返回 `202 ignored`。

**投递成功判定**：Bot 0 收到 merged / 合格 branch push 后**立即返回** `202 Accepted`，实际 `git push` / 删分支在后台执行（可能 1–5 分钟）。  
合入后查看 `kubectl logs` 与 GitHub 目标分支 commit 是否更新。

---



## 10. 验证 Bot 0 已运行

```bash
kubectl -n prow get pods -l app=bot0-gitcode-sync -w
# 期望：1/1 Running

kubectl -n prow logs deployment/bot0-gitcode-sync --tail=50
# 期望：[bot0] listening on http://0.0.0.0:8082/webhook

kubectl -n prow exec deploy/bot0-gitcode-sync -- \
  python -m bot0_gitcode_sync handle /dev/null 2>/dev/null || true
# 或本地 fixture 调试见 §10b
```

在 GitCode **合入** 一个 MR（例如合入到 `develop`），观察日志：

```bash
kubectl -n prow logs -f deployment/bot0-gitcode-sync | grep -E 'bot0|synced|closed'
```

期望：

- `synced gitcode:develop -> github:develop`
- 若 MR 来自 Bot 1 镜像：`commented on github ...` + `closed github PR ...`
- GitHub `develop` 分支 HEAD 与 GitCode `develop` 一致



### 10b. 集群内手动回放 fixture（调试）

```bash
kubectl -n prow cp bot0/tests/fixtures/merge_request_merged.json \
  "$(kubectl -n prow get pod -l app=bot0-gitcode-sync -o jsonpath='{.items[0].metadata.name}'):/tmp/mr.json"

kubectl -n prow exec deploy/bot0-gitcode-sync -- \
  python -m bot0_gitcode_sync handle /tmp/mr.json
```

（需 `BOT0_SKIP_GIT_SYNC=1` 时仅测解析与幂等，不会真正 push。）

---



## 11. 更新版本

### 11a. Bot 0 Studio（可选）

与 Bot 1 studio 同模式：单独 Deployment / ConfigMap / PVC / Ingress，**复用** 下列 Secret：

| 资源 | 生产 | Studio |
| --- | --- | --- |
| Deployment | `bot0-gitcode-sync` | `bot0-gitcode-sync-studio` |
| PVC | `bot0-data` → `/data/bot0` | `bot0-studio-data` → `/data/bot0-studio` |
| ConfigMap | `bot0-env` ← `bot0.env` | `bot0-studio-env` ← `bot0-studio.env` |
| Webhook Secret | `bot0-webhook` | `bot0-studio-webhook`（独立） |
| 共用 Secret | `bot0-github-app`, 可选 `bot0-github-token`, `bot0-gitcode-token`, `bot0-github-fork-token` | **复用** `bot0-github-app` 等同上 |

```bash
# 开发机
tar czf github-gitcode-pr-bot0.tgz shared GitCode-API bot0
scp github-gitcode-pr-bot0.tgz root@111.119.247.215:/opt/

cd /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot0.tgz -C /opt/github-gitcode-pr-src

export BUILD_ID="v1-$(date +%Y%m%d-%H%M%S)"
bash bot0/scripts/build-image.sh
export BOT0_IMAGE="bot0-gitcode-sync:${BUILD_ID}"
docker save "${BOT0_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT0_IMAGE}|g" \
  bot0/deploy/bot0-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot0-gitcode-sync
kubectl -n prow rollout status deployment/bot0-gitcode-sync

kubectl -n prow get pod -l app=bot0-gitcode-sync \
  -o jsonpath='{.items[0].spec.containers[0].image}'; echo
```

```bash
cd /opt/github-gitcode-pr-src-bot0-studio
sudo tar xzf /opt/github-gitcode-pr-bot0.tgz -C /opt/github-gitcode-pr-src-bot0-studio

export BUILD_ID="v1-$(date +%Y%m%d-%H%M%S)"
# 方式 1：studio 专用脚本（已加 IMAGE_NAME=bot0-gitcode-sync-studio）
bash bot0/scripts/build-image-studio.sh
# 方式 2：手动指定
# export IMAGE_NAME=bot0-gitcode-sync-studio
# export DEPLOYMENT_NAME=bot0-gitcode-sync-studio
# export LISTEN_PORT=8083
# bash bot0/scripts/build-image.sh
# 必须用脚本输出的 tag，不要自己改 studio 后缀
export BOT0_IMAGE="bot0-gitcode-sync-studio:${BUILD_ID}"
docker images | grep bot0-gitcode-sync-studio   # 确认存在
docker save "${BOT0_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT0_IMAGE}|g" \
  bot0/deploy/bot0-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot0-gitcode-sync-studio
kubectl -n prow rollout status deployment/bot0-gitcode-sync-studio
kubectl -n prow get pod -l app=bot0-gitcode-sync-studio \
  -o jsonpath='{.items[0].spec.containers[0].image}'; echo
```

只改配置时：

```bash
kubectl -n prow create configmap bot0-env \
  --from-env-file=/opt/prowx-deploy/bot0.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot0-gitcode-sync
```

```bash
kubectl -n prow create configmap bot0-studio-env \
  --from-env-file=/opt/prowx-deploy/bot0-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot0-gitcode-sync-studio
```

**幂等状态与 git 缓存**在 PVC `/data/bot0` 中，滚动升级不会丢失（只要不删 PVC）。

---



## 12. 与 Bot 1 / Bot 2 的关系


| 项目         | Bot 0                       | Bot 1                  | Bot 2                  |
| ---------- | --------------------------- | ---------------------- | ---------------------- |
| 命名空间       | `prow`                      | `prow`                 | `prow`                 |
| replicas   | **必须 1**                    | **必须 1**               | **必须 1**               |
| 方向         | GitCode → GitHub 分支         | GitHub → GitCode MR    | GitCode CI → GitHub 评论 |
| 对外 Ingress | **必须**（GitCode Webhook）     | **必须**（GitHub Webhook） | 默认不需要                  |
| 持久化        | PVC `bot0-data`             | PVC `bot1-data`        | PVC `bot2-data`        |
| 共用 Secret  | bot0-github-app, 可选 github-token, gitcode-token | 同左                     | 同左                     |


**典型合入链路**：

```text
GitHub PR → Bot 1 镜像 → GitCode MR + CI → 人工/门禁合入 GitCode
    → Bot 0 同步 target_branch 到 GitHub + Close GitHub PR
    → Bot 2 已在合入前完成 CI 回写（合入前阶段）
```

三者互不影响，可同时运行。

---



## 13. 上线检查清单

- [ ] `bot0-gitcode-sync` Pod `1/1 Running`，`/health` 探针通过
- [ ] PVC `bot0-data` 已绑定
- [ ] GitCode Webhook 测试投递成功（202）
- [ ] 合入测试 MR 后 GitHub **target_branch** 与 GitCode 一致
- [ ] Bot 1 来源 MR：GitHub PR 已 **Closed**（非 Merged），且有 Bot 0 评论
- [ ] 原生 GitCode MR：仅同步分支，无 GitHub PR 操作、无报错
- [ ] 重复 webhook 投递：`already_processed`，无重复 push

---



## 14. 常见问题


| 现象                                              | 处理                                                                             |
| ----------------------------------------------- | ------------------------------------------------------------------------------ |
| GitCode Webhook 401                             | `GITCODE_WEBHOOK_SECRET` 与 GitCode 后台不一致；或请求未带 `X-Gitcode-Token`               |
| Webhook 202 后 GitHub 未更新                        | 看 `kubectl logs` 中 `github push failed`；检查 PAT push 权限                         |
| `no_github_mapping`                             | `BOT_MIRROR_MAP` 未包含该 GitCode 仓；或 legacy 模式未设 `BOT0_DEFAULT_GITHUB_REPO`       |
| GitHub 分支领先 GitCode                             | 确认 `BOT0_FORCE_PUSH=true`                                                      |
| 重复 push / 重复关 PR                                | 是否 `replicas > 1`；或 PVC 未挂载                                                    |
| 与 Bot 1 `/webhook` 冲突                           | 使用 `/bot0/gitcode/webhook`（§8a）                                                  |
| CrashLoop `ValueError: token` / auth 失败        | 检查 `bot0-github-app` 是否挂载；日志应出现 `github auth=app ... (openjiuwen-release-bot)`；无 App 时确认 `bot0-github-token` 与 `GITHUB_TOKEN_FILE` |
| ImagePullBackOff                                | 多节点未 push 镜像到仓库                                                                |
| 关 PR 失败但分支已同步                                   | 正常：同步成功优先；查日志 `WARN: Bot0 failed to close GitHub PR`                           |
| Merge API 405 / `Merge commits are not allowed` | 查 `allow_*_merge`；设 `BOT0_GITHUB_PR_MERGE_METHOD=rebase`（或 squash/merge 与仓库一致） |
| Merge API `mergeable_state: blocked`            | ruleset / CI 未满足；org admin token 可 bypass，或先跑绿 checks                          |


---



## 15. 不用 K8s 时（单机 systemd，可选）

```bash
cd /opt/github-gitcode-pr-src
pip install -e GitCode-API -e bot0
export PYTHONPATH=/opt/github-gitcode-pr-src
export ENV_FILE=/opt/prowx-deploy/bot0.env
export BOT0_DATA_DIR=/var/lib/bot0
python -m bot0_gitcode_sync serve
```

生产更推荐 K8s + PVC + 探针，与 Bot 1 运维方式一致。