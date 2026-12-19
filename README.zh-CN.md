# little-c-cat-rsi

[English](README.md) | **简体中文** | [日本語](README.ja.md)

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Tests](https://img.shields.io/badge/tests-152%20passed-38d9a9)](tests/unit)
[![MCP](https://img.shields.io/badge/MCP-JSON--RPC%202.0-7da6ff)](packages/rsi-core/src/rsi/mcp/server.py)
[![OpenAI Compatible](https://img.shields.io/badge/Serving-OpenAI%20API-f5b74f)](packages/rsi-core/src/rsi/hosting/manager.py)
[![Sponsor](https://img.shields.io/badge/Sponsor-%E2%9D%A4-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/danmuking)

业务无关、面向生产落地的 **递归自我改进（RSI）控制面与评测平台**。

只需提供**产物运行方式**、**允许修改的文件范围（`mutable`）**和**线上 Badcase / 评测集**，`little-c-cat-rsi` 即可自动完成数据脱敏接入、多算法迭代进化、隔离沙箱防作弊评测、Holdout 复检、托管推理服务与线上数据回流闭环。

![RSI Observatory — 总览与 8 阶段进度仪表盘](docs/images/01-overview-chronometer.png)

<details>
<summary><b>更多界面截图</b>（趋势示波器、能力切片极坐标、HITL 回归报告、托管演练场与 AI 副驾驶）</summary>

| 进化趋势与成本治理 | 能力切片诊断（极坐标玫瑰图） |
| :---: | :---: |
| ![趋势示波器](docs/images/02-trends-oscilloscope.png) | ![能力切片](docs/images/03-slices-polar-rose.png) |
| **Case 级回归对比与人工干预（HITL）** | **托管演练场与内置 AI 副驾驶** |
| ![HITL 与回归](docs/images/04-control-hitl-regression.png) | ![托管与副驾驶](docs/images/05-hosting-and-copilot.png) |

</details>

---

## 核心特性

- **低门槛业务接入与开源小数据集**：支持 Web 上传或 `rsi onboard` 导入 CSV/JSONL，自动 PII 脱敏、分层切分 `train`/`dev`/`holdout`，内置 7 种零依赖打分器（含退避重试 + 多裁判投票 `llm_judge`），附带即开即用的[开源基准小数据集](examples/datasets/README.md)（GSM8K、MBPP、Banking77、TruthfulQA）与[6 算法实测对比报告](docs/BENCHMARKS.md)。
- **10 种主流 Coding Agent**：原生支持 **Antigravity**（`agy`）、**Claude Code**（`claude`）、**OpenAI Codex**（`codex`）、**Cursor**（`cursor-agent`）、**Gemini CLI**（`gemini`）、**OpenCode**、**Aider**、**Pi Agent** 及通用 `command` 模板，支持浏览器内一键环境体检与热切换。
- **6 种可插拔进化算法**：内置 `hill_climb`、`harness2`（并行 Propose-Probe-Compose + `EXPERIENCE.md`）、`gepa`（Pareto 前沿 + 互补交叉）、`successive_halving`、`hyperband`（[arXiv:1603.06560](https://arxiv.org/abs/1603.06560)）与 `map_elites`（多岛屿质量-多样性，[arXiv:1504.04909](https://arxiv.org/abs/1504.04909)），可选配 **ACE Playbook 长期记忆**（[arXiv:2510.04618](https://arxiv.org/abs/2510.04618)）。
- **多目标硬约束与防作弊护栏**：支持延迟/格式/安全硬约束（`gate.constraints`）、无网 Docker 沙箱（`--network none`）、宿主机 `PolicyProxyServer` 网络策略代理，以及 `diff_guard` Reward Hacking 拦截。
- **成本与可靠性治理**：金额 / Token / 时长三维预算熔断、内容寻址评测缓存（`CachedRunner`），以及 SQLite WAL + JSONL 断点续跑。
- **交付闭环、托管服务与数据回流**：一键导出 PR/ZIP 交付包（含 Case 级回归报告）、发布 OpenAI 兼容托管接口（`/v1/chat/completions` + 一键回滚），并支持线上 Badcase 回流与数据集版本演进（`v2`、`v3`…）。
- **Agent 原生操控**：网页内置 **AI 副驾驶**（只读自动诊断 + 写操作人工确认卡），同时提供标准 JSON-RPC 2.0 stdio **MCP Server**（`rsi mcp`），可直接接入 Claude Code、Cursor 与 Antigravity。

---

## 快速开始

环境要求：**Linux / WSL 2**、**Python 3.12+**、**[uv](https://docs.astral.sh/uv/)**、**git** 与 **Docker**（离线容器评测用）。

```bash
uv sync --all-packages
cd web && npm install && npm run build && cd ..
uv run rsi serve --adapter examples/toy/log_parse --port 8765
```

浏览器打开 `http://127.0.0.1:8765`（点击**加载演示数据**即可零门槛体验完整界面）。

### 常用 CLI 工作流

```bash
# 1. 导入线上 Badcase -> 自动脱敏 -> 分层切分数据集
uv run rsi onboard --source badcases.csv --out adapters/my_biz --scorer json_schema --algo hyperband

# 2. 运行进化、导出交付包或发布托管接口
uv run rsi run --adapter adapters/my_biz --rounds 10
uv run rsi export --adapter adapters/my_biz --out ./release_my_biz
uv run rsi host --adapter adapters/my_biz --publish
```

### 外部 Agent 接入 MCP

```json
{
  "mcpServers": {
    "little-c-cat-rsi": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/little-c-cat-rsi", "rsi", "mcp", "--adapter", "examples/toy/log_parse"]
    }
  }
}
```

<details>
<summary><b>CLI 命令速查与测试</b></summary>

| 命令 | 说明 |
| :--- | :--- |
| `rsi onboard` / `rsi new-adapter` | 从 CSV/JSONL 一键建评测，或创建空白 Adapter 模板 |
| `rsi validate` / `rsi baseline` | 校验契约配置，并记录不可变基线快照 |
| `rsi run` / `rsi status` / `rsi report` | 执行进化轮次，查看当前 Champion 状态或完整账本 |
| `rsi intervene` / `rsi overseer` | 锁定文件、补充规则、否决轮次，或查看平台期告警 |
| `rsi export` / `rsi host` / `rsi feedback` | 导出 PR 交付包、发布托管推理接口，或合并线上回流 Badcase |
| `rsi serve` / `rsi mcp` | 启动 Web 观测台与 API，或启动 stdio MCP Server |

```bash
uv run pytest tests/unit/ -v   # 运行全部 152 个单元测试
```

</details>

---

## 赞助支持

如果 `little-c-cat-rsi` 帮你节省了评测与迭代成本，欢迎请作者喝杯咖啡，支持项目持续维护与进化：

- **GitHub Sponsors**：[github.com/sponsors/danmuking](https://github.com/sponsors/danmuking)
- **爱发电 (Afdian)**：[afdian.com/a/danmuking](https://afdian.com/a/danmuking) *（占位链接，可替换为你的实际主页）*
- **Buy Me a Coffee**：[buymeacoffee.com/danmuking](https://buymeacoffee.com/danmuking) *（占位链接）*
- **Ko-fi**：[ko-fi.com/danmuking](https://ko-fi.com/danmuking) *（占位链接）*

点一个 **Star**、提交 Issue 或 PR 同样是对开源项目最好的鼓励！
