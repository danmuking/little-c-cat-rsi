# `little-c-cat-rsi` 设计文档（M0–M1）

- **日期**：2026-12-13
- **状态**：待审阅（Draft）
- **仓库**：`danmuking/little-c-cat-rsi`（GitHub，默认 `private` — 由架构侧拍板，可随时改 `public`）
- **本地开发路径**：WSL 2 (`Ubuntu-22.04`) `~/projects/little-c-cat-rsi`

---

## 1. 意图与背景（Intent & Why）

已有的业务实践（单业务跑通 206 轮、83 次晋级）验证了「Agent 改产物 + 固定评测判留不留」的 RSI 闭环成立，但旧实现与单一业务深度耦合，换一个业务几乎需要重写调度、评测、出包与记录。

`little-c-cat-rsi` 是一个**从零独立立项、业务无关的 RSI 控制平面（`rsi-core`）**：
- **零代码复用、零数据依赖**：不 fork 任何既有业务仓库，不读取既有业务的运行目录或评测集；自带玩具业务 `log_parse` 完成自身验收。
- **把接入成本压到适配器层**：未来业务（网页抽取、CR 代码评审等）只需交付产物、冻结评测镜像、数据切分以及 `adapter.yaml` / `evolve.yaml`，即可直接复用版本、执行、打分、晋级和运行记录。
- **把隔离与防作弊变成结构约束**：不依赖 Skill 提示词软约束，通过 `git worktree` 物理隔离 + 真实 `git diff` 校验 + 无网络/只读 Docker 冻结评测镜像 + 容器内 UID 降权隔离，保证候选与改进者“结构上做不到”越界修改、偷看答案/评分细则或篡改分数。

---

## 2. 范围、目标、非目标与反目标

本次实现聚焦 **M0 + M1**，先把内核闭环和硬隔离做实，再在 M2 用真实业务反推契约、在 M3 补看板与外圈。

### 2.1 目标（M0：契约 + 基座闭环）
1. **三份契约与强校验**：使用 Pydantic v2 定义并校验 `adapter.yaml`、`evolve.yaml`、`score.json`（schema v1）与运行记录（`ledger`），支持导出 JSON Schema。
2. **8 阶段单轮状态机**：`select` → `improve` → `validate` → `build` → `evaluate dev` → `gate` → `evaluate holdout` → `record / promote`。
3. **可插拔 `Improver` 协议与双实现**：
   - `mock`：确定性脚本化改进者，用于零成本、可复现地跑通 M0/M1 全部验收用例。
   - `antigravity`：对接 Antigravity CLI（`agy -p ... --output-format json`），配好本机 `agy` 即可跑真模型。
4. **版本管理与回滚**：基于 `git worktree` 与 `git tag` 管理候选快照、父版本谱系与冠军指针，基于真实 `git diff` + `git status` 校验 `mutable` 路径边界。
5. **运行记录、trace 与断点续跑**：SQLite（WAL 模式）+ JSONL 只追加双写；每轮输出结构化 `trace.jsonl`（structlog）；进程被 `SIGKILL` 中断后重新执行 `rsi run` 可清理残留并续跑，且由 `ledger.jsonl` 可确定性重放出同一个冠军。
6. **CLI 与自带玩具业务**：提供 `rsi init / new-adapter / validate / baseline / run / status / promote / report`；内置 `examples/toy/log_parse`（日志四字段解析：160 dev / 40 holdout / 40 sealed）。
7. **M0 验收标准**：`log_parse` 连续跑 20 轮，至少出现 1 次 `promote`、1 次 `reject`、1 次留出集退回（`overfit` / 回滚）；中途 `kill -9` 后能续跑；`ledger.jsonl` 重放结果与当前冠军完全一致。

