# Bot 2 — GitCode CI 结果 → GitHub PR 回写

轮询（或 webhook）GitCode CI 镜像仓，从 **GitCode PR 评论区** 识别 CodeArts CI 结果评论（由 `check.py` 写入），将评论回写到对应 GitHub PR（**始终附带 mirror `head_sha`**）。若 `head_sha` 仍与 GitHub PR 一致，同步 `ci-*` 标签并移除 `ci-running`；若已过期，只写评论、**不改动 `ci-running`**，并照常关闭 GitCode 镜像 MR。

**生产部署**（Ubuntu + K8s，与 Bot 1 同集群）见 **[DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md)**。本文侧重开发与配置说明。

依赖仓库根目录的 `shared/` 与 `GitCode-API/`（与 Bot 1 相同布局）。

## 架构

```
┌─────────────────┐     镜像 MR 元数据      ┌──────────────────┐
│  GitCode 镜像仓  │ ──────────────────────► │  Bot 2 Scanner   │
│  (Bot 1 创建)   │  标签 + CI 结果评论      └────────┬─────────┘
└─────────────────┘                                   │
                                                      ▼
                                            ┌──────────────────┐
                                            │  CI 状态解析      │
                                            │  ci-running      │
                                            │  ci-successful   │
                                            │  ci-failed       │
                                            └────────┬─────────┘
                                                     │
                     ┌───────────────────────────────┼───────────────────────────────┐
                     ▼                               ▼                               ▼
            ┌────────────────┐              ┌────────────────┐              ┌────────────────┐
            │ CI 评论识别     │              │ head_sha 校验   │              │ 去重 / 重试队列  │
            │ (check.py 格式) │              └────────────────┘              └────────────────┘
            └────────────────┘
                                                     │
                                                     ▼
                                            ┌──────────────────┐
                                            │ GitHub 回写       │
                                            │ · PR 评论         │
                                            │ · PR 标签         │
                                            │ · Check Run (可选)│
                                            └────────┬─────────┘
                                                     │
                                                     ▼
                                            ┌──────────────────┐
                                            │ 镜像仓清理 (可选)  │
                                            │ 关闭 MR + 删分支   │
                                            └──────────────────┘
```

### 元数据来源（无需手工映射表）

Bot 1 在镜像 MR 描述中嵌入块（Bot 2 直接解析）：

```html
<!-- bot1-mirror-meta -->
github_pr: 123
github_repo: org/repo
head_sha: abc123def456...
base_branch: main
<!-- /bot1-mirror-meta -->
```

### CI 结果来源

CodeArts 流水线通过 [`check.py`](../check.py) 在 **GitCode 镜像 MR** 下创建 HTML 评论（含 `&#9989;SUCCESS` / `&#10060;FAILED` 与「点此跳转」链接），并打上 `ci-successful` / `ci-failed` 标签。

Bot 2 行为：

1. 拉取 GitCode MR **全部评论**
2. 识别 CI 结果评论（排除普通讨论、Bot 1 元数据等）
3. 取 **最新一条** CI 结果评论
4. **原样** 写入 GitHub PR 评论（不加 Bot 2 包装）
5. 同步 `ci-*` 标签到 GitHub PR

识别规则见 `bot2_ci_writeback/scanner/ci_comment.py`（与 `check.py` / `comment.html` 输出格式对齐）。

## 状态机

```mermaid
stateDiagram-v2
    [*] --> ScanMirrorPR
    ScanMirrorPR --> SkipNoMeta: 无 bot1 元数据
    ScanMirrorPR --> SkipNoComment: 无 CI 结果评论
    ScanMirrorPR --> SkipUnknown: 无 ci-* 标签
    ScanMirrorPR --> SkipRunning: ci-running
    ScanMirrorPR --> ValidateSHA: ci-successful / ci-failed

    ValidateSHA --> StaleWriteback: mirror head_sha ≠ GitHub 当前 head
    ValidateSHA --> DedupCheck: SHA 一致

    DedupCheck --> SkipDuplicate: 已回写
    DedupCheck --> Writeback: 新结果
    StaleWriteback --> WritebackStale: 写评论 + head_sha，不改 ci-running

    Writeback --> PendingRetry: GitHub API 失败
    Writeback --> Cleanup: 成功
    WritebackStale --> Cleanup
    PendingRetry --> ValidateSHA: 下次轮询重试

    Cleanup --> Done: 关闭镜像 MR / 删分支
    SkipDuplicate --> [*]
    Done --> [*]
```

## 目录结构

