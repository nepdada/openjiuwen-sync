# Ubuntu 远程 K8s 部署 Bot 2（GitCode CI 结果 → GitHub PR 回写）

面向：**已有 Kubernetes**（与 Bot 0 / Bot 1 同一套集群）、**不想在服务器上 git merge**，用 **拷贝目录 + 构建镜像** 上线 Bot 2 轮询服务。

Bot 2 **默认轮询模式**，**不需要** 公网 Ingress（除非改用 webhook 模式，见 §8）。与 Bot 1 共用 `prow` 命名空间、`github-token` / `gitcode-token` Secret 与 `prow-config` ConfigMap。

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



## 1. 架构：单 Pod 轮询 + 持久卷

```text
GitCode 镜像仓 (Bot 1 创建的 MR)
        │  API 轮询 (每 BOT2_POLL_INTERVAL_SECONDS)
        ▼
K8s namespace: prow
  ├── Deployment bot2-ci-writeback   replicas: 1  （不要扩多副本）
  │     └── Pod :8081  /health  （探针；非 webhook 入口）
  ├── PVC bot2-data  → /data/bot2  (去重 + pending 重试)
  ├── Secret github-token, gitcode-token  （与 Bot 1 共用）
  └── ConfigMap config (prow-config), bot2-env (可选)
        │
        ▼
GitHub 源仓 PR  ← 评论 / 标签 / Check Run
```

- **replicas 必须 1**：去重与 pending 队列在本地 JSON，多 Pod 会重复回写。
- **无需 Ingress**：生产默认 `CMD poll`；仅 ClusterIP + 探针即可。
- 与 Bot 1 **共用** Token Secret 与 `prow-config`，**独立** PVC `bot2-data`。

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



## 8. 对外暴露（可选）



### 8a. 默认：无需 Ingress（推荐）

轮询模式 **不向公网开放端口**。K8s 仅通过 ClusterIP + `/health` 探针监控 Pod。

验证探针：

```bash
kubectl -n prow exec deploy/bot2-ci-writeback -- \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8081/health').read().decode())"
# 期望：{"status":"ok","service":"bot2-ci-writeback","build":"..."}
```



### 8b. Webhook 模式（可选，需改 Deployment）

若希望 GitCode 事件触发即时扫描，将 Deployment 的 `command` 改为 webhook 模式并暴露 Ingress：

```yaml
# 在 bot2-deploy.yaml 的 container 中替换默认 CMD：
command: ["python", "-m", "bot2_ci_writeback", "serve"]
```

然后参照 Bot 1 文档 §8a 创建 Ingress，路径指向 `POST /`（收到 webhook 后执行一次全量扫描）。  
**生产仍建议以轮询为主**，webhook 作为加速手段。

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
# [bot2] health server listening on http://0.0.0.0:8081/health
# [bot2] poller started interval=60.0s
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

cd /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr-bot2.tgz -C /opt/github-gitcode-pr-src

export TAG="v2-$(date +%Y%m%d)"
docker build -f bot2/Dockerfile -t bot2-ci-writeback:${TAG} .
docker save bot2-ci-writeback:${TAG} | k3s ctr images import -
export BOT2_IMAGE="bot2-ci-writeback:${TAG}"
sed "s|REPLACE_ME_IMAGE|${BOT2_IMAGE}|g" bot2/deploy/bot2-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot2-ci-writeback
kubectl -n prow rollout status deployment/bot2-ci-writeback


# 验证：镜像名必须带新 BUILD_ID
kubectl -n prow get pod -l app=bot2-ci-writeback \
  -o jsonpath='{.items[0].spec.containers[0].image}'; echo
```

```bash
cd /opt/github-gitcode-pr-src-bot2-studio
sudo tar xzf /opt/github-gitcode-pr-bot2.tgz -C /opt/github-gitcode-pr-src-bot2-studio

export BUILD_ID="v2-$(date +%Y%m%d-%H%M%S)"
bash bot2/scripts/build-image-studio.sh
export BOT2_IMAGE="bot2-ci-writeback-studio:${BUILD_ID}"
docker save "${BOT2_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT2_IMAGE}|g" \
  bot2/deploy/bot2-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot2-ci-writeback-studio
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

**去重 / pending 状态**在 PVC `/data/bot2` 中，滚动升级不会丢失（只要不删 PVC）。

---



## 11.1 Studio / 测试仓第二实例（可选）

与 Bot 0 studio 同模式：单独 Deployment / PVC / ConfigMap，**复用** `bot2-github-token` / `bot2-gitcode-token`，用窄的 `BOT_MIRROR_MAP` 只盯测试仓。生产 bot2 与 studio **不得**映射同一仓，否则会重复写回。

Studio 默认跑 `serve`（Ingress 收双向 webhook + 低频 reconcile），用于测 GitHub↔GitCode 评论同步。


| 资源             | 生产                         | Studio                                           |
| -------------- | -------------------------- | ------------------------------------------------ |
| Deployment     | `bot2-ci-writeback`        | `bot2-ci-writeback-studio`                       |
| CMD            | `poll`（镜像默认）               | `serve`（deploy YAML 覆盖）                          |
| PVC            | `bot2-data` → `/data/bot2` | `bot2-studio-data` → `/data/bot2-studio`         |
| ConfigMap      | `bot2-env` ← `bot2.env`    | `bot2-studio-env` ← `bot2-studio.env`            |
| Webhook Secret | （可选）                       | `bot2-studio-webhook`（keys: `gitcode`, `github`） |
| 健康检查端口         | 8081                       | 8084                                             |
| Token Secret   | `bot2-*`                   | **复用同一套**                                        |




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

### B. Webhook Secret

```bash
openssl rand -hex 24 | sudo tee /opt/prowx-secrets/bot2-studio-gitcode-webhook-secret
openssl rand -hex 24 | sudo tee /opt/prowx-secrets/bot2-studio-github-webhook-secret

kubectl -n prow create secret generic bot2-studio-webhook \
  --from-literal=gitcode="$(tr -d '[:space:]' < /opt/prowx-secrets/bot2-studio-gitcode-webhook-secret)" \
  --from-literal=github="$(tr -d '[:space:]' < /opt/prowx-secrets/bot2-studio-github-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -
```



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
| 对外 Ingress            | **必须**（GitCode Webhook） | **必须**（GitHub Webhook） | **默认不需要**       |
| 持久化                   | PVC `bot0-data`         | PVC `bot1-data`        | PVC `bot2-data` |


三者可同时运行，互不影响。

---



## 13. 上线检查清单

- [ ] `bot2-ci-writeback` Pod `1/1 Running`，`/health` 探针通过
- [ ] PVC `bot2-data` 已绑定
- [ ] 日志可见 `poller started`
- [ ] Bot 1 已创建镜像 MR 且 CodeArts 产出终态 `ci-successful` / `ci-failed`
- [ ] GitHub PR 出现 Bot 2 回写评论与标签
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