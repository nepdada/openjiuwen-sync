# Bot 4 — Ubuntu + Kubernetes（studio 优先）

Bot4 把满足 CLA 条件的 **GitCode open PR** 搬到 GitHub（fork branch `sync/pr-{n}`）。
不做历史 backfill / 全仓 poll。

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
- `bot0-gitcode-token`：`token`（或等价 GitCode PAT secret）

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

在**开发机**重新打包并上传最新 Bot4：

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

然后在源码目录重建镜像并滚动更新（脚本会打印真实 tag，形如 `bot4-pr-sync-studio:20260724-123456`；**不要**字面写 `TAG`）：

```bash
cd /opt/github-gitcode-pr-src-bot4-studio   # 或 /opt/github-gitcode-pr-src
bash bot4/scripts/build-image-studio.sh
# 脚本结束会打印：export BOT4_IMAGE=bot4-pr-sync-studio:<BUILD_ID>
# 也可手动：
# export BUILD_ID=20260724-123456   # 用脚本输出的那个时间戳
# export BOT4_IMAGE="bot4-pr-sync-studio:${BUILD_ID}"

docker save "${BOT4_IMAGE}" | sudo k3s ctr images import -
kubectl -n prow set image deployment/bot4-pr-sync-studio bot4="${BOT4_IMAGE}"
kubectl -n prow rollout status deployment/bot4-pr-sync-studio
```

若刚才已经 build 成功但忘了记下 tag：

```bash
docker images 'bot4-pr-sync-studio' --format '{{.Repository}}:{{.Tag}}' | head
# 选最新一行，例如 bot4-pr-sync-studio:20260724-121530
docker save bot4-pr-sync-studio:20260724-121530 | sudo k3s ctr images import -
```



```bash
kubectl -n prow logs -f deployment/bot4-pr-sync-studio
```

## 联调注意

- Bot1 必须已部署含 `bot4_sync_filter` 的版本，否则会镜像 Bot4 创建的 GitHub PR。
- Bot0 必须已识别 `bot4-pr-sync-meta`，合入时走收尾而不是 native export。
- Bot2 通过只读挂载 `bot4-data`（`BOT4_STATE_FILE`）发现 Bot4 同步的 GitCode MR；也可通过 webhook / PR body meta 反查。

