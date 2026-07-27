# Ubuntu 远程 K8s 部署 Bot 1（GitHub PR → GitCode CI 镜像）

面向：**已有 Kubernetes**（与 Bot 0 / Bot 2 同一套集群）、**不想在服务器上 git merge**，用 **拷贝目录 + 构建镜像** 上线 Bot 1 Webhook 服务。

Bot 2 将来可复用本文的命名空间、Secret、镜像构建流程；Bot 2 部署见 `**bot2/DEPLOY-UBUNTU-K8S.md`**。

---

## 0. 上线前须知


| 已具备                                   | 已知限制（可后续迭代）                                           |
| ------------------------------------- | ----------------------------------------------------- |
| 监听 GitHub `pull_request` Webhook      | **必须** 公网 HTTPS；无域名可用 §8a `IP.nip.io` + Let's Encrypt |
| git push 同步 `head_sha` 到 GitCode 镜像分支 | 默认 JSON 状态文件，**仅支持 replicas: 1**（多副本需改存储）             |
| 创建镜像 MR + 触发 CodeArts CI              | Pod 无 PVC 时，重建会丢 `bot1-state.json` 与 git 缓存           |
| `/health` 探针                          | Ingress / 防火墙需放行 Webhook 路径                           |


上线前建议：GitHub PAT 与 GitCode Token 权限足够（读 GitHub 仓、推 GitCode 镜像仓、建 MR）；Webhook Secret 与 GitHub 后台一致。

---



## 1. 架构：单 Pod Webhook + 持久卷

```text
GitHub (pull_request Webhook)
        │ HTTPS
        ▼
Ingress / NodePort / LB
        │
K8s namespace: prow
  ├── Deployment bot1-pr-mirror   replicas: 1  （不要扩多副本）
  │     └── Pod :8080  /webhook
  ├── PVC bot1-data  → /data/bot1  (state + git 缓存)
  ├── PVC bot3-data  → /data/bot3  (只读；Bot3 Issue 映射，镜像 MR 关联 Issue)
  ├── PVC bot4-data  → /data/bot4  (只读；Bot4 PR 映射，正文里 Bot4 同步 PR 链接改写)
  ├── PVC bot0-data  → /data/bot0  (只读；Bot0 native export)
  ├── PVC bot0-studio-data → /data/bot0-studio  (只读；Bot0 studio native export)
  ├── Secret github-token, gitcode-token, bot1-webhook
  └── ConfigMap config (prow-config), bot1-env (可选)
```

- **replicas 必须 1**：当前状态为本地 JSON 文件，多 Pod 会重复处理或写坏状态。
- 与 Bot 0 / Bot 2 **共用** `prow` 命名空间与 `github-token` / `gitcode-token` Secret 即可（路径见下文）。
- 镜像 MR 关联 GitCode Issue 时，Deployment 会只读挂载 `bot3-data`（`BOT3_STATE_FILE=/data/bot3/bot3-issue-state.json`），与 Bot2 读 `bot1-data` 同模式。
- 改写 Bot4 同步出的 GitHub PR 链接时，只读挂载 `bot4-data`（`BOT4_STATE_FILE=/data/bot4/bot4-pr-state.json`）。
- 改写 Bot0 native export 的 GitHub PR 链接时，只读挂载 `bot0-data` 与
  `bot0-studio-data`（`BOT0_STATE_FILES=/data/bot0/bot0-state.json:/data/bot0-studio/bot0-state.json`，
  按顺序查找，先命中先用）。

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

在**开发机**打包 monorepo（Bot 1 依赖 `shared/` + `GitCode-API/` + `bot1/`）：

```bash
cd /path/to/github-gitcode-pr
tar czf github-gitcode-pr.tgz \
  --exclude='bot1/data' \
  --exclude='**/__pycache__' \
  --exclude='**/.pytest_cache' \
  --exclude='GitCode-API/.git' \
  shared GitCode-API bot1
scp github-gitcode-pr.tgz user@YOUR_SERVER:/opt/
```

在**服务器**上：

```bash
sudo mkdir -p /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr.tgz -C /opt/github-gitcode-pr-src
cd /opt/github-gitcode-pr-src
```

---



## 4. 准备凭据

```bash
sudo mkdir -p /opt/prowx-secrets
sudo chmod 700 /opt/prowx-secrets
```