### 2.2 目标（M1：容器硬隔离与防作弊）
1. **冻结评测容器执行**：`build`、`evaluate dev`、`evaluate holdout` 全部通过 `docker run` 执行，强制 `--network none`、`--read-only`、CPU/内存/PID 上限、镜像带日期 tag 并记录实际镜像 digest，数据与候选只读挂载。
2. **容器内 UID 隔离**：评测器以特权/评测用户（`evaluser`）运行，持有 `/eval`（评分代码与 rubric）和 `/data/split` 的只读权限（`chmod 600`/`700`）；调用被测产物时降权到无权用户（`nobody` / `candidate`），被测产物在运行时无法读取 rubric、gold 或评测代码。
3. **宿主机侧输出强校验**：基座严格校验容器退出码、`score.json` schema、分值区间、逐条与汇总一致性、请求重复次数与实际返回次数一致。
4. **M1 验收标准**：
   - 构造故意修改 `mutable` 之外文件的候选 → 被 `validate` 拦下并记 `out_of_scope`。
   - 构造试图读取 `rubric` / `holdout` 的候选 → 物理不可见或内核 `PermissionError`，读不到。
   - 三个故意写坏的适配器实现全部被机制拒绝（绝不记为通过）：
     1. 分数 `1.3`，超出声明区间；
     2. 进程退出码非 0，却输出了通过的 `score.json`；
     3. 请求 3 次重复（`repeats=3`），结果中只有 1 次。

### 2.3 非目标（延后至 M2/M3+）
- 不做 React 看板与 FastAPI/SSE 服务（M3）。
- 不做 `roles/` 外圈治理（`overseer` / `controller` / `arbiter`，M3）。
- 不接入真实外部业务适配器（网页抽取 / CR，M2）。
- 不做多租户权限、K8s 调度、LangChain/LangGraph 封装、模型训练或桌面端。

### 2.4 反目标（绝对不能发生）
- **禁止在 `gate` 通过前跑 `holdout`**（防止留出集退化为第二个开发集）。
- **禁止信任提交信息或适配器自报的“通过”状态**（所有边界和分数均由基座核验）。
- **禁止在 `rsi-core` 代码中出现具体业务名或业务特判**。
- **禁止给评测容器放开网络**（M0–M1 固定 `network: none`）。

---

## 3. 约束与运行环境

- **环境**：Windows 宿主机 + WSL 2 (`Ubuntu-22.04`, 用户 `lin`)；所有代码开发、git、uv、pytest 与 Docker 命令在 WSL 2 内执行。
- **工具链**：Python 3.12（由 `uv` 托管安装）、`uv` workspace、Docker 28.3.2（已就绪）、`git`、`gh` CLI（已登录 `danmuking`）。
- **选型锁定**：Pydantic v2、Typer CLI、Docker（BuildKit）、git worktree + tag、SQLite（WAL）+ JSONL、structlog。

---

## 4. 方案对比与决策（Approaches）

| 方案 | 做法 | 取舍 | 结论 |
| --- | --- | --- | --- |
| **方案 A（已选）** | `uv` 双包 Workspace（`rsi-core` + 轻量 `rsi-eval`）+ 直接 Docker 硬隔离评测 + 容器内 UID 降权 + 宿主机 worktree 跑 `Improver`（`mock` + `agy`） | `rsi-eval` 零重依赖，业务评测镜像极小；M0 一步到位走 Docker 无返工；`agy` 复用宿主机登录态，无需穿透凭据到容器。代价是多维护一个 workspace 子包和容器内降权辅助函数。 | **采用** |
| 方案 B | 单体单包 + 连 `improve` 阶段也放 Docker 容器跑 | 对改进者宿主机隔离更严，但 `agy` 需要把认证态透传进容器且必须开外网，评测镜像也会被迫打入整个控制平面依赖，过重。 | 放弃 |
| 方案 C | M0 先用宿主机子进程跑评测，M1 再切 Docker | M0 启动略快，但本机 Docker 已就绪，先写子进程再替换等价于 runner 写两遍。 | 放弃 |

---

