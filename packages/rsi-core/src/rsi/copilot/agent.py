from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any

from rsi.mcp.tools import RsiToolRegistry


class RsiCopilot:
    """In-page RSI Control-Plane Copilot Agent powered by RsiToolRegistry.

    - Automatically executes read-only tools to ground diagnosis in real metrics.
    - Proposes write/control actions as confirmable action cards (Human-in-the-Loop).
    - Uses OpenAI-compatible LLM when MODEL_BASE_URL + MODEL_API_KEY are configured,
      with a deterministic diagnostic fallback when offline.
    """

    def __init__(self, registry: RsiToolRegistry) -> None:
        self.registry = registry

    def chat(self, message: str) -> dict[str, Any]:
        msg = message.strip()
        tool_traces: list[dict[str, Any]] = []
        proposed_actions: list[dict[str, Any]] = []

        # Always ground context with live overview & slices (read-only)
        ov = self.registry.call("rsi_get_overview", {})
        tool_traces.append({"tool": "rsi_get_overview", "summary": f"adapter={ov['adapter']}, rounds={ov['total_rounds']}, champ={ov['champion_round']}"})
        sl = self.registry.call("rsi_get_slices", {})
        tool_traces.append({"tool": "rsi_get_slices", "summary": f"{len(sl['groups'])} groups"})
        fb = self.registry.call("rsi_list_feedback", {"status": "pending"})
        tool_traces.append({"tool": "rsi_list_feedback", "summary": f"{len(fb['items'])} pending badcases"})
        rel = self.registry.call("rsi_list_hosted_releases", {})
        tool_traces.append({"tool": "rsi_list_hosted_releases", "summary": f"active={rel['active_release']}"})

        # Detect actionable user intents and prepare confirmable write cards
        lower = msg.lower()

        # 1. Lock file intent
        m_lock = re.search(r"(?:锁定|lock)\s+([^\s，。,]+)", msg, flags=re.IGNORECASE)
        if m_lock:
            target = m_lock.group(1)
            proposed_actions.append(
                {
                    "tool_name": "rsi_intervene_lock",
                    "arguments": {"path": target, "action": "lock"},
                    "label": f"锁定文件 {target}",
                    "summary": "锁定后 Improver 修改该文件将被 Stage 2 强制拦截",
                }
            )

        # 2. Add business rule intent
        m_rule = re.search(r"(?:添加约束|加一条规则|补充规则|add rule)[：:\s]+(.+)", msg, flags=re.IGNORECASE)
        if m_rule:
            rule_text = m_rule.group(1).strip()
            proposed_actions.append(
                {
                    "tool_name": "rsi_intervene_add_rule",
                    "arguments": {"text": rule_text},
                    "label": "注入业务约束",
                    "summary": rule_text,
                }
            )

        # 3. Veto round intent
        m_veto = re.search(r"(?:否决|回滚|veto)\s*(r-\d+)", msg, flags=re.IGNORECASE)
        if m_veto:
            rid = m_veto.group(1)
            proposed_actions.append(
                {
                    "tool_name": "rsi_intervene_veto",
                    "arguments": {"round_id": rid, "reason": f"Copilot 辅助人工否决: {msg[:80]}"},
                    "label": f"否决并回滚 {rid}",
                    "summary": "将把冠军回滚到上一个未否决版本，并写入 EXPERIENCE.md",
                }
            )

        # 4. Publish hosted release intent
        if any(k in lower for k in ("发布", "上线", "托管", "publish", "deploy")):
            proposed_actions.append(
                {
                    "tool_name": "rsi_host_publish",
                    "arguments": {"note": "published via RSI Copilot"},
                    "label": f"发布当前冠军 ({ov.get('champion_round') or 'seed'}) 上线",
                    "summary": "校验 Holdout 后发布为托管版本，立即生效于 /v1/chat/completions 与 Playground",
                }
            )

        # 5. Merge online badcases intent
        if any(k in lower for k in ("回流", "合并", "badcase", "feedback", "merge")) and len(fb["items"]) > 0:
            proposed_actions.append(
                {
                    "tool_name": "rsi_feedback_merge",
                    "arguments": {"dev_ratio": 0.7},
                    "label": f"合入 {len(fb['items'])} 条线上 Badcase 并升级数据集版本",
                    "summary": "按 70% dev / 30% holdout 分层合入并刷新 case_id 指纹",
                }
            )

        # 6. Start run intent
        if any(k in lower for k in ("启动演进", "跑几轮", "继续演进", "start run", "开始跑")) and self.registry.get_tool("rsi_start_run"):
            m_n = re.search(r"(\d+)\s*(?:轮|rounds?)", lower)
            n_rounds = int(m_n.group(1)) if m_n else 3
            proposed_actions.append(
                {
                    "tool_name": "rsi_start_run",
                    "arguments": {"rounds": n_rounds},
                    "label": f"启动后台演进（{n_rounds} 轮）",
                    "summary": f"使用当前配置（algo={ov['algo']}）在后台运行 {n_rounds} 轮演进",
                }
            )

        # Try optional live LLM synthesis when configured, else clean grounded deterministic reply
        reply = self._try_llm_reply(msg, ov, sl, fb, rel, proposed_actions)
        if reply is None:
            reply = self._deterministic_reply(msg, ov, sl, fb, rel, proposed_actions)

        return {
            "reply": reply,
            "tool_traces": tool_traces,
            "proposed_actions": proposed_actions,
        }

    def _try_llm_reply(
        self,
        msg: str,
        ov: dict[str, Any],
        sl: dict[str, Any],
        fb: dict[str, Any],
        rel: dict[str, Any],
        proposed_actions: list[dict[str, Any]],
    ) -> str | None:
        base_url = os.environ.get("MODEL_BASE_URL", "").rstrip("/")
        api_key = os.environ.get("MODEL_API_KEY", "")
        model = os.environ.get("MODEL_NAME", "")
        if not (base_url and api_key and model):
            return None

        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        context = {
            "overview": ov,
            "weakest_slices": sl["groups"][:3],
            "pending_feedback_count": len(fb["items"]),
            "active_hosted_release": rel["active_release"],
            "proposed_actions": [a["label"] for a in proposed_actions],
        }
        body = json.dumps(
            {
                "model": model,
                "temperature": 0.2,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are RSI Copilot inside little-c-cat-rsi. Answer concisely in Chinese using ONLY the provided live telemetry JSON. "
                            "Never fabricate numbers. If proposed_actions is non-empty, mention that the user can click '确认执行' below."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Telemetry:\n{json.dumps(context, ensure_ascii=False)}\n\nUser question: {msg}",
                    },
                ],
            }
        ).encode("utf-8")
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
            with opener.open(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return str(data["choices"][0]["message"]["content"]).strip()
        except Exception:  # noqa: BLE001
            return None

    def _deterministic_reply(
        self,
        msg: str,
        ov: dict[str, Any],
        sl: dict[str, Any],
        fb: dict[str, Any],
        rel: dict[str, Any],
        proposed_actions: list[dict[str, Any]],
    ) -> str:
        lines: list[str] = []
        dev_s = f"{ov['dev_score']:.4f}" if ov.get("dev_score") is not None else "—"
        ho_s = f"{ov['holdout_score']:.4f}" if ov.get("holdout_score") is not None else "—"
        lines.append(
            f"当前项目 `{ov['adapter']}`（算法 `{ov['algo']}`）已运行 {ov['total_rounds']} 轮，冠军为 `{ov['champion_round'] or '—'}`，"
            f"dev={dev_s}，holdout={ho_s}，累计花费 ${ov['total_cost_usd']:.3f}。"
        )

        if sl["groups"]:
            weak = sl["groups"][0]
            lines.append(
                f"当前最弱能力切片是 `{weak['group']}`（得分 {weak['score']:.4f}，失败 {weak['failed_cases']}/{weak['count']}），建议优先针对该分组优化。"
            )

        if ov.get("directives"):
            top_d = ov["directives"][0]
            lines.append(f"Overseer 告警 [{top_d['kind']}]：{top_d['message']}（建议：{top_d['suggestion']}）。")

        if fb["items"]:
            lines.append(f"回流收件箱中有 {len(fb['items'])} 条待合入的线上 Badcase。")

        lines.append(f"托管服务当前在线版本：`{rel['active_release'] or '尚未发布'}`。")

        if proposed_actions:
            lines.append("我已为你准备好下方可执行操作，点击「确认执行」即可生效。")

        return "\n\n".join(lines)
