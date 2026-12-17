# little-c-cat-rsi

业务无关、独立立项的 **RSI（Recursive Self-Improvement）控制平面与评测基座**。

业务方只需交付三样东西：**产物怎么跑**、**可以改哪里（`mutable`）**、**什么算对（评测器与数据切分）**；基座负责版本隔离、容器/外部沙箱执行、强校验打分、晋级门禁、留出防过拟合、运行记录与崩溃续跑。

---

## 核心特性

- **严格 8 阶段循环**：`select → improve → validate → build → evaluate_dev → gate → evaluate_holdout → record_promote`（`holdout` 仅在 `dev` gate 通过后执行，防止留出集泄漏）。
- **结构级硬隔离（M1）**：
  - 独立托管 git 仓库（`.rsi/artifact.git`）与候选 `git worktree`，真实 `git diff` / `--ignored` / symlink 逃逸 / 意外 commit 校验。
  - 冻结 Docker 评测容器强制 `--network none`、`--read-only`、CPU/内存/PID 上限、宿主机 `0600` 分片暂存、容器内 UID 降权至 `nobody (65534)`，`build`/`smoke` 全程无权执行。
  - 宿主机强制校验退出码、`score.json` schema v1、分值区间、`NaN/Inf` 拦截、重复次数一致、逐条加权汇总重算与 `case_id` 漂移检测。
- **可插拔改进者（Improver）**：
  - `mock`：确定性脚本化改进者（零成本 CI 与 M0/M1 验收）。
  - `antigravity`：对接 Antigravity CLI（`agy -p ... --output-format json`）。
  - `piagent`：对接 Pi Agent（`@mariozechner/pi-coding-agent`，`pi --mode json`），原生支持任意 **OpenAI 兼容端点**，凭据仅走 `.env` / 环境变量，所有 `trace.jsonl` 自动脱敏。
- **三种进化算法**：
  - `hill_climb`：单候选严格提升爬山。
  - `harness2`（arXiv:2610.14224）：**Task-Level（Propose × K → Probe(dev) → Compose 对比合成 + 单调回退）** + **Harnessing-Level（持久化 `.rsi/EXPERIENCE.md` 跨轮次经验沉淀）**。
  - `gepa`（Genetic-Pareto Reflective Evolution）：持久化 **Pareto 前沿池（`.rsi/gepa_pool.json`）** + 按领先切片覆盖度加权抽样父代 + **Reflective Minibatch 变异** + **互补前沿 System-Aware Crossover 杂交**（仅当突破全局冠军门禁时才触发 `holdout`）。
- **ACE 经验记忆**（Agentic Context Engineering, arXiv:2510.04618）：`evolve.yaml` 的 `memory.ace` 打开后，在 `.rsi/ace/playbook.json` 维护带 `id` / 分区 / `helpful` / `harmful` 计数的条目。Generator 读入活跃条目，Reflector 分开记录成功与失败，Curator 只提交增量 delta，由确定性合并写入，避免整本重写。默认 `enabled: false`，旧配置行为不变；`reflector: llm` 且未注入模型时回退到离线提取。
- **崩溃续跑与确定性重放**：SQLite（WAL）+ 只追加 `ledger.jsonl` 双写，阶段 checkpoint 支持 `SIGKILL` 中断后续跑，`ledger.jsonl` 可确定性重放当前冠军。

---

## 目录结构

```text
little-c-cat-rsi/
├── packages/
│   ├── rsi-eval/                 # 零第三方依赖评测 SDK（直接装入业务冻结评测镜像）
│   └── rsi-core/                 # 控制平面：CLI、契约、版本、Runner、Gate、Ledger、Algo、Improver
├── examples/
│   └── toy/log_parse/            # 内置玩具业务（M0/M1 验收载体）
├── adapters/
│   └── workbuddy_bench/          # M2 真实基准适配器：Pi Agent + Harness² + Tencent WorkBuddy Bench
├── docs/superpowers/
│   ├── specs/                    # M0-M1 与 M2 设计文档
│   └── plans/                    # 实现计划
└── tests/
    ├── unit/                     # 单元测试
    ├── integration/              # M0 20 轮闭环 & SIGKILL 续跑真容器验收
    └── security/                 # M1 越界拦截、rubric 偷读拦截 & 三个坏适配器拒绝验收
```

---

## 环境准备