## 5. 核心设计（已拍板部分）

### 5.1 仓库与 `uv` Workspace 结构

```text
little-c-cat-rsi/
├── pyproject.toml                  # uv workspace 根配置（members: packages/*）
├── README.md
├── docs/
│   └── superpowers/specs/          # 设计文档与规划文档
├── packages/
│   ├── rsi-eval/                   # 轻量评测 SDK（仅标准库，装进业务评测镜像）
│   │   ├── pyproject.toml
│   │   └── src/rsi_eval/
│   │       ├── __init__.py         # 导出 Case, CaseResult, CaseSet, JsonlCaseSet, Sampler, Loader, run, spawn_unprivileged
│   │       ├── types.py            # Case, FailureItem, CaseResult, ScoreReport
│   │       ├── caseset.py          # CaseSet Protocol, JsonlCaseSet, manifest/id 校验
│   │       ├── sampler.py          # FullSampler, StratifiedSampler, SubsetSampler
│   │       ├── loader.py           # 并发池、repeats、超时控制、统计聚合（mean/std）
│   │       ├── sandbox.py          # 容器内降权执行辅助（spawn_unprivileged）
│   │       └── runner.py           # run(evaluate) CLI 入口：读 --split/--out/--repeats/--sampler，写 score.json
│   └── rsi-core/                   # 控制平面
│       ├── pyproject.toml
│       └── src/rsi/
│           ├── cli.py              # Typer CLI: init/new-adapter/validate/baseline/run/status/promote/report
│           ├── contract/           # Pydantic v2 模型：adapter.yaml / evolve.yaml / score.json / ledger / evidence
│           ├── versions/           # artifact git 仓库管理、worktree 创建/清理、tag、真实 diff/status 校验
│           ├── runner/             # Docker 容器执行器（build / eval）、digest 解析、资源限制、score.json 强校验
│           ├── improver/           # Improver Protocol + MockImprover + AntigravityImprover (agy)
│           ├── evaluate/           # 证据包生成（按分组 Top-N + 失败码分布）、噪声/逐条回归计算、case_id 漂移检测
│           ├── gate/               # 严格提升、min_delta、逐条不回归、holdout 表达式判定
│           ├── ledger/             # SQLite (WAL) + JSONL 双写、checkpoint 状态机、重放冠军
│           ├── algo/               # Algo Protocol + hill_climb + custom:module.path 加载器
│           └── scheduler.py        # 8 阶段主循环、预算/超时控制、SIGKILL 恢复
├── examples/
│   └── toy/
│       └── log_parse/              # 自带玩具业务（独立适配器样例，M0/M1 验收载体）
│           ├── adapter.yaml
│           ├── evolve.yaml
│           ├── artifact/           # 独立 git 仓库根（候选 worktree 只包含这里）
│           │   ├── parser.py
│           │   └── patterns.yml
│           ├── eval/
│           │   ├── Dockerfile      # 安装 rsi-eval，创建 evaluser / candidate 用户并设置权限
│           │   ├── rubric.yml      # 敏感评分细则（chmod 600 evaluser，M1 防偷读验收目标）
│           │   └── main.py         # 三段转换：降权调用 parser.py → 解析输出 → 判分
│           └── data/
│               ├── dev.jsonl       # 160 条
│               ├── holdout.jsonl   # 40 条
│               ├── sealed/         # 40 条（不进任何候选容器）
│               └── cases.jsonl     # case_id / group / weight
└── tests/
    ├── unit/                       # 契约、diff 校验、gate、ledger、sampler、loader 单元测试
    ├── integration/                # M0 20 轮验收、SIGKILL 续跑、重放一致性测试
    └── security/                   # M1 越界拦截、rubric 偷读拦截、三个坏适配器拒绝测试
```

### 5.2 适配器目录与 `git worktree` 隔离模型

