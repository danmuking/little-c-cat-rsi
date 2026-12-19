import React, { useEffect, useRef, useState } from "react";
import { IconClose, IconSpark } from "../icons";
import type { CopilotAction, CopilotReply } from "../types";

interface ChatTurn {
  role: "user" | "assistant";
  text: string;
  traces?: { tool: string; summary: string }[];
  actions?: CopilotAction[];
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
    title: "发布冠军上线",
    desc: "将通过 Holdout 的冠军发布为托管推理版本",
    text: "帮我发布当前冠军上线",
  },
  {
    title: "合并回流 Badcase",
    desc: "把线上收集的 Badcase 分层合入新数据集",
    text: "合并收件箱里的线上 Badcase 回流数据",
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
      text: "已接管当前项目的 MCP 工具层。你可以直接点击下方快捷卡片，或用自然语言让我诊断瓶颈、锁定文件、否决轮次、合并回流或发布托管版本（所有写操作执行前都会弹出确认卡）。",
    },
  ]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);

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
    setTurns((prev) => [...prev, { role: "user", text: q }]);

    if (demoMode) {
      setTurns((prev) => [
        ...prev,
        {
          role: "assistant",
          text: "当前处于演示模式：检测到最弱切片为 `tool_recovery`（0.4600，7/13 失败），且 r-0007 曾触发作弊告警。退出演示模式连接本地服务后，我可直接调用 MCP 工具为你执行诊断与控制操作。",
          traces: [
            { tool: "rsi_get_overview", summary: "demo: workbuddy_bench, r-0009" },
            { tool: "rsi_get_slices", summary: "8 groups, weakest=tool_recovery" },
          ],
        },
      ]);
      return;
    }

    setSending(true);
    try {
      const resp = await fetch("/api/copilot/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: q }),
      });
      const data: CopilotReply = await resp.json();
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

  const executeAction = async (act: CopilotAction) => {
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
          <span className="pill mono" style={{ fontSize: 10.5, padding: "1px 6px" }}>MCP</span>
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
          {jobRunning ? "● 运行中" : demoMode ? "演示" : "就绪"}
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
                {t.actions.map((act, aIdx) => (
                  <div key={aIdx} className="directive-row">
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <strong style={{ fontSize: 12 }}>{act.label}</strong>
                      <button
                        className="action-primary"
                        style={{ padding: "4px 10px", fontSize: 11.5 }}
                        onClick={() => executeAction(act)}
                      >
                        确认执行
                      </button>
                    </div>
                    <div style={{ fontSize: 11.5, color: "var(--ink-secondary)" }}>{act.summary}</div>
                  </div>
                ))}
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
            正在调用 MCP 工具分析中...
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
          placeholder="输入自然语言指令，例如：分析瓶颈 / 锁定文件..."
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
