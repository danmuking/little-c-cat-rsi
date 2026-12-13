# `little-c-cat-rsi` M2 设计文档：Pi Agent + Harness² + WorkBuddy Bench 复现

- **日期**：2026-12-14
- **状态**：待审阅（Draft）
- **仓库**：`danmuking/little-c-cat-rsi`（WSL 2 `~/projects/little-c-cat-rsi`）
- **目标模型端点**：OpenAI 兼容格式 `https://tokenlink.woa.com/openapi/v1`（完整路径 `https://tokenlink.woa.com/openapi/v1/chat/completions`），模型名 `hy4`，API Key 仅通过本地 `.env`（已 gitignore）注入，绝不入库。

---

## 1. 意图与背景（Intent & Why）

M0–M1 已经把 `little-c-cat-rsi` 的单候选 `hill_climb` 内核与容器硬隔离跑通。本次 M2 目标是完成**首个真实基准复现**：
1. 接入 **Pi Agent（`@mariozechner/pi-coding-agent` / `pi` CLI）** 作为新的 `Improver` 与被测 Agent，通过 OpenAI 兼容 API（`hy4` @ `tokenlink.woa.com`）运行。
2. 接入 **Harness²**（arXiv:2610.14224）双层递归进化算法：**Task-Level（Propose → Probe → Compose）** + **Harnessing-Level（`EXPERIENCE.md` 跨轮次经验沉淀）**。
3. 接入 **Tencent WorkBuddy Bench**（`Tencent/workbuddy-bench`，基于 Harbor 每题独立 Docker 沙箱）作为外部适配器，先在 **Code 子集小切片（16 题：12 dev / 4 holdout）** 上跑通 `baseline` vs `Harness²` 真实复现，验证提分、防过拟合留出与成本可控，再支持一键放开到全量 80 题或其他子集。

---

## 2. 范围、目标、非目标与反目标

### 2.1 目标
1. **`PiAgentImprover`（`rsi.improver.piagent`）**：
   - 在 WSL 2 安装并校验 `pi` CLI（`@mariozechner/pi-coding-agent`）。
   - 支持 OpenAI 兼容端点（`base_url`、`model`、`api_key_env`），运行前自动写入/同步用户级配置（`~/.pi/agent/models.json` 或 `~/.pi/config/models.json` 按已装 `pi` 版本实际路径探测，仅引用环境变量名 `$OPENAI_API_KEY` 或临时环境注入，不落盘明文 Key 到项目仓库）。
   - 支持 `pi --mode json` 无头运行，解析事件流提取最终文本摘要、token 用量与耗时，超时按进程组终止。
2. **`Harness2` 双层递归算法（`rsi.algo.harness2` + `Scheduler` 多候选扩展）**：
   - 解除 M0–M1 的 `candidates_per_round == 1` 硬限制：当 `algo: harness2` 时支持 `candidates_per_round: K`（默认 `K = 3`），同时保留 `hill_climb` 的向后兼容。
   - **Task-Level（Propose → Probe → Compose）**：
     - **Propose**：从当前冠军切出 $K$ 个独立候选 worktree（`<round_id>-cand-1..K`），给每个 Propose 注入不同的探索视角（如规划策略、工具/脚本封装、验证与错误恢复），调用 `Improver` 生成 $K$ 份候选 harness 改动，并逐一过 `validate_mutable_diff` + `build`。
     - **Probe**：对合法的候选在 `dev` 上评测，收集每条候选的 `score.json`、失败码分布以及可选伴生文件 `probe_traces.json`（行为轨迹摘要，**绝不修改冻结的 `score.json` schema v1**，也**绝不触碰 `holdout`**）。
     - **Compose**：在新的合成 worktree（`<round_id>-composed`）中调用 `Improver`（Composer 角色），喂入 $K$ 份候选的 diff、dev 行为对比与失败证据，合成一份不膨胀上下文的最终候选；随后进入标准 `validate → build → evaluate_dev → gate → evaluate_holdout → record_promote`。
   - **Harnessing-Level（Experience Extraction）**：
     - 每轮完成（尤其是 `promote` 或 `overfit` 退回）后，提炼结构化、有证据支撑的经验条目追加到 `.rsi/EXPERIENCE.md`（受控最大长度，超限自动压缩/截断旧条目），并在下一轮的 Propose 与 Compose 上下文中以只读路径传入。