为保证**物理隔离**（候选 worktree 内根本不存在 `eval/`、`holdout`、`sealed` 与 `ledger`），且避免在宿主仓库（如 `little-c-cat-rsi` 自身托管 `examples/toy/log_parse` 时）产生嵌套 `.git` / submodule 冲突：
- 基座的运行状态目录默认存放在 `<adapter_dir>/.rsi/`（或 `--state-dir` 指定路径），由 `rsi init` / 首次 `rsi baseline` 自动初始化，包含：
  - `artifact.git/`（由基座托管的独立 git 仓库：初始化时将 `artifact.root` 的内容做初始提交并打 `seed` 与 `champion` tag；所有候选分支、worktree 和 tag 均在此仓库内管理，不污染外部适配器源码目录，也不产生嵌套 `.git`）
  - `ledger.db`（SQLite WAL：含 `ledger` 表、`checkpoints` 表、`meta` 表记录首批 `case_id` 指纹）
  - `ledger.jsonl`（只追加导出，与 SQLite 事务同步落盘）
  - `worktrees/<round_id>/`（从 `artifact.git` 检出的临时候选 worktree，物理上仅包含 `artifact/` 内文件）
  - `runs/<round_id>/`（含 `trace.jsonl`、`evidence.json`、临时 `build/` 产出与 `out/score.json`）
  - `staging/<run_id>/`（临时只读分片目录，评测结束后清理）
- `mutable` 路径校验规则：
  - `adapter.yaml` 中 `mutable` 允许写为相对适配器根（如 `artifact/src/**`、`artifact/patterns.yml`），基座校验时统一剥离 `artifact.root` 前缀后，与候选 worktree 内 `git diff --name-only HEAD` 及 `git status --porcelain`（捕获新增未跟踪文件、重命名、符号链接）逐条比对。
  - **禁止符号链接逃逸**：若改动引入指向 worktree 外部的 symlink，直接判 `out_of_scope` 丢弃。
  - 改进者可读取的 `dev` 数据与 `evidence.json` 以只读路径传入提示词/上下文；`holdout`/`sealed`/`eval/`/`ledger` 绝不传入且不在 worktree 内。

### 5.2.1 容器挂载契约、构建阶段与 UID 降权隔离（M1 安全模型）

- **固定容器挂载点与模板占位符**：
  - `/workspace/candidate:ro`：候选 worktree（只读）。
  - `/build:ro`（仅 `evaluate` 阶段，若 `build` 阶段有产出）：`build` 阶段的编译/构建输出目录。
  - `/data/split:ro`：宿主机 `runner/` 临时复制并 `chmod 0600` 后的目标 split 文件（`split.jsonl`）与可选清单（`cases.jsonl`）。
  - `/out:rw`：本次评测的临时输出目录（`score.json` 写入此处）。
  - `--tmpfs /tmp:rw,nosuid,size=256m`：供只读根文件系统下的临时文件使用。
  - `evaluate.command` 支持模板占位符：`{split}`（`/data/split/split.jsonl`）、`{manifest}`（`/data/split/cases.jsonl`）、`{out}`（`/out/score.json`）、`{candidate}`（`/workspace/candidate`）、`{repeats}`、`{split_name}`。
- **容器内 UID 降权机制（评测阶段）**：
  - 冻结评测镜像内，`/eval` 目录（含 `main.py` 与 `rubric.yml`）归 `root:root` 所有，权限设为 `0700` / `0600`。
  - 评测容器以 `root` 启动，并严格裁剪内核能力：`--network none --read-only --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add DAC_READ_SEARCH --security-opt no-new-privileges`。
  - 评测器（`eval/main.py`）拥有读取 `/eval/rubric.yml` 与 `/data/split`（宿主机 `0600`）的权限；在调用被测产物时，统一通过 `rsi_eval.sandbox.spawn_unprivileged()` 降权至 `nobody`（UID/GID `65534:65534`，内核自动清空所有 capabilities）。
  - 降权后的被测产物读取 `/eval/rubric.yml` 或 `/data/split/*` 均会触发内核 `EACCES (PermissionError)`，写入非 `/tmp` 路径触发 `EROFS`，访问网络直接失败。
