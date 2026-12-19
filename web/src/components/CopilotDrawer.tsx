import React, { useEffect, useRef, useState } from "react";
import { IconClose, IconSpark } from "../icons";
import type { CopilotAction, CopilotReply } from "../types";

interface ChatTurn {
  role: "user" | "assistant";
  text: string;
  traces?: { tool: string; summary: string }[];
  actions?: CopilotAction[];
}

interface CopilotStatus {
  llm_connected: boolean;
  model: string | null;
  mode: string;
  tool_count: number;
}

interface Props {
  open: boolean;
  demoMode: boolean;
  adapterName?: string;
  championRound?: string | null;
  jobRunning?: boolean;
  onClose: () => void;
  onExecuted: (msg: string) => void;
}

const STARTER_CARDS = [
  {
    title: "诊断演进瓶颈",
    desc: "读取能力切片与 Overseer 告警，定位最弱指标",
    text: "分析当前演进瓶颈和 Overseer 告警",
  },
  {
    title: "运行基线 / 演进",
    desc: "对当前项目运行基线或启动后台演进轮次",
    text: "帮我运行基线评测",
  },
  {
    title: "体检本机 Agent",
    desc: "检查已安装的 Claude/Codex/Cursor 等 CLI",
    text: "查看本机有哪些可用的 CLI Agent",
  },
  {
    title: "注入业务红线",
    desc: "向后续所有演进轮次追加不可违反的约束规则",
    text: "添加约束：输出 JSON 禁止修改已有字段名",
  },
];