3. **受控外部沙箱评测支持（`evaluate.runner: docker | external_harness`）**：
   - M0–M1 的 `docker` 模式保持默认与完全不变（`network: none` 硬隔离）。
   - 新增 `evaluate.runner: "external_harness"`（专为自身已管理每题独立 Docker 沙箱的外部基准框架设计，如 WorkBuddy Bench / Harbor）：
     - 宿主机调用适配器的 `evaluate.command` 驱动 Harbor 沙箱，仍由 `rsi-core` 强制执行：dev/holdout 切分隔离（只传当前 split 的 task id 清单，holdout 仅在 dev gate 通过后执行）、退出码 == 0、`score.json` schema v1 强校验、`case_id` 漂移检查与 `ledger` 记录。
4. **WorkBuddy Bench 外部适配器（`adapters/workbuddy_bench/`）**：
   - 不写死在 `packages/rsi-core` 内，遵循“基座零业务名”原则。
   - 提供一键初始化脚本：克隆/关联 `Tencent/workbuddy-bench` 到外部缓存目录（如 `~/projects/workbuddy-bench`），拉取 `code` 数据集，按类别分层抽取固定种子的 **16 题切片（12 dev / 4 holdout）** 生成 `data/dev.jsonl`、`data/holdout.jsonl`、`data/cases.jsonl`。
   - **被测产物 `artifact/`**：Pi Agent 的可进化 harness 目录（`SYSTEM.md`、`skills/`、`tools/`、`harness.yaml`），`mutable` 明确限定可改文件范围。
   - **评测器 `eval/run_wb.py`**：把候选 worktree 中的 harness 注入 WorkBuddy Bench 的 Pi Agent 运行器，在 Harbor Docker 沙箱内跑当前 split 的任务，解析 WorkBuddy Bench 输出的 `results/`，汇总每题通过率（`pass_rate` 为主分，`avg_steps` / `timeout_rate` 为分项）、失败码与轨迹摘要，输出 `score.json`（schema v1）。
5. **端到端验收**：
   - 单元测试覆盖：`PiAgentImprover`（stub + JSON 流解析 + 超时进程组终止）、`Harness2`（Propose-Probe-Compose 完整状态机 + `EXPERIENCE.md` 沉淀 + holdout 不提前泄漏）、`external_harness` runner 校验、`workbuddy_bench` 结果转换器。
   - 真模型实测：用户将 API Key 写入本地 `.env` 后，在 `workbuddy_bench` Code 16 题切片上跑通 `rsi validate` → `rsi baseline` → `rsi run --rounds 3`（Harness² `K=2` 或 `K=3`），产出真实 `baseline` vs `Harness²` 对比报告。

### 2.2 非目标
- 不做 M3 看板与 `overseer` 外圈。
- 不默认跑全量 260 题（但适配器支持通过参数切换切片大小或全量）。
- 不把 `Tencent/workbuddy-bench` 仓库代码或数据集提交进 `little-c-cat-rsi` 仓库。

### 2.3 反目标
- **绝不把用户的明文 API Key 写入任何 git 跟踪文件、日志、`trace.jsonl` 或 `ledger.jsonl`**（启动前自动对 trace/stderr 做 Key 脱敏）。
- **绝不破坏 M0–M1 既有 51 项测试与 `docker` 模式硬隔离**。
- **绝不在 dev `gate` 通过前调用 `holdout`**（包括 Probe 阶段也严禁触碰 `holdout`）。

---

## 3. 方案对比与决策（Approaches）

| 方案 | 做法 | 取舍 | 结论 |
| --- | --- | --- | --- |
| **方案 A（已选）** | 在 `rsi-core` 做三项通用扩展（`PiAgentImprover`、`Harness2` Propose-Probe-Compose + `EXPERIENCE.md`、`external_harness` runner），在仓库外/适配器层独立接入 `Tencent/workbuddy-bench`（Code 16 题切片，支持扩全量） | 保持基座零业务耦合，所有能力可复用到后续任何 Agent 基准/业务；完整保留 `ledger`、防过拟合留出与崩溃续跑。 | **采用** |
| 方案 B | 绕过 `rsi-core`，直接在 `Tencent/workbuddy-bench` 里写独立 Harness² 脚本 | 出首批数字略快，但抛弃了版本、留出校验、运行记录与崩溃续跑，无法反推基座契约。 | 放弃 |

---

## 4. 核心设计细节

### 4.1 凭据与 OpenAI 兼容配置（安全优先）
- 本地 `.env`（已 gitignore，仓库仅提供 `.env.example`）：
  ```env
  MODEL_BASE_URL=https://tokenlink.woa.com/openapi/v1
  MODEL_API_KEY=<your-api-key>
  MODEL_NAME=hy4
  ```
