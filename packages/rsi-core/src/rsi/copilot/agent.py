from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

from rsi.mcp.tools import RsiToolRegistry


def _load_dotenv_if_present(start_dir: Path) -> None:
    """Load KEY=VALUE pairs from nearest .env into os.environ (without overwriting existing env vars)."""
    candidates = [start_dir / ".env", *[p / ".env" for p in start_dir.parents[:5]]]
    for env_file in candidates:
        if not env_file.is_file():
            continue
        try:
            for raw_line in env_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
            return
        except OSError:
            continue


class RsiCopilot:
    """In-page RSI Control-Plane Copilot Agent powered by RsiToolRegistry.

    - Auto-loads `.env` so configured OpenAI-compatible LLMs work out of the box.
    - Executes read-only MCP tools to ground every answer in live telemetry.
    - Uses structured LLM planning (with multi-turn history) to propose executable
      write/control actions as confirmable HITL cards, with a rich intent-aware fallback.
    """

    def __init__(self, registry: RsiToolRegistry) -> None:
        self.registry = registry
        _load_dotenv_if_present(registry.adapter_dir)

    def _llm_config(self) -> tuple[str, str, str]:
        base_url = os.environ.get("MODEL_BASE_URL", "").rstrip("/")
        api_key = os.environ.get("MODEL_API_KEY", "")
        model = os.environ.get("MODEL_NAME", "")
        return base_url, api_key, model

    def status(self) -> dict[str, Any]:
        base_url, api_key, model = self._llm_config()
        connected = bool(base_url and api_key and model)
        return {
            "llm_connected": connected,
            "model": model if connected else None,
            "mode": "llm" if connected else "rule_fallback",
            "tool_count": len(self.registry.list_tools()),
        }

    def chat(self, message: str, *, history: list[dict[str, str]] | None = None) -> dict[str, Any]:
        msg = message.strip()
        tool_traces: list[dict[str, Any]] = []
        proposed_actions: list[dict[str, Any]] = []

        # Always ground context with live read-only MCP tools
        ov = self.registry.call("rsi_get_overview", {})
        tool_traces.append(
            {
                "tool": "rsi_get_overview",
                "summary": f"adapter={ov['adapter']}, rounds={ov['total_rounds']}, champ={ov['champion_round']}",
            }
        )
        sl = self.registry.call("rsi_get_slices", {})
        tool_traces.append({"tool": "rsi_get_slices", "summary": f"{len(sl['groups'])} groups"})
        fb = self.registry.call("rsi_list_feedback", {"status": "pending"})
        tool_traces.append({"tool": "rsi_list_feedback", "summary": f"{len(fb['items'])} pending badcases"})
        rel = self.registry.call("rsi_list_hosted_releases", {})
        tool_traces.append({"tool": "rsi_list_hosted_releases", "summary": f"active={rel['active_release']}"})

        imp_info: dict[str, Any] | None = None
        if any(k in msg.lower() for k in ("agent", "cli", "codex", "cursor", "claude", "gemini", "体检", "安装", "可用")):
            imp_info = self.registry.call("rsi_list_improvers", {})
            tool_traces.append({"tool": "rsi_list_improvers", "summary": f"ready={','.join(imp_info['ready'])}"})

        # Deterministic intent extraction (works both offline and as safety net alongside LLM)
        rule_actions = self._extract_rule_actions(msg, ov, fb)
        proposed_actions.extend(rule_actions)

        # Try live LLM reasoning + structured action planning
        llm_reply, llm_actions = self._try_llm_reply(
            msg,
            ov=ov,
            sl=sl,
            fb=fb,
            rel=rel,
            imp_info=imp_info,
            proposed_actions=proposed_actions,
            history=history or [],
        )
        # Merge any validated LLM-proposed actions that aren't duplicates
        seen_tools = {(a["tool_name"], json.dumps(a.get("arguments", {}), sort_keys=True)) for a in proposed_actions}
        for act in llm_actions:
            sig = (act["tool_name"], json.dumps(act.get("arguments", {}), sort_keys=True))
            if sig not in seen_tools:
                proposed_actions.append(act)
                seen_tools.add(sig)

        reply = llm_reply if llm_reply is not None else self._deterministic_reply(msg, ov, sl, fb, rel, imp_info, proposed_actions)

        return {
            "reply": reply,
            "tool_traces": tool_traces,
            "proposed_actions": proposed_actions,
            "mode": "llm" if llm_reply is not None else "rule_fallback",
        }

    def _extract_rule_actions(self, msg: str, ov: dict[str, Any], fb: dict[str, Any]) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        lower = msg.lower()

        m_lock = re.search(r"(?:锁定|lock)\s+([^\s，。,]+)", msg, flags=re.IGNORECASE)
        if m_lock:
            target = m_lock.group(1)
            actions.append(
                {
                    "tool_name": "rsi_intervene_lock",
                    "arguments": {"path": target, "action": "lock"},
                    "label": f"锁定文件 {target}",
                    "summary": "锁定后 Improver 修改该文件将被 Stage 2 强制拦截",
                }
            )

        m_rule = re.search(r"(?:添加约束|加一条规则|补充规则|注入.*?红线|add rule)[：:\s]+(.+)", msg, flags=re.IGNORECASE)
        if m_rule:
            rule_text = m_rule.group(1).strip()
            actions.append(
                {
                    "tool_name": "rsi_intervene_add_rule",
                    "arguments": {"text": rule_text},
                    "label": "注入业务约束",
                    "summary": rule_text,
                }
            )

        m_veto = re.search(r"(?:否决|回滚|veto)\s*(r-\d+)", msg, flags=re.IGNORECASE)
        if m_veto:
            rid = m_veto.group(1)
            actions.append(
                {
                    "tool_name": "rsi_intervene_veto",
                    "arguments": {"round_id": rid, "reason": f"Copilot 辅助人工否决: {msg[:80]}"},
                    "label": f"否决并回滚 {rid}",
                    "summary": "将把冠军回滚到上一个未否决版本，并写入 EXPERIENCE.md",
                }
            )

        if any(k in lower for k in ("发布", "上线", "托管", "publish", "deploy")):
            actions.append(
                {
                    "tool_name": "rsi_host_publish",
                    "arguments": {"note": "published via RSI Copilot"},
                    "label": f"发布当前冠军 ({ov.get('champion_round') or 'seed'}) 上线",
                    "summary": "校验 Holdout 后发布为托管版本，立即生效于 /v1/chat/completions 与 Playground",
                }
            )

        if any(k in lower for k in ("回流", "合并", "badcase", "feedback", "merge")) and len(fb["items"]) > 0:
            actions.append(
                {
                    "tool_name": "rsi_feedback_merge",
                    "arguments": {"dev_ratio": 0.7},
                    "label": f"合入 {len(fb['items'])} 条线上 Badcase 并升级数据集版本",
                    "summary": "按 70% dev / 30% holdout 分层合入并刷新 case_id 指纹",
                }
            )

        if any(k in lower for k in ("基线", "baseline")) and self.registry.get_tool("rsi_run_baseline"):
            actions.append(
                {
                    "tool_name": "rsi_run_baseline",
                    "arguments": {},
                    "label": "运行种子基线评测 (dev + holdout)",
                    "summary": "对当前 seed 产物运行完整 dev 与 holdout 评分并记录不可变基线快照",
                }
            )

        if any(k in lower for k in ("启动演进", "跑几轮", "继续演进", "start run", "开始跑", "开始演进")) and self.registry.get_tool("rsi_start_run"):
            m_n = re.search(r"(\d+)\s*(?:轮|rounds?)", lower)
            n_rounds = int(m_n.group(1)) if m_n else 3
            actions.append(
                {
                    "tool_name": "rsi_start_run",
                    "arguments": {"rounds": n_rounds},
                    "label": f"启动后台演进（{n_rounds} 轮）",
                    "summary": f"使用当前配置（algo={ov['algo']}）在后台运行 {n_rounds} 轮演进",
                }
            )

        if any(k in lower for k in ("停止", "终止", "stop job", "cancel")) and self.registry.get_tool("rsi_stop_job"):
            actions.append(
                {
                    "tool_name": "rsi_stop_job",
                    "arguments": {},
                    "label": "停止当前后台任务",
                    "summary": "安全终止正在运行的演进或基线子进程",
                }
            )

        # Config switch intent (algo / improver)
        algos = ("hyperband", "successive_halving", "map_elites", "gepa", "harness2", "hill_climb")
        improvers = ("antigravity", "claude_code", "codex", "cursor", "gemini_cli", "opencode", "aider", "piagent")
        matched_algo = next((a for a in algos if a in lower), None)
        matched_imp = next((i for i in improvers if i in lower), None)
        if (matched_algo or matched_imp) and any(k in lower for k in ("切换", "改为", "换成", "使用", "switch", "use", "set")):
            cfg_args: dict[str, Any] = {}
            parts: list[str] = []
            if matched_algo:
                cfg_args["algo"] = matched_algo
                parts.append(f"算法={matched_algo}")
            if matched_imp:
                cfg_args["improver_kind"] = matched_imp
                parts.append(f"Agent={matched_imp}")
            actions.append(
                {
                    "tool_name": "rsi_update_config",
                    "arguments": cfg_args,
                    "label": f"更新配置：{' · '.join(parts)}",
                    "summary": "经 Schema 校验后原子写回当前项目的 evolve.yaml",
                }
            )

        return actions

    def _try_llm_reply(
        self,
        msg: str,
        *,
        ov: dict[str, Any],
        sl: dict[str, Any],
        fb: dict[str, Any],
        rel: dict[str, Any],
        imp_info: dict[str, Any] | None,
        proposed_actions: list[dict[str, Any]],
        history: list[dict[str, str]],
    ) -> tuple[str | None, list[dict[str, Any]]]:
        base_url, api_key, model = self._llm_config()
        if not (base_url and api_key and model):
            return None, []

        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        write_tools = [
            {"name": t.name, "description": t.description, "schema": t.input_schema}
            for t in self.registry.list_tools()
            if t.risk == "write"
        ]
        context = {
            "overview": ov,
            "weakest_slices": sl["groups"][:5],
            "pending_feedback_count": len(fb["items"]),
            "active_hosted_release": rel["active_release"],
            "ready_cli_agents": imp_info["ready"] if imp_info else None,
            "already_proposed_actions": [a["label"] for a in proposed_actions],
            "available_write_tools": write_tools,
        }
        messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    "You are RSI Agent, the embedded control-plane copilot inside little-c-cat-rsi. "
                    "Respond concisely in Chinese grounded ONLY in the live telemetry JSON. Never fabricate metrics. "
                    "Return STRICT JSON with schema: "
                    '{"reply": "<concise Chinese response>", "actions": [{"tool_name": "...", "arguments": {...}, "label": "...", "summary": "..."}]}. '
                    "Only include items in `actions` from `available_write_tools` when the user clearly asks to perform a write/control action "
                    "not already covered by `already_proposed_actions`."
                ),
            }
        ]
        for turn in history[-8:]:
            role = turn.get("role")
            content = str(turn.get("content", "")).strip()
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content[:800]})
        messages.append(
            {
                "role": "user",
                "content": f"Live Telemetry:\n{json.dumps(context, ensure_ascii=False)}\n\nUser message: {msg}",
            }
        )

        body = json.dumps({"model": model, "temperature": 0.2, "messages": messages}).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        try:
            opener = (
                urllib.request.build_opener(urllib.request.ProxyHandler({}))
                if ("127.0.0.1" in endpoint or "localhost" in endpoint)
                else urllib.request.build_opener()
            )
            with opener.open(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw_content = str(data["choices"][0]["message"]["content"]).strip()
            m = re.search(r"\{.*\}", raw_content, flags=re.DOTALL)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed, dict) and isinstance(parsed.get("reply"), str):
                        valid_actions: list[dict[str, Any]] = []
                        for a in parsed.get("actions", []) or []:
                            if (
                                isinstance(a, dict)
                                and isinstance(a.get("tool_name"), str)
                                and self.registry.get_tool(a["tool_name"]) is not None
                            ):
                                valid_actions.append(
                                    {
                                        "tool_name": a["tool_name"],
                                        "arguments": dict(a.get("arguments") or {}),
                                        "label": str(a.get("label") or a["tool_name"]),
                                        "summary": str(a.get("summary") or ""),
                                    }
                                )
                        return parsed["reply"].strip(), valid_actions
                except json.JSONDecodeError:
                    pass
            return raw_content, []
        except Exception:  # noqa: BLE001
            return None, []

    def _deterministic_reply(
        self,
        msg: str,
        ov: dict[str, Any],
        sl: dict[str, Any],
        fb: dict[str, Any],
        rel: dict[str, Any],
        imp_info: dict[str, Any] | None,
        proposed_actions: list[dict[str, Any]],
    ) -> str:
        lines: list[str] = []
        dev_s = f"{ov['dev_score']:.4f}" if ov.get("dev_score") is not None else "—"
        ho_s = f"{ov['holdout_score']:.4f}" if ov.get("holdout_score") is not None else "—"

        if imp_info is not None:
            ready = imp_info.get("ready") or []
            lines.append(f"本机已就绪的驱动 Agent：`{', '.join(ready) or '无'}`。你可以说「切换 Agent 为 codex」或点击顶部「Agent & 配置」进行切换。")

        if ov["total_rounds"] == 0:
            lines.append(
                f"当前项目 `{ov['adapter']}`（算法 `{ov['algo']}`）尚未运行演进。你可以直接说「运行基线」或「启动演进 3 轮」，也可以点击左上角「演示」先浏览完整数据。"
            )
        else:
            lines.append(
                f"当前项目 `{ov['adapter']}`（算法 `{ov['algo']}`）已运行 {ov['total_rounds']} 轮，冠军为 `{ov['champion_round'] or '—'}`，"
                f"dev={dev_s}，holdout={ho_s}，累计花费 ${ov['total_cost_usd']:.3f}。"
            )

        if sl["groups"]:
            weak = sl["groups"][0]
            lines.append(
                f"最弱能力切片：`{weak['group']}`（得分 {weak['score']:.4f}，失败 {weak['failed_cases']}/{weak['count']}），建议优先针对该分组优化。"
            )

        if ov.get("directives"):
            top_d = ov["directives"][0]
            lines.append(f"Overseer 告警 [{top_d['kind']}]：{top_d['message']}（建议：{top_d['suggestion']}）。")

        if any(k in msg.lower() for k in ("回流", "badcase", "merge")) and not fb["items"]:
            lines.append("当前线上 Badcase 收件箱为空（0 条待合入）。你可以在「托管与回流」页签中标记 Badcase 后再一键合入。")
        elif fb["items"]:
            lines.append(f"回流收件箱中有 {len(fb['items'])} 条待合入的线上 Badcase。")

        if rel["active_release"]:
            lines.append(f"托管服务当前在线版本：`{rel['active_release']}`。")

        if proposed_actions:
            lines.append("我已为你准备好下方可执行操作，点击「确认执行」即可生效。")

        return "\n\n".join(lines)