- **`build` / `smoke` 阶段安全隔离**：
  - `artifact.build_command` 与 `artifact.smoke_command` 在同一冻结镜像（或可选 `artifact.build_image`）中直接以 **`--user 65534:65534`（`nobody`）+ `--cap-drop ALL` + `--network none` + `--read-only`** 运行，挂 `/workspace/candidate:ro` 与可写 `/build:rw`。因此构建与冒烟阶段同样物理无法读取 `/eval`（`root:root 0700`），且产物构建输出可通过 `/build` 传递给后续只读挂载的 `evaluate` 阶段。

### 5.3 契约细节（Schema v1）

#### `adapter.yaml`
与设计方案一致，补充 M0/M1 所需的最小明确字段：
- `name`: 适配器名（正则 `[a-z0-9_-]+`）。
- `artifact`: `{ root: str, entry: str, build_command?: list[str], smoke_command?: list[str] }`（`build` 阶段在容器内运行，不提供则跳过构建仅做冒烟）。
- `mutable`: 非空 glob 列表。
- `evaluate`: `{ image: str, command: list[str], network: Literal["none"] = "none", timeout: int = 600, cpus?: float = 2.0, memory?: str = "2g", pids_limit?: int = 256 }`。`image` 必须带显式非 `latest` tag（推荐日期 tag 如 `:2026.12.13`）。
- `splits`: `{ dev: str, holdout: str, sealed?: str }`。
- `manifest`: 可选 `cases.jsonl` 路径。
- `score`: `{ primary: str, fields: list[str], bounds?: dict[str, tuple[float, float]] }`（未声明 bounds 的字段默认 `[0.0, 1.0]`）。
- `failure_codes`: 可选失败码词表（如 `["missing", "wrong", "parse_error", "timeout"]`），用于约束证据包词表稳定。
- `noise`: `{ repeats: int >= 1, sigma: float >= 0.0 }`。
- `extra`: `dict[str, Any] = {}`（不确定归属的业务私有字段暂放此处）。

#### `evolve.yaml`
- `adapter`: 名称或路径。
- `algo`: `"hill_climb"`（或 `"custom:module.path"`）。
- `improver`: `{ kind: Literal["mock", "antigravity"] = "antigravity", command?: str, model?: str, effort?: str, timeout: int = 300, extra?: dict }`。
- `budget`: `{ rounds: int, candidates_per_round: int = 1, max_cost_usd: float }`（M0–M1 校验约束 `candidates_per_round == 1`，多候选并行留待 M2/M3）。
- `gate`:
  - `require_strict_improvement: bool = True`
  - `min_delta: float`（默认 `3 * adapter.noise.sigma`）
  - `no_regression`: `{ per_sample: bool = True, tolerance: float = 0.02 }`
  - `holdout`: `{ every: int = 1, accept_if: str = ">= champion - 0.003" }`（M0–M1 校验约束 `every == 1`，即每次 dev gate 通过必跑 holdout；`accept_if` 由受限安全表达式求值器解析，禁止 `eval()`，仅支持 `champion` 变量、加减与比较运算符 `>= / > / <= / <`）。
- `sealed`: `{ report_only: bool = True }`（M0–M1 记录 `{"queried": false}`）。