- `PiAgentImprover` 构造运行时环境：
  - 支持从 `evolve.yaml` 配置 `improver.kind: "piagent"`、`base_url`（或 `base_url_env: MODEL_BASE_URL`）、`api_key_env: MODEL_API_KEY`、`model: hy4`。
  - 写入/同步 Pi Agent 所需自定义 provider 配置（不写明文 key，或仅写入 `0600` 临时 `PI_CODING_AGENT_DIR` 目录并在运行结束后清理），同时把 `OPENAI_API_KEY` / `OPENAI_BASE_URL` 注入子进程环境。
  - 所有写入 `trace.jsonl` 的 stdout/stderr 均经过 Secret Redactor，将环境变量中的 API Key 值替换为 `***REDACTED***`。

### 4.2 `Harness2` 算法与状态机扩展
- `evolve.yaml` 扩展：
  - `algo: "harness2"`
  - `budget.candidates_per_round`: 当 `algo == "hill_climb"` 时仍默认 `1`；当 `algo == "harness2"` 时允许 `1..8`（默认 `3`）。
  - `improver.kind`: `Literal["mock", "antigravity", "piagent"]`。
  - `harness2`: 可选配置段 `{ probe_concurrency: int = 1, compose: bool = True, experience_max_chars: int = 12000 }`。
- 单轮执行路径（当 `algo == "harness2"` 且 `candidates_per_round > 1`）：
  1. **Select**：选出当前冠军 `parent_sha`，读取只读 `.rsi/EXPERIENCE.md`（若存在）。
  2. **Propose × K**：依次或并发为 `cand-1..K` 创建独立 worktree，给每个候选分配不同探索提示（如 `planning` / `tooling` / `verification`），调用 `Improver` 产出改动；对每个候选执行 `validate_mutable_diff(parent_ref=parent_sha)` 与 `build`，不合法的候选直接淘汰并记 trace。
  3. **Probe × K**：对所有合法候选在 `dev` 上执行评测（绝不跑 `holdout`），收集各自 `score.json` + diff + 行为轨迹摘要。
  4. **Compose**：
     - 若合法候选数 >= 2 且 `compose=True`：新建 `<round_id>-composed` worktree，调用 `Improver`（Composer 提示）对比 $K$ 份候选的 diff 与 Probe 表现，合成最终候选；随后执行 `validate → build → evaluate_dev`；若合成候选在 `dev` 上不如最佳 Probe 候选，则自动回退选用最佳 Probe 候选进入 Stage 6 `gate`（保证单调不劣化）。
     - 若合法候选数 == 1：直接将该候选送入 Stage 6 `gate`。
     - 若合法候选数 == 0：本轮记 `no_change` / `out_of_scope` 结束。
  5. **Gate → Holdout → Record/Promote**：完全复用既有 Stage 6–8（dev gate 不通过不跑 holdout；holdout 掉分记 `overfit` 不动冠军）。
  6. **Experience Extraction**：每轮结束后（`promote` 或 `overfit` 时），调用一次轻量总结（或确定性模板在 `mock` 模式下）将「改动摘要 + dev/holdout 变化 + 经验教训」追加到 `.rsi/EXPERIENCE.md`，并按 `experience_max_chars` 做尾部保留截断。

### 4.3 `evaluate.runner` 契约扩展
- `adapter.yaml` 的 `evaluate` 段新增可选字段：
  - `runner: Literal["docker", "external_harness"] = "docker"`
  - 当 `runner == "docker"` 时，行为与 M0–M1 100% 一致（强制 `image` 非 `latest` tag、`network == "none"`）。
  - 当 `runner == "external_harness"` 时，`image` 允许填外部框架版本标识（如 `workbuddy-bench:v1.0`），宿主机由 `ExternalHarnessRunner` 启动 `evaluate.command`（传入 `{split}`, `{manifest}`, `{out}`, `{candidate}`, `{repeats}`, `{split_name}`），并复用完全相同的退出码 == 0 + `validate_score_report()` + `case_id` 指纹校验，彻底禁止适配器自报通过。

### 4.4 `adapters/workbuddy_bench` 目录结构与运行时契约
```text
adapters/workbuddy_bench/
├── adapter.yaml                # runner: external_harness, splits: dev/holdout (Code 16 题切片)
├── evolve.yaml                 # algo: harness2, improver: piagent (hy4 @ tokenlink.woa.com)
├── scripts/
│   └── prepare_subset.py       # 从 workbuddy-bench 数据集按类别分层切 12 dev / 4 holdout
├── artifact/                   # 被测产物：Pi Agent 的可进化 Harness
│   ├── SYSTEM.md               # 系统级工作流与策略指令（mutable）
│   ├── harness.yaml            # 白名单参数：max_turns / thinking_level / tool_timeout_s（mutable）
│   ├── skills/                 # Markdown 技能文档（mutable）
│   └── tools/                  # 可执行 Python/Shell 辅助脚本，注入任务容器 $PATH（mutable）
├── eval/
│   ├── Dockerfile.pi-mount     # 预构建 split-mount 镜像：仅含 Node + @mariozechner/pi-coding-agent (/opt/pi-agent)
│   ├── run_wb.py               # 适配器评测入口：调用 WorkBuddy Bench + 输出 score.json 与 probe_traces.json
│   └── pi_wb_harness.py        # WorkBuddy Bench v3 Harbor Agent 封装类（挂载 /opt/pi-agent 与 candidate artifact）
└── data/                       # prepare_subset.py 生成（gitignored 大数据，仅留清单生成逻辑）
```

