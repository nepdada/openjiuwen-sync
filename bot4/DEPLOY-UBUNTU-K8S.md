# Bot 4 — Ubuntu + Kubernetes（studio 优先）

Bot4 把满足 CLA 条件的 **GitCode open PR** 搬到 GitHub（fork branch `sync/pr-{n}`）。
不做历史 backfill / 全仓 poll。

## 前置

- 独立 GitHub App（sync bot）：Contents / Pull requests / Issues write
- `GITHUB_FORK_TOKEN`：推 fork 仓库分支（与 Bot0 相同）
- GitCode webhook secret（可与 Bot0 共用 `bot0-webhook`）
- `BOT_MIRROR_MAP` 含 fork：`upstream@fork:gitcode`

## Studio 快速部署

1. 准备 env：

```bash
sudo cp bot4/bot4-studio.env.example /opt/prowx-deploy/bot4-studio.env
# 编辑 BOT_MIRROR_MAP（建议只挂 test-sync）
kubectl -n prow create configmap bot4-studio-env \
  --from-env-file=/opt/prowx-deploy/bot4-studio.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

2. 准备 Secret（示例名）：

- `bot4-studio-github-app`：`app-id` / `installation-id` / `account` / `private-key.pem`
- `github-fork-token`：`token`
- `bot0-webhook`：`secret`（GitCode）
- `bot0-gitcode-token`：`token`（或等价 GitCode PAT secret）

3. 构建并导入镜像：

```bash
./bot4/scripts/build-image-studio.sh
# 按脚本输出 docker save | k3s ctr images import
```

4. 应用 Deployment / Ingress：

```bash
export BOT4_IMAGE=bot4-pr-sync-studio:TAG
sed "s|REPLACE_ME_IMAGE|${BOT4_IMAGE}|g" bot4/deploy/bot4-deploy-studio.yaml | kubectl apply -f -

export NIPIO_HOST="${PUBLIC_IP}.nip.io"
sed -e "s|REPLACE_ME_NIPIO_HOST|${NIPIO_HOST}|g" \
    -e "s|REPLACE_ME_INGRESS_CLASS|${INGRESS_CLASS}|g" \
    -e "s|REPLACE_ME_CLUSTER_ISSUER|${CLUSTER_ISSUER}|g" \
    bot4/deploy/nipio/ingress-bot4-studio-shared-path.yaml | kubectl apply -f -
```

5. 在 GitCode `test-sync` 配置 webhook：

`https://${NIPIO_HOST}/bot4-studio/gitcode/webhook`

触发：Merge Request / Pull Request 事件。

## 更新代码（与 Bot1 类似）

```bash
./bot4/scripts/build-image-studio.sh
docker save bot4-pr-sync-studio:TAG | sudo k3s ctr images import -
kubectl -n prow set image deployment/bot4-pr-sync-studio bot4=bot4-pr-sync-studio:TAG
kubectl -n prow rollout status deployment/bot4-pr-sync-studio
```

## 联调注意

- Bot1 必须已部署含 `bot4_sync_filter` 的版本，否则会镜像 Bot4 创建的 GitHub PR。
- Bot0 必须已识别 `bot4-pr-sync-meta`，合入时走收尾而不是 native export。
- Bot2 通过 GitHub PR body 的 bot4 meta 做评论映射（无需 Bot1 state）。