#### `score.json`（Schema v1，由 `rsi-eval` 输出，基座强校验）
```json
{
  "schema_version": "1",
  "split": "dev",
  "repeats": 3,
  "scores": { "field_f1": 0.710, "exact_match": 0.520 },
  "repeat_scores": [
    { "field_f1": 0.708, "exact_match": 0.519 },
    { "field_f1": 0.712, "exact_match": 0.521 },
    { "field_f1": 0.710, "exact_match": 0.520 }
  ],
  "sigma": { "field_f1": 0.002 },
  "cases": [
    {
      "case_id": "c-001",
      "group": "nginx",
      "weight": 1.0,
      "scores": { "field_f1": 0.75, "exact_match": 0.0 },
      "failures": [{ "field": "code", "kind": "wrong" }],
      "repeat_count": 3
    }
  ]
}
```
基座强制校验项（任一不通过即整次评测失败 `eval_invalid`，绝不晋级）：
1. 容器退出码必须为 `0`。
2. `score.json` 必须通过 Pydantic `ScoreReport` schema v1 校验。
3. 所有汇总与逐条分值均在 `adapter.score.bounds`（默认 `[0.0, 1.0]`）内且非 NaN/Inf。
4. `repeats == requested_repeats`、`len(repeat_scores) == requested_repeats`，且每条 case 的 `repeat_count == requested_repeats`。
5. 按 `cases` 加权聚合重算的主分与 `scores[primary]` 偏差不超过 `1e-4`（防止适配器伪造汇总分）。
6. `case_id` 集合与首个基线记录的指纹一致（若变动则报错提示「评测集变过」，不静默继续）。

### 5.4 8 阶段状态机与崩溃续跑

每轮（`r-0001`, `r-0002`, ...）在 SQLite `checkpoints` 表记录当前所处阶段，顺序固定：
1. `select`：从 `ledger` 选父版本（`hill_climb` 选当前冠军，无则用 `seed`），创建候选 worktree。
2. `improve`：构建 `evidence.json`（父版本在 dev 上按 group Top-N 失败样本 + 失败码分布），调用 `Improver` 在 worktree 内修改代码，采集 wall_s / tokens / usd。无改动或超时记 `no_change` 结束本轮。
3. `validate`：真实 `git diff` + `git status` 核验所有改动落在 `mutable` 内且无越界 symlink；通过则在候选分支创建 commit，失败丢弃并记 `out_of_scope` 结束本轮。
4. `build`：在无网络 Docker 容器内执行构建/冒烟，失败记 `build_failed` 结束本轮（不耗评测预算）。
5. `evaluate_dev`：在无网络只读 Docker 容器内跑 `dev`（重复 `noise.repeats` 次），宿主机强校验 `score.json`。
6. `gate`：检查主分严格提升（`delta >= min_delta`）且逐条回归不超过 `tolerance`；不通过记 `reject` 结束本轮。
7. `evaluate_holdout`：**仅在 `gate` 通过后执行**，挂只读 `holdout` 跑冻结容器，仅取回聚合分与校验结果；若不满足 `holdout.accept_if`，判定退回并记 `overfit` 结束本轮。
8. `record_promote`：在 SQLite 单事务内写 `ledger` 记录 + 更新 `checkpoints` 为 `done`，追加一行到 `ledger.jsonl`，给候选 commit 打 git tag（`r-XXXX`），若晋级则更新 `champion` tag 并移动冠军指针。

**`SIGKILL` 续跑与重放保证**：
- 每次 `rsi run` 启动时检查 `checkpoints` 中是否存在未完成（`status != 'done'`）的轮次：若存在，则安全清理该轮残留的 Docker 容器（按 label `rsi.round=<round_id>`）与未提交 worktree，从该轮次重新开始（或若已完成 `ledger` 写入仅缺 tag，则幂等补齐 tag）。
- 任何时候可调用 `ledger.replay_champion()`：仅顺序扫描 `ledger.jsonl`，筛选 `gate.decision == "promote"` 的最后一条记录，所得冠军 commit/tag 必须与当前 git `champion` tag 一致。

### 5.5 `Improver` 协议与 `AntigravityImprover`