**已对齐的 WorkBuddy Bench v3 / Harbor 集成细节**：
1. **容器内执行（Split-Mount 挂载）**：复用 `Tencent/workbuddy-bench` 原生 v3 `harness.mount` 机制，预先构建一份极小的本地镜像 `pi-agent-mount:local`（仅含 Node + `@mariozechner/pi-coding-agent` 在 `/opt/pi-agent`），以只读方式挂载进每个 Harbor 任务容器，**不修改任何任务镜像、不在运行时 `npm install`**。
2. **网络与 `hy4` 连通性**：复用 WorkBuddy Bench 原生 `model_connection: local_proxy` + `protocol: openai`，所有 Harbor 任务容器通过宿主机本地代理转发请求至 `https://tokenlink.woa.com/openapi/v1`；实现阶段第一步先用 `hy4` 跑一次连通性与 `tool_calls`/流式探针，若端点存在兼容差异则通过 Pi `models.json` 的 `compat` 字段适配。
3. **`artifact/` 运行时契约**：
   - `SYSTEM.md` 与 `skills/*.md` 直接传入 Pi Agent 系统提示词与技能目录；
   - `tools/` 统一约定为可执行 Python/Shell CLI 脚本，挂入任务容器 `$PATH`（`/opt/rsi-harness/tools`），`build`/`smoke` 阶段用 `py_compile` / `bash -n` 校验语法；
   - `harness.yaml` 仅放行明确白名单字段（`max_turns`、`thinking_level`、`tool_timeout_s`），不向 `hy4` 透传未声明的推理参数。
4. **`probe_traces.json` 伴生文件**：保持 `score.json` schema v1（`extra="forbid"`）完全冻结不变；评测器可在 `out_dir` 旁输出可选 `probe_traces.json`（每题截断后的工具调用次数、状态与错误尾部摘要），供 Harness² Composer 对比使用。
5. **12 dev / 4 holdout 二值题 Gate 策略**：针对 LLM Agent 在 0/1 题目上的随机波动，`adapters/workbuddy_bench/evolve.yaml` 默认设 `noise.repeats: 1`、`gate.no_regression.per_sample: false`、`gate.min_delta: 0.08`（12 题至少净多过 1 题）、`gate.holdout.accept_if: ">= champion - 0.01"`（4 题留出不掉分），兼顾成本与可晋级性；预算充足时可随时调高 `repeats`。

---

## 5. 留给实现者决定的部分
- `pi` CLI 在 WSL 下的具体安装方式（`npm install -g @mariozechner/pi-coding-agent` 或本地 `npx` 封装）及对应版本 `models.json` 路径探测。
- `ExternalHarnessRunner` 与 `DockerRunner` 的公共抽象基类抽取细节。
- `prepare_subset.py` 的具体分层抽样随机种子（固定默认 `seed=42`）。

---

## 6. 本次设计中由架构侧拍板的默认项
1. 首批 WorkBuddy Bench 切片默认选用 **Code 子集 16 题（12 dev / 4 holdout）**，Harness² 默认 `candidates_per_round: 2`（先控 token 成本，可随时调 `3` 或更大）。
2. 因为 WorkBuddy Bench 自身基于 Harbor 为每题拉起独立 Docker 沙箱，采用 `evaluate.runner: external_harness` + WorkBuddy 原生 `harness.mount`（`/opt/pi-agent` 只读挂载）与 `model_connection: local_proxy`，避免 Docker-in-Docker 嵌套与内网域名不可达问题。
3. 保持 `score.json` schema v1 冻结不变，Harness² 所需的行为轨迹摘要通过同目录可选伴生文件 `probe_traces.json` 传递。
4. `artifact/tools/` 约定为可执行 Python/Shell CLI 脚本，`harness.yaml` 仅放行白名单参数；Code 16 题切片默认 `repeats: 1`、`per_sample: false`、`min_delta: 0.08`、`holdout.accept_if: ">= champion - 0.01"`。
5. API Key 仅从本地 gitignored `.env` / 环境变量读取（`MODEL_BASE_URL`、`MODEL_API_KEY`、`MODEL_NAME`），并在 `trace.jsonl` 中自动脱敏。