export const CopilotDrawer: React.FC<Props> = ({
  open,
  demoMode,
  adapterName,
  championRound,
  jobRunning,
  onClose,
  onExecuted,
}) => {
  const [turns, setTurns] = useState<ChatTurn[]>([
    {
      role: "assistant",
      text: "已接管当前项目的 MCP 工具层。你可以直接点击下方快捷卡片，或用自然语言让我诊断瓶颈、运行基线、切换算法/Agent、锁定文件或发布托管版本（所有写操作执行前都会弹出确认卡）。",
    },
  ]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [executedKeys, setExecutedKeys] = useState<Record<string, boolean>>({});
  const [status, setStatus] = useState<CopilotStatus | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (demoMode) return;
    fetch("/api/copilot/status")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d) setStatus(d);
      })
      .catch(() => {});
  }, [demoMode, adapterName]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [turns, sending]);

  if (!open) return null;

  const sendMessage = async (text: string) => {
    const q = text.trim();
    if (!q || sending) return;
    setInput("");
    const historyPayload = turns.slice(-8).map((t) => ({ role: t.role, content: t.text }));
    setTurns((prev) => [...prev, { role: "user", text: q }]);

    if (demoMode) {
      const lower = q.toLowerCase();
      let reply =
        "演示模式诊断：最弱切片为 `tool_recovery`（0.4600，7/13 失败），r-0007 曾触发作弊拦截。建议锁定核心规则文件或针对 `tool_recovery` 注入约束。";
      let actions: CopilotAction[] | undefined;
      if (lower.includes("发布") || lower.includes("上线")) {
        reply = "演示模式：当前冠军 `r-0009` 已通过 Holdout 盲测（0.7420），可直接发布上线。";
        actions = [
          {
            tool_name: "rsi_host_publish",
            arguments: { note: "demo publish" },
            label: "发布冠军 r-0009 上线（演示）",
            summary: "演示确认卡片：退出演示模式后可真实发布至 /v1/chat/completions",
          },
        ];
      } else if (lower.includes("约束") || lower.includes("红线")) {
        reply = "演示模式：已解析业务约束规则，点击下方按钮可预览确认流程。";
        actions = [
          {
            tool_name: "rsi_intervene_add_rule",
            arguments: { text: q },
            label: "注入业务约束（演示）",
            summary: q,
          },
        ];
      } else if (lower.includes("agent") || lower.includes("体检")) {
        reply = "演示模式：已支持 Antigravity、Claude Code、Codex、Cursor、Gemini CLI、OpenCode、Aider、Pi Agent 等 10 种驱动 Agent，退出演示模式后将实时扫描本机 PATH。";
      }
      setTurns((prev) => [
        ...prev,
        {
          role: "assistant",
          text: reply,
          traces: [
            { tool: "rsi_get_overview", summary: "demo: workbuddy_bench, r-0009" },
            { tool: "rsi_get_slices", summary: "8 groups, weakest=tool_recovery" },
          ],
          actions,
        },
      ]);
      return;
    }

    setSending(true);
    try {
      const resp = await fetch("/api/copilot/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: q, history: historyPayload }),
      });
      const data: CopilotReply = await resp.json();
      if (!resp.ok) {
        setTurns((prev) => [
          ...prev,
          { role: "assistant", text: `接口返回异常 (${resp.status})：${(data as unknown as { detail?: string }).detail || "请检查后端日志"}` },
        ]);
        return;
      }
      setTurns((prev) => [
        ...prev,
        {
          role: "assistant",
          text: data.reply || "已完成检查。",
          traces: data.tool_traces,
          actions: data.proposed_actions,
        },
      ]);
    } catch (err) {
      setTurns((prev) => [...prev, { role: "assistant", text: `调用失败：${String(err)}` }]);
    } finally {
      setSending(false);
    }
  };

  const executeAction = async (act: CopilotAction, key: string) => {
    if (demoMode) {
      setExecutedKeys((prev) => ({ ...prev, [key]: true }));
      setTurns((prev) => [...prev, { role: "assistant", text: `演示模式已模拟执行「${act.label}」。` }]);
      onExecuted(`演示模式模拟：${act.label}`);
      return;
    }
    const resp = await fetch("/api/copilot/execute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tool_name: act.tool_name, arguments: act.arguments }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      setTurns((prev) => [...prev, { role: "assistant", text: `执行失败：${data.detail || "未知错误"}` }]);
      return;
    }
    setExecutedKeys((prev) => ({ ...prev, [key]: true }));
    setTurns((prev) => [
      ...prev,
      { role: "assistant", text: `已执行「${act.label}」：\n${JSON.stringify(data.result, null, 2)}` },
    ]);
    onExecuted(`Agent 已执行：${act.label}`);
  };

  const isFresh = turns.length <= 1;

  return (
    <aside className="agent-dock" aria-label="RSI Agent 主控台">
      <div className="agent-dock-header">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className="live-dot" style={{ background: "var(--signal-active)" }} />
          <IconSpark size={15} />
          <strong style={{ fontSize: 14 }}>RSI Agent</strong>
          <span className="pill mono" style={{ fontSize: 10.5, padding: "1px 6px" }}>
            {demoMode ? "DEMO" : status?.llm_connected ? `LLM · ${status.model}` : "MCP 规则"}
          </span>
        </div>
        <button className="ctrl-btn" style={{ padding: "4px 8px", fontSize: 12 }} onClick={onClose} title="收起右侧 Agent 面板">
          <IconClose size={13} />
          收起
        </button>
      </div>

      <div className="agent-dock-context mono">
        <span>{adapterName || "未连接"}</span>
        <span style={{ opacity: 0.4 }}>·</span>
        <span>冠军 {championRound || "—"}</span>
        <span style={{ marginLeft: "auto", color: jobRunning ? "var(--signal-active)" : "var(--ink-muted)" }}>
          {jobRunning ? "● 运行中" : demoMode ? "演示" : `${status?.tool_count ?? 14} 工具`}
        </span>
      </div>

      <div className="agent-dock-messages" ref={scrollRef}>
        {turns.map((t, idx) => (
          <div
            key={idx}
            className="panel"
            style={{
              padding: "10px 12px",
              background: t.role === "user" ? "var(--signal-active-soft)" : "var(--surface-well)",
              borderColor: t.role === "user" ? "rgba(56, 217, 169, 0.35)" : "var(--rule)",
            }}
          >
            <div className="cell-label" style={{ marginBottom: 4 }}>
              {t.role === "user" ? "你" : "RSI Agent"}
            </div>
            <div style={{ fontSize: 12.5, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{t.text}</div>

            {t.traces && t.traces.length > 0 && (
              <div className="mono" style={{ marginTop: 8, fontSize: 10.5, color: "var(--ink-muted)" }}>
                MCP：{t.traces.map((tr) => `${tr.tool}(${tr.summary})`).join(" · ")}
              </div>
            )}

            {t.actions && t.actions.length > 0 && (
              <div className="directive-stack" style={{ marginTop: 8 }}>
                {t.actions.map((act, aIdx) => {
                  const key = `${idx}-${aIdx}-${act.tool_name}`;
                  const done = Boolean(executedKeys[key]);
                  return (
                    <div key={key} className="directive-row">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <strong style={{ fontSize: 12 }}>{act.label}</strong>
                        <button
                          className={done ? "ctrl-btn" : "action-primary"}
                          style={{ padding: "4px 10px", fontSize: 11.5 }}
                          disabled={done}
                          onClick={() => executeAction(act, key)}
                        >
                          {done ? "已执行 ✓" : "确认执行"}
                        </button>
                      </div>
                      <div style={{ fontSize: 11.5, color: "var(--ink-secondary)" }}>{act.summary}</div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        ))}

        {isFresh && (
          <div className="agent-action-grid">
            {STARTER_CARDS.map((card) => (
              <button key={card.title} type="button" className="agent-action-card" onClick={() => sendMessage(card.text)}>
                <span className="agent-action-title">{card.title}</span>
                <span className="agent-action-desc">{card.desc}</span>
              </button>
            ))}
          </div>
        )}

        {sending && (
          <div className="panel-note mono" style={{ fontSize: 11.5 }}>
            正在调用 MCP 工具与模型分析中...
          </div>
        )}
      </div>

      {!isFresh && (
        <div className="agent-dock-prompts" style={{ borderTop: "1px solid var(--rule)", borderBottom: "none" }}>
          {STARTER_CARDS.map((c) => (
            <button key={c.title} className="filter-chip" style={{ fontSize: 11 }} onClick={() => sendMessage(c.text)}>
              {c.title}
            </button>
          ))}
        </div>
      )}

      <form
        className="agent-dock-composer"
        onSubmit={(e) => {
          e.preventDefault();
          sendMessage(input);
        }}
      >
        <input
          className="field-input"
          style={{ flex: 1, minWidth: 0 }}
          placeholder="输入指令：运行基线 / 切换 codex / 分析瓶颈..."
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        <button type="submit" className="action-primary" style={{ padding: "6px 12px" }} disabled={sending}>
          {sending ? "..." : "发送"}
        </button>
      </form>
    </aside>
  );
};