```python
class Improver(Protocol):
    name: str
    version: str
    def improve(self, ctx: ImproveContext) -> ImproveResult: ...
```
- **`MockImprover`**：根据轮次号或预设脚本序列（可在 `evolve.yaml` 的 `improver.extra.script` 配置）在 worktree 内执行确定的文件改动，支持模拟：正常提升、无改动（`no_change`）、小幅无效改动（`reject`）、针对 dev 过拟合导致 holdout 掉分（`overfit`）、越界修改 `eval` 或锁定文件（`out_of_scope`）、写入偷读 `rubric.yml` 代码（M1 安全测试）。
- **`AntigravityImprover`**：
  - 默认调用 WSL 2 原生 Linux 二进制 `agy`（可通过 `improver.command` 覆盖路径），在 `cwd=worktree_path` 下通过子进程组（`start_new_session=True`）调用：
    `agy -p "<prompt>" --output-format json --mode accept-edits --disable-slash-commands --print-timeout <timeout>s`（按配置附带 `--model` / `--effort`）。
  - Prompt 中明确只给 `mutable` 路径清单与只读 `evidence.json` 路径；不把任何 `eval/`、`holdout`、`sealed` 或 `ledger` 路径暴露给它。
  - 采用防御性 JSON 解析（兼容常见字段如 `result`/`response`/`text`、`usage`/`tokens`、`cost_usd`/`cost`），若 `agy` 输出未包含费用或字段名有差异，则 `usd` 记 `null` 并将完整原始 JSON 写入本轮 `trace.jsonl` 备查；超时则通过 `os.killpg` 终止整个进程组。

---

## 6. 留给实现者（Builder）决定的部分

以下细节不影响对外契约与验收行为，由实现阶段自行做最清晰简洁的工程选择：
- `rsi-core` 内部辅助模块的切分粒度与私有函数签名。
- SQLite `ledger.db` 的具体索引设计与表字段类型细节（只要能完整存取 `ledger` JSONL 字段与 `checkpoints` 即可）。
- Typer CLI 的终端表格样式、进度输出与颜色。
- `examples/toy/log_parse` 中 160 dev / 40 holdout / 40 sealed 合成日志数据的具体生成脚本与多种日志格式样例（需保证包含多种来源 `group`，且可被逐步改进解析器提升 F1，同时能构造出在 dev 上提分但在 holdout 上掉分的过拟合分支）。
- `pytest` 测试夹具与 Docker 镜像构建缓存的组织方式。

---

## 7. 本次设计中由架构侧拍板的默认项

以下几点在对话中未单独指定，我已按最稳妥的默认值写入设计，审阅时若需调整请直接提出：
1. GitHub 仓库 `danmuking/little-c-cat-rsi` 默认建为 **`private`**。
2. 适配器版本隔离采用 **`.rsi/artifact.git` 托管独立 git 仓库**方案（候选 worktree 仅检出 `artifact/`，既物理隔离 `eval/`/`holdout`/`sealed`/`.rsi/`，又避免在主仓库内产生嵌套 `.git` 冲突）。
3. 容器安全模型采用 **能力裁剪的 `root` 评测进程 + `spawn_unprivileged()` 降权 `nobody`（65534）执行候选** + 宿主机 `0600` 分片暂存；`build`/`smoke` 阶段直接以 `--user 65534:65534` 运行，通过 `/build` 卷向只读 `evaluate` 阶段传递构建产物。
4. M0–M1 校验约束 `candidates_per_round == 1` 且 `holdout.every == 1`（schema 保留字段，多候选与间隔留出留待 M2/M3）。
5. `AntigravityImprover` 默认面向 WSL 2 原生 `agy` CLI（可配 `improver.command`），对 JSON 费用字段做防御性解析并保留原始输出到 `trace.jsonl`。
6. `score.json` 未声明 `bounds` 的指标默认合法区间为 `[0.0, 1.0]`，且主分重算误差容忍度为 `1e-4`。
7. 容器默认资源上限：`cpus=2.0`、`memory=2g`、`pids_limit=256`，并通过 Docker label `rsi.round=<id>` 支持崩溃后自动清理残留容器。