需要 **WSL 2 / Linux**、**Python 3.12+**、**[uv](https://docs.astral.sh/uv/)** 与 **Docker**。

```bash
# 1. 同步 Python 3.12 依赖
uv sync --all-packages

# 2. 配置本地模型凭据（.env 已被 gitignore，绝不入库）
cp .env.example .env
chmod 600 .env
# 编辑 .env 填入你的 MODEL_BASE_URL / MODEL_API_KEY / MODEL_NAME
```

`.env` 示例（OpenAI 兼容格式）：

```env
MODEL_BASE_URL=https://tokenlink.woa.com/openapi/v1
MODEL_API_KEY=your-real-api-key
MODEL_NAME=hy4
```

---

## 快速开始

### 1. 跑通内置玩具业务（M0 + M1）

```bash
# 构建冻结评测镜像
docker build -f examples/toy/log_parse/eval/Dockerfile -t rsi-eval-logparse:2026.12.13 .

# 校验契约、空转基线、跑一轮
uv run rsi validate --adapter examples/toy/log_parse
uv run rsi baseline --adapter examples/toy/log_parse
uv run rsi run --adapter examples/toy/log_parse --rounds 1
uv run rsi status --adapter examples/toy/log_parse

# 运行全部单元测试 + M0 集成验收 + M1 安全隔离验收
uv run pytest tests/ -v
```

### 2. 在 WorkBuddy Bench 上复现 Pi Agent + Harness²（M2）

```bash
# 1) 在宿主机安装 Pi Agent CLI（需要 Node 22+）
npm install -g @mariozechner/pi-coding-agent

# 2) 构建 WorkBuddy Bench v3 split-mount 镜像（只读挂入任务容器 /opt/pi-agent）
docker build -f adapters/workbuddy_bench/eval/Dockerfile.pi-mount -t pi-agent-mount:local .

# 3) 拉取 Tencent/workbuddy-bench 与 Code 数据集
git clone https://github.com/Tencent/workbuddy-bench ~/projects/workbuddy-bench
cd ~/projects/workbuddy-bench && uv sync && ./scripts/dataset/fetch-dataset.sh code

# 4) 分层抽取 Code 16 题切片（12 dev / 4 holdout，seed=42）
cd ~/projects/little-c-cat-rsi
uv run python adapters/workbuddy_bench/scripts/prepare_subset.py \
  --tasks-root ~/projects/workbuddy-bench/datasets/wb-bench-code-v1.0/tasks \
  --dev-size 12 --holdout-size 4 --seed 42

# 5) 加载 .env 并运行 Baseline + Harness² 进化
set -a && source .env && set +a
export WB_BENCH_ROOT=~/projects/workbuddy-bench
uv run rsi validate --adapter adapters/workbuddy_bench
uv run rsi baseline --adapter adapters/workbuddy_bench
uv run rsi run --adapter adapters/workbuddy_bench --rounds 3
uv run rsi report --adapter adapters/workbuddy_bench
```

---

## CLI 速查

| 命令 | 说明 |
| --- | --- |
| `rsi new-adapter <dir>` | 生成新业务适配器骨架 |
| `rsi init --adapter <dir>` | 初始化 `.rsi/artifact.git` 与 `ledger.db` |
| `rsi validate --adapter <dir>` | 校验 `adapter.yaml` 与 `evolve.yaml`（支持 `--export-schemas <dir>`） |
| `rsi baseline --adapter <dir>` | 空转评测基线（不调改进者） |
| `rsi run --adapter <dir> [--rounds N] [--policy policy.yaml]` | 运行改进循环（支持中断续跑与全局防作弊策略） |
| `rsi status --adapter <dir>` | 查看当前轮次、晋级数、冠军与花费 |
| `rsi promote --adapter <dir> --round <id>` | 手动晋级指定轮次为冠军（同步更新 ledger 与 tag） |
| `rsi report --adapter <dir>` | 输出完整 JSON 运行报告与重放冠军 |
| `rsi overseer --adapter <dir> [--json] [--save]` | 外圈巡检：检测连续无晋级平台期、过拟合与作弊告警 |
| `rsi serve --adapter <dir> [--port 8765]` | 启动只读 FastAPI + SSE 看板服务（前端源码位于 `web/`） |

---

## 防作弊与网络安全策略（白名单 / 黑名单 / 全局策略）

为防止 Agent 在改进或评测阶段利用网络下载原始数据集或硬编码题目，基座内置两层可配置防作弊策略（支持在 `evolve.yaml` 配置，也可通过 `--policy policy.yaml` 传入全局只读策略，见 `policy.example.yaml`）：

- **优先级**：`blocklist > allowlist > default_action`（推荐全局 `default_action: deny`）。
- **只紧不松合并**：全局策略与适配器策略合并时，适配器只能追加黑名单或收窄白名单，无法解除全局黑名单或放宽全局 `deny`。
- **宿主机策略代理（`PolicyProxyServer`）**：每轮自动拉起本地受控 HTTP 代理（环境变量 `RSI_POLICY_PROXY_URL`），按 `host + method + path` 校验请求、拒绝 `CONNECT` 任意隧道、在宿主机自动注入 `Authorization`（API Key 不进容器），所有访问写入 `.rsi/runs/<round_id>/proxy_audit.jsonl`。当 `on_violation: reject_round` 时，任何越权联网尝试直接将本轮判为 `cheat_detected`。
- **静态 Diff 防作弊门禁（`diff_guard`）**：在 `validate` 阶段扫描候选改动内容，命中 `blocked_patterns` 直接拦截并记 `cheat_detected`。