| 文件                          | Bot 1 用途                                       |
| --------------------------- | ---------------------------------------------- |
| `openjiuwen-mirror-bot.pem` | **推荐** GitHub App 私钥（与 bot2/bot3 的 App **不同**） |
| `bot1-github-app-id` 等      | App ID / Installation ID（见下方）                  |
| `github-token`              | PAT **回退**（未配 App 时）；配了 App 可不需要               |
| `gitcode-token`             | GitCode API + `git push`                       |
| `github-webhook-secret`     | 与 GitHub Webhook 配置中的 Secret 一致                |




### 4.1 GitHub App（推荐，替代 PAT）

Bot 1 使用 **openjiuwen-mirror-bot** App，**不要**挂载 bot2/bot3 的 `bot2-studio-github-app` / `openjiuwen-ai-bot.pem`。

**App 权限建议：** Contents = Read；Pull requests = Read&Write；Commit statuses（或 Checks）= Read；Metadata = Read。安装到映射的 GitHub org（如 `openJiuwen-ai`）。

```bash
# PEM 已在服务器：/opt/prowx-secrets/openjiuwen-mirror-bot.pem
echo -n 'YOUR_APP_ID' | sudo tee /opt/prowx-secrets/bot1-github-app-id
echo -n 'YOUR_INSTALLATION_ID' | sudo tee /opt/prowx-secrets/bot1-github-app-installation-id
# 或不用 installation-id，改写 org：
# echo -n 'openJiuwen-ai' | sudo tee /opt/prowx-secrets/bot1-github-app-account

kubectl -n prow create secret generic bot1-github-app \
  --from-literal=app-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot1-github-app-id)" \
  --from-literal=installation-id="$(tr -d '[:space:]' < /opt/prowx-secrets/bot1-github-app-installation-id)" \
  --from-literal=account=openJiuwen-ai \
  --from-file=private-key.pem=/opt/prowx-secrets/openjiuwen-mirror-bot.pem \
  --dry-run=client -o yaml | kubectl apply -f -
```

`installation-id` 与 `account` 二选一即可。启动日志应出现 `github auth=app app_id=... (openjiuwen-mirror-bot; not bot2/bot3 App)`。

### 4.2 Webhook Secret

```bash
sudo nano /opt/prowx-secrets/github-webhook-secret
sudo chmod 600 /opt/prowx-secrets/*
```

---



## 5. 生产配置 bot1.env

```bash
sudo mkdir -p /opt/prowx-deploy
sudo cp /opt/github-gitcode-pr-src/bot1/bot1.env.example /opt/prowx-deploy/bot1.env
sudo nano /opt/prowx-deploy/bot1.env
```

必改项示例：

```bash
# 生产仓；测试仓交给 bot1-studio，勿与 studio 的 BOT_MIRROR_MAP 重叠
BOT_MIRROR_MAP=openJiuwen-ai/agent-core:openJiuwen/agent-core
CODEARTS_TEST_ENV=ci
# 华为云流水线已监听 MR 创建时保持 0（默认，无需 request_test）
BOT1_TRIGGER_CODEARTS_CI=0
BOT1_DATA_DIR=/data/bot1
GITHUB_WEBHOOK_SECRET=与GitHub后台一致
# 若共用 prow-config ConfigMap，可不写 OWNER/REPO，只保留：
PROW_CONFIG=/config/config.yaml
```

**不要**在 `bot1.env` 里写明文 token（Pod 内用挂载文件，见第 7 节）。测试仓请用 §11.1 Studio。

---



## 6. 构建镜像并导入集群

构建上下文为 **仓库根目录**（不是 `bot1/` 子目录）：

```bash
cd /opt/github-gitcode-pr-src
export TAG="v1-$(date +%Y%m%d)"

export BUILD_ID="$(date +%Y%m%d-%H%M%S)"
docker build --no-cache -f bot1/Dockerfile \
  --build-arg BOT1_BUILD_ID="${BUILD_ID}" \
  -t "bot1-pr-mirror:${BUILD_ID}" .
export BOT1_IMAGE="bot1-pr-mirror:${BUILD_ID}"
# 或：bash bot1/scripts/build-image.sh
```



### 6a. 单节点 / k3s（镜像只在本地）