```
bot2/
├── README.md
├── DEPLOY-UBUNTU-K8S.md     # 服务器 / K8s 部署（推荐阅读）
├── Dockerfile
├── bot2.env.example         # 生产环境变量模板
├── .env.example             # 本地开发模板
├── deploy/bot2-deploy.yaml  # K8s Deployment + PVC + Service
├── scripts/build-image.sh
├── pyproject.toml
├── bot2_ci_writeback/
│   ├── __main__.py          # CLI: poll | once | serve
│   ├── config.py
│   ├── metadata.py          # 解析 Bot 1 镜像元数据
│   ├── poller.py            # 轮询主循环
│   ├── webhook.py           # webhook 入口（触发全量扫描）
│   ├── processor.py         # 扫描 → 校验 → 回写 → 清理
│   ├── validator.py         # head_sha 过期校验
│   ├── cleanup.py           # 镜像 MR/分支清理
│   ├── models/
│   │   ├── ci_state.py
│   │   └── writeback.py
│   ├── scanner/
│   │   ├── gitcode_scanner.py
│   │   └── ci_comment.py    # 识别 check.py 产出的 CI 评论
│   ├── writeback/
│   │   ├── github_client.py
│   │   └── github_writeback.py
│   └── state/
│       └── store.py         # 去重 + 失败重试队列
└── tests/
```

## 运行方式概览

| 场景 | 命令 / 入口 |
|------|-------------|
| **生产 K8s** | Deployment 固定 `serve` + Ingress，见 [DEPLOY-UBUNTU-K8S.md](./DEPLOY-UBUNTU-K8S.md) §8 |
| **Studio K8s** | 同能力、独立 Ingress，见同文档 §11.1 |
| **本地开发** | `python -m bot2_ci_writeback poll` 或 `serve` |
| **单次调试** | `python -m bot2_ci_writeback once` |
| **指定镜像 MR** | `python -m bot2_ci_writeback once --gitcode-pr 42` |
| **Webhook（可选）** | `python -m bot2_ci_writeback serve` |

```bash
cd /path/to/github-gitcode-pr
pip install -e GitCode-API -e "bot2[dev]"
export PYTHONPATH=/path/to/github-gitcode-pr
cp bot2/.env.example bot2/.env   # 填写 token 与镜像仓
python -m bot2_ci_writeback poll
```

## 配置

| 变量 | 说明 | 默认 |
|------|------|------|
| `GITHUB_TOKEN` / `GITHUB_TOKEN_FILE` | GitHub API | — |
| `GITCODE_ACCESS_TOKEN` / `GITCODE_TOKEN_FILE` | GitCode API | — |
| `GITCODE_OWNER` / `GITCODE_REPO` | CI 镜像仓 | 需在 env 中配置 `BOT_MIRROR_MAP` |
| `BOT2_DATA_DIR` | 状态目录（去重 + pending） | `data/bot2` |
| `BOT2_POLL_INTERVAL_SECONDS` | 轮询间隔 | `60` |
| `BOT2_WRITEBACK_RETRY_ATTEMPTS` | GitHub 回写重试次数 | `3` |
| `BOT2_PENDING_MAX_ATTEMPTS` | Pending 队列累计失败上限（达限后丢弃） | `10` |
| `BOT2_ENABLE_CHECK_RUN` | 是否创建 GitHub Check Run | `false` |
| `BOT2_ENABLE_CLEANUP` | 回写成功后清理镜像 MR | `true` |
| `BOT2_COMMENT_SYNC_MODE` | 评论过滤：`blacklist` / `whitelist`（见 `shared/gitcode_comments/`） | `blacklist` |

## 审计日志

每次处理输出 JSON 审计字段，例如：

```json
{
  "github_repo": "org/repo",
  "github_pr": 123,
  "head_sha": "abc123...",
  "gitcode_pr_number": 42,
  "ci_status": "ci-successful",
  "stale": false,
  "duplicate": false,
  "writeback_ok": true,
  "cleaned_up": true
}
```

## 测试

```bash
cd bot2
pytest -q
```

## 与 Bot 1 的关系

| Bot | 方向 | 职责 |
|-----|------|------|
| Bot 1 | GitHub → GitCode | 同步 PR、创建镜像 MR、触发 CodeArts CI |
| Bot 2 | GitCode → GitHub | 读取 CI 结果、校验 SHA、回写 GitHub PR |

Bot 2 **不依赖** Bot 1 本地状态文件；仅从镜像 MR 元数据反查 GitHub PR。

## 镜像 MR 评论同步

除 CI 结果回写外，Bot 2 会按增量方式同步镜像 MR 上的**普通讨论评论**到 GitHub PR（见 `processor.py` / `gitcode_scanner.py`）。过滤规则在 **`shared/gitcode_comments/rules.py`**，由 `BOT2_COMMENT_SYNC_MODE` 控制 blacklist/whitelist。调试可用 `python -m bot2_ci_writeback probe-comments`（需指定 GitHub PR 与 GitCode MR），或见 `bot2/scripts/probe_comment_sync.py`。

Bot 0 **仅**为原生 GitCode MR（无 Bot1 metadata）做评论同步；镜像 MR 评论由本 bot 负责。