```bash
docker save bot1-pr-mirror:${TAG} | sudo k3s ctr images import -
export BOT1_IMAGE="bot1-pr-mirror:${TAG}"
```



### 6b. 多节点集群（推送到仓库）

```bash
export REGISTRY="docker.io/YOUR_USER"
docker tag bot1-pr-mirror:${TAG} ${REGISTRY}/bot1-pr-mirror:${TAG}
docker push ${REGISTRY}/bot1-pr-mirror:${TAG}
export BOT1_IMAGE="${REGISTRY}/bot1-pr-mirror:${TAG}"
```

---



## 7. 安装 K8s 对象

若 Bot 0 / Bot 2 已部署，**跳过** 7.1–7.4 中已存在的资源，只补 Bot 1 部分。

```bash
cd /opt/github-gitcode-pr-src

# 7.1 命名空间（与 Bot 0 / Bot 2 共用 prow）
kubectl create namespace prow --dry-run=client -o yaml | kubectl apply -f -

# 7.2 Token Secret（若已存在可跳过；配了 App 后 github PAT 可选）
kubectl -n prow create secret generic bot1-github-token \
  --from-file=token=/opt/prowx-secrets/github-token \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow create secret generic bot1-gitcode-token \
  --from-file=token=/opt/prowx-secrets/gitcode-token \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.2b GitHub App Secret（推荐；见 §4.1，PEM=openjiuwen-mirror-bot.pem）
# kubectl -n prow create secret generic bot1-github-app ...

# 7.3 Webhook Secret
kubectl -n prow create secret generic bot1-webhook \
  --from-literal=secret="$(tr -d '[:space:]' < /opt/prowx-secrets/github-webhook-secret)" \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.4 prow-config ConfigMap（若已有 config 可跳过）
kubectl -n prow create configmap config \
  --from-file=prow-config.yaml=/opt/prowx-deploy/prow-config.yaml \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.5 非敏感环境变量（可选，与 bot1.env 二选一或互补）
kubectl -n prow create configmap bot1-env \
  --from-env-file=/opt/prowx-deploy/bot1.env \
  --dry-run=client -o yaml | kubectl apply -f -

# 7.6 Bot 1 Deployment + PVC + Service
sed "s|REPLACE_ME_IMAGE|${BOT1_IMAGE}|g" bot1/deploy/bot1-deploy.yaml | kubectl apply -f -
```

---



## 8. 暴露 Webhook（GitHub 必须能访问）

集群内 Service 仅为 `ClusterIP`，必须再暴露到公网。  
**没有自有域名、只有公网 IP 时，推荐 §8a（nip.io + Let's Encrypt HTTPS）**。

前提（§8a / §8b 共用）：

- 服务器有 **公网 IPv4**（记为 `PUBLIC_IP`）
- 云安全组 / 本机防火墙放行 **80、443** 入站
- GitHub 能访问 `http(s)://PUBLIC_IP`（非公网 IP 不适用）

---



### 8a. nip.io + HTTPS（无自有域名，推荐）

[nip.io](https://nip.io) 会把 `203.0.113.10.nip.io` 解析到 `203.0.113.10`，从而用 Let's Encrypt 申请**浏览器和 GitHub 均信任**的证书，无需购买域名。

#### 8a.1 确认主机名可解析

```bash
export PUBLIC_IP=203.0.113.10          # ← 改成你的公网 IP
export NIPIO_HOST="${PUBLIC_IP}.nip.io"

dig +short "${NIPIO_HOST}"
# 期望输出包含 PUBLIC_IP

curl -sS "http://${NIPIO_HOST}/" -o /dev/null -w "%{http_code}\n" || true
# 尚未配置 Ingress 时可能是 404/502，属正常；关键是能连上 80 端口
```

备用：若 nip.io 在你网络环境解析不稳定，可改用 `sslip.io`，主机名为 `203-0-113-10.sslip.io`（把 IP 中的 `.` 换成 `-`），下文 `NIPIO_HOST` 换成对应主机名即可。

#### 8a.2 安装 Ingress Controller（若集群还没有）

**k3s 默认自带 Traefik**，一般可跳过安装，使用：

```bash
export INGRESS_CLASS=traefik
kubectl get ingressclass
```

**其他集群（推荐 nginx）**：

```bash
export INGRESS_CLASS=nginx
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/controller-v1.11.3/deploy/static/provider/cloud/deploy.yaml
kubectl -n ingress-nginx wait --for=condition=ready pod -l app.kubernetes.io/component=controller --timeout=300s
```

确认 Ingress Controller 的 Service 已占用节点 80/443（或云 LB 已映射到节点）。

#### 8a.3 安装 cert-manager

```bash
kubectl apply -f https://github.com/cert-manager/cert-manager/releases/download/v1.14.5/cert-manager.yaml
kubectl -n cert-manager wait --for=condition=ready pod -l app.kubernetes.io/instance=cert-manager --timeout=300s
```



#### 8a.4 创建 Let's Encrypt 签发者

先填 **能收信的邮箱**（证书到期提醒用）：

```bash
export ACME_EMAIL=ops@example.com      # ← 改成你的邮箱
cd /opt/github-gitcode-pr-src

# 首次建议用 staging，确认流程通了再换 prod
export CLUSTER_ISSUER=letsencrypt-staging
sed -e "s|REPLACE_ME_ACME_EMAIL|${ACME_EMAIL}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    bot1/deploy/nipio/clusterissuer-letsencrypt-staging.yaml | kubectl apply -f -

# 验证无误后，再申请正式证书：
# export CLUSTER_ISSUER=letsencrypt-prod
# sed -e "s|REPLACE_ME_ACME_EMAIL|${ACME_EMAIL}|g" \
#     -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
#     bot1/deploy/nipio/clusterissuer-letsencrypt.yaml | kubectl apply -f -
```



#### 8a.5 创建 Ingress（自动申请 TLS 证书）

```bash
cd /opt/github-gitcode-pr-src

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot1/deploy/nipio/ingress-bot1.yaml | kubectl apply -f -
```

等待证书签发（通常 1–3 分钟）：

```bash
kubectl -n prow get ingress bot1-webhook
kubectl -n prow describe ingress bot1-webhook
kubectl -n prow get certificate bot1-webhook-tls
kubectl -n cert-manager logs deploy/cert-manager --tail=50
```

证书 `READY=True` 后自测：

```bash
curl -sS "https://${NIPIO_HOST}/health"
# 期望：{"status":"ok","service":"bot1-pr-mirror"}

# staging 证书 curl 需 -k；prod 证书不需要 -k
```

**GitHub Webhook Payload URL**（§9 照填）：

```text
https://${NIPIO_HOST}/webhook
```

示例：`https://203.0.113.10.nip.io/webhook`

#### 8a.6 常见问题（nip.io + cert-manager）


| 现象                           | 处理                                                                                        |
| ---------------------------- | ----------------------------------------------------------------------------------------- |
| Certificate 一直 `READY=False` | `kubectl -n prow describe certificate bot1-webhook-tls`；多为 80 端口未公网可达或 `INGRESS_CLASS` 填错 |
| HTTP-01 challenge 失败         | 确认 `dig ${NIPIO_HOST}` 解析到本机公网 IP；云安全组放行 80                                               |
| k3s Traefik 不签发              | 确认 `ingressClassName: traefik` 与 `kubectl get ingressclass` 一致                            |
| 换 staging → prod             | 改 `CLUSTER_ISSUER` 重新 apply Ingress，或删 Secret `bot1-webhook-tls` 后重建                      |
| Let's Encrypt 限流             | 先用 `letsencrypt-staging`，不要反复删建 prod 证书                                                   |


---



### 8b. 自有域名 + Ingress（有域名时）

若你已有域名，把 A 记录指到 `PUBLIC_IP`，将 §8a.5 中的 `NIPIO_HOST` 换成 `bot1-webhook.yourdomain.com`，其余步骤相同。

仓库内模板：`bot1/deploy/nipio/ingress-bot1.yaml`（替换 `REPLACE_ME_NIPIO_HOST` 即可）。

GitHub Webhook URL：`https://bot1-webhook.yourdomain.com/webhook`

---



### 8c. NodePort + HTTP（仅临时调试）

无 HTTPS，GitHub 需勾选 **Disable SSL verification**，不适合生产。

```bash
kubectl -n prow patch svc bot1-pr-mirror -p '{"spec":{"type":"NodePort"}}'
kubectl -n prow get svc bot1-pr-mirror
# Payload URL: http://PUBLIC_IP:<NodePort>/webhook
```

---



## 9. 配置 GitHub Webhook

在 **GitHub 源仓库**（或 Organization Webhook）：


| 项            | 值                                                    |
| ------------ | ---------------------------------------------------- |
| Payload URL  | `https://<PUBLIC_IP>.nip.io/webhook`（§8a）或你的正式域名     |
| Content type | `application/json`                                   |
| Secret       | 与 `bot1-webhook` Secret / `GITHUB_WEBHOOK_SECRET` 一致 |
| Events       | **Pull requests**                                    |


**投递成功判定**：Bot 1 收到 `pull_request` 后会**立即返回** `202 Accepted`（几毫秒内），实际 `git push` / 建 MR / 触发 CI 在后台执行（可能 1–5 分钟）。  
GitHub **ping** 成功只说明 HTTPS 通了；**PR 投递**应看到 **202**（不是 502）。同步结果请看 `kubectl logs` 和 GitCode 镜像仓。

---



## 10. 验证 Bot 1 已运行

```bash
kubectl -n prow get pods -l app=bot1-pr-mirror -w
# 期望：1/1 Running

kubectl -n prow logs deployment/bot1-pr-mirror --tail=50
# 期望：[bot1] listening on http://0.0.0.0:8080/webhook

kubectl -n prow exec deploy/bot1-pr-mirror -- \
  python -m bot1_pr_mirror query
```

在 GitHub 打开或更新一个 PR，观察日志：

```bash
kubectl -n prow logs -f deployment/bot1-pr-mirror | grep -E 'bot1|synced|created mirror'
```

检查 GitCode 镜像仓是否出现 `github-pr-<n>-<sha7>` 分支与新 MR。

---



## 11. 更新版本

```bash
# harmonyos@HarmonyOSs-Mac-mini github-gitcode-pr
tar czf github-gitcode-pr.tgz shared GitCode-API bot1
scp github-gitcode-pr.tgz root@111.119.247.215:/opt/

cd /opt/github-gitcode-pr-src
sudo tar xzf /opt/github-gitcode-pr.tgz -C /opt/github-gitcode-pr-src --strip-components=0
# 重新 scp/rsync 源码后：
export TAG="v2-$(date +%Y%m%d)"
docker build -f bot1/Dockerfile -t bot1-pr-mirror:${TAG} .
docker save bot1-pr-mirror:${TAG} | k3s ctr images import -
export BOT1_IMAGE="bot1-pr-mirror:${TAG}"
sed "s|REPLACE_ME_IMAGE|${BOT1_IMAGE}|g" bot1/deploy/bot1-deploy.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot1-pr-mirror
kubectl -n prow rollout status deployment/bot1-pr-mirror


# 验证：镜像名必须带新 BUILD_ID
kubectl -n prow get pod -l app=bot1-pr-mirror \
  -o jsonpath='{.items[0].spec.containers[0].image}'; echo

```

只改配置时：

```bash
kubectl -n prow create configmap bot1-env \
  --from-env-file=/opt/prowx-deploy/bot1.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot1-pr-mirror
```

**状态与 git 缓存**在 PVC `/data/bot1` 中，滚动升级不会丢失（只要不删 PVC）。

---



## 11.1 Studio / 测试仓第二实例（可选）

与 Bot 0 / Bot 2 studio 同模式：单独 Deployment / ConfigMap / Ingress，**复用** `bot1-github-app`（openjiuwen-mirror-bot）/ 可选 PAT / GitCode tokens / `bot1-webhook`，以及 **同一块 PVC** `bot1-data`（`/data/bot1/bot1-state.json`）。用窄的 `BOT_MIRROR_MAP` 只盯测试仓。生产 bot1 与 studio **不得**映射同一仓，否则会重复建镜像 MR。共用 state 时，写入使用 **flock** 保护整文件 RMW，避免两边并发写丢更新。


| 资源             | 生产                                       | Studio                                |
| -------------- | ---------------------------------------- | ------------------------------------- |
| Deployment     | `bot1-pr-mirror`                         | `bot1-pr-mirror-studio`               |
| PVC            | `bot1-data` → `/data/bot1`               | **共用** `bot1-data` → `/data/bot1`     |
| ConfigMap      | `bot1-env` ← `bot1.env`                  | `bot1-studio-env` ← `bot1-studio.env` |
| Webhook Secret | `bot1-webhook` ← `github-webhook-secret` | **复用同一套** `bot1-webhook`              |
| Ingress host   | `${PUBLIC_IP}.nip.io`                    | `bot1-studio.${PUBLIC_IP}.nip.io`     |
| 健康检查端口         | 8080                                     | 8087                                  |
| Token Secret   | `bot1-*`                                 | **复用同一套**                             |




### A. env（ConfigMap）

编辑 `/opt/prowx-deploy/bot1-studio.env`（模板：`bot1/bot1-studio.env.example`）：

```bash
BOT_MIRROR_MAP=openJiuwen-ai/test-sync:openJiuwen/test-sync@openjiuwen-sync/bot1-branches-test-sync
BOT1_DATA_DIR=/data/bot1
BOT1_TRIGGER_CODEARTS_CI=0
BOT1_LISTEN_PORT=8087
```

**不要**把 webhook secret 写进 env（会进明文 ConfigMap）。Studio 与生产共用 K8s Secret `bot1-webhook`（来自 `/opt/prowx-secrets/github-webhook-secret`），无需新建。State 也共用，这样能读到旧的 test-sync 镜像映射，且 bot2 仍从同一文件发现新 sync。

```bash
# 生产 bot1.env 先去掉测试仓，再：
kubectl -n prow create configmap bot1-env \
  --from-env-file=/opt/prowx-deploy/bot1.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot1-pr-mirror

kubectl -n prow create configmap bot1-studio-env \
  --from-env-file=/opt/prowx-deploy/bot1-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
```



### B. 构建并 apply Deployment

```bash
# 更新前把代码打包上传到服务器：
# harmonyos@HarmonyOSs-Mac-mini github-gitcode-pr
tar czf github-gitcode-pr.tgz shared GitCode-API bot1
scp github-gitcode-pr.tgz root@111.119.247.215:/opt/

# 在服务器上：
cd /opt/github-gitcode-pr-src-bot1-studio
sudo tar xzf /opt/github-gitcode-pr.tgz -C /opt/github-gitcode-pr-src-bot1-studio

export BUILD_ID="v1-$(date +%Y%m%d-%H%M%S)"
bash bot1/scripts/build-image-studio.sh
export BOT1_IMAGE="bot1-pr-mirror-studio:${BUILD_ID}"
docker images | grep bot1-pr-mirror-studio   # 确认存在
docker save "${BOT1_IMAGE}" | sudo k3s ctr images import -
sed "s|REPLACE_ME_IMAGE|${BOT1_IMAGE}|g" \
  bot1/deploy/bot1-deploy-studio.yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot1-pr-mirror-studio
kubectl -n prow rollout status deployment/bot1-pr-mirror-studio
kubectl -n prow get pod -l app=bot1-pr-mirror-studio \
  -o jsonpath='{.items[0].spec.containers[0].image}'; echo
```



### C. Ingress（独立主机名）

```bash
export PUBLIC_IP=111.119.247.215   # 换成公网 IP
export NIPIO_HOST="bot1-studio.${PUBLIC_IP}.nip.io"
export INGRESS_CLASS=traefik
export CLUSTER_ISSUER=letsencrypt-prod

sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot1/deploy/nipio/ingress-bot1-studio.yaml | kubectl apply -f -

# GitHub webhook: https://${NIPIO_HOST}/webhook
# Health:         https://${NIPIO_HOST}/health
curl -sS "https://${NIPIO_HOST}/health"
```



### D. GitHub Webhook（只绑测试仓）

在 **GitHub** `openJiuwen-ai/test-sync` → Settings → Webhooks：

- Payload URL：`https://bot1-studio.${PUBLIC_IP}.nip.io/webhook`
- Content type：`application/json`
- Secret：与生产相同，即 `/opt/prowx-secrets/github-webhook-secret`（K8s Secret `bot1-webhook`）
- 事件：勾选 **Pull requests**（与生产 bot1 相同）

生产 bot1 的 webhook 继续只服务生产仓；不要把 `test-sync` 也投递给生产 `/webhook`。

### E. 冒烟

在 `openJiuwen-ai/test-sync` 开/更新一个 PR，确认 GitCode 出现镜像分支与 MR；或看 studio 日志：

```bash
kubectl -n prow logs -f deployment/bot1-pr-mirror-studio
```

只改 studio 配置时：

```bash
kubectl -n prow create configmap bot1-studio-env \
  --from-env-file=/opt/prowx-deploy/bot1-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n prow rollout restart deployment/bot1-pr-mirror-studio
```

---



## 12. 与 Bot 0 / Bot 2 的关系


| 项目         | Bot 0                       | Bot 1                  | Bot 2                  |
| ---------- | --------------------------- | ---------------------- | ---------------------- |
| 命名空间       | `prow`                      | `prow`                 | `prow`                 |
| replicas   | **必须 1**                    | **必须 1**               | **必须 1**               |
| 方向         | GitCode → GitHub 分支         | GitHub → GitCode MR    | GitCode CI → GitHub 评论 |
| 对外 Ingress | **必须**（GitCode Webhook）     | **必须**（GitHub Webhook） | 默认不需要                  |
| 持久化        | PVC `bot0-data`             | PVC `bot1-data`        | PVC `bot2-data`        |
| 共用 Secret  | github-token, gitcode-token | 同左                     | 同左                     |


三者互不影响，可同时运行。

---



## 13. 上线检查清单

- [ ] `bot1-pr-mirror` Pod `1/1 Running`，`/health` 探针通过
- [ ] PVC `bot1-data` 已绑定
- [ ] GitHub Webhook 最近投递为绿色 200
- [ ] 测试 PR 在 GitCode 出现 `github-pr-`* 分支与镜像 MR
- [ ] `kubectl logs` 可见 `labeled ... ci-running`（或 `BOT1_TRIGGER_CODEARTS_CI=1` 时 `triggered CodeArts CI`）
- [ ] PR closed 后镜像 MR 关闭、分支清理（见日志 `cleaned`）

---



## 14. 常见问题


| 现象                                                      | 处理                                                                                                 |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| GitHub Webhook SSL 错误                                   | 证书未 READY；或仍在用 staging 证书；检查 §8a.5                                                                 |
| GitHub Webhook 401                                      | `GITHUB_WEBHOOK_SECRET` 与 GitHub 后台不一致                                                             |
| GitHub Webhook **502 Bad Gateway**                      | 旧版同步阻塞 HTTP 未在 10s 内响应；**重建镜像**（含异步 202 修复）后重试；并查 `kubectl logs` 是否有 git/API 报错                    |
| GitHub Webhook 超时 / 202 后无镜像                            | 后台任务失败：看 `kubectl -n prow logs deployment/bot1-pr-mirror` 中 `webhook handler failed`               |
| CrashLoop `Permission denied: /root/check-main-sha.env` | 容器非 root 无法读宿主机路径；更新代码后**重建镜像**并 rollout（见 §11）                                                    |
| CrashLoop `ValueError: token`                           | Secret 未挂载或 `GITHUB_TOKEN_FILE` 路径错误                                                               |
| CrashLoop `GITCODE_OWNER and GITCODE_REPO`              | 在 `bot1-env` ConfigMap 中写明镜像仓，或挂载可用的 `prow-config`                                                 |
| 重复创建 MR                                                 | 是否误设 `replicas > 1`；或 PVC 未挂载导致状态丢失                                                                |
| `Must be a tester of this merge request`                | 默认已跳过 `request_test`（`BOT1_TRIGGER_CODEARTS_CI=0`）；若必须 API 触发则设 `GITCODE_TESTERS` 为 token 账号 login |
| GitHub 无 `ci-running` 但有 CI 结果                          | 旧版把 label 与 `request_test` 绑定；更新镜像后 MR 创建即打 `ci-running`，与 CI 触发方式无关                               |
| git push 403                                            | GitHub/GitCode token 权限不足                                                                          |
| ImagePullBackOff                                        | 多节点未 push 镜像到仓库                                                                                    |


---



## 15. 不用 K8s 时（单机 systemd，可选）

可在服务器直接跑（仍建议 `BOT1_DATA_DIR` 指向持久目录）：

```bash
cd /opt/github-gitcode-pr-src
pip install -e GitCode-API -e bot1
export PYTHONPATH=/opt/github-gitcode-pr-src
export ENV_FILE=/opt/prowx-deploy/bot1.env
export BOT1_DATA_DIR=/var/lib/bot1
python -m bot1_pr_mirror serve
```

生产更推荐 K8s + PVC + 探针。