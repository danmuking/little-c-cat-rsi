import React, { useState } from "react";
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
  onClose: () => void;
  onExecuted: (msg: string) => void;
}

const QUICK_PROMPTS = [
  "分析当前演进瓶颈和 Overseer 告警",
  "帮我发布当前冠军上线",
  "合并收件箱里的线上 Badcase 回流数据",
  "添加约束：输出 JSON 禁止修改已有字段名",
];

export const CopilotDrawer: React.FC<Props> = ({ open, demoMode, onClose, onExecuted }) => {
  const [turns, setTurns] = useState<ChatTurn[]>([
    {
      role: "assistant",
      text: "我是内置 RSI 副驾驶（复用与对外 MCP 相同的工具层）。你可以让我分析能力切片瓶颈、解释 Overseer 告警、注入业务约束、否决轮次或发布托管版本——所有写操作都会先给你确认卡片。",
    },
  ]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);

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
    onExecuted(`副驾驶已执行：${act.label}`);
  };

  return (
    <div className="drawer-mask" onClick={onClose} role="dialog" aria-modal="true">
      <div className="drawer-sheet" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <IconSpark size={16} />
            <strong style={{ fontSize: 15 }}>RSI 内置 AI 副驾驶（MCP Tool 驱动）</strong>
          </div>
          <button className="ctrl-btn" onClick={onClose}>
            <IconClose size={15} />
            关闭
          </button>
        </div>

        <div className="drawer-content" style={{ gap: 12 }}>
          <div className="filter-row">
            {QUICK_PROMPTS.map((qp) => (
              <button key={qp} className="filter-chip" onClick={() => sendMessage(qp)}>
                {qp}
              </button>
            ))}
          </div>

          <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: 10 }}>
            {turns.map((t, idx) => (
              <div
                key={idx}
                className="panel"
                style={{
                  padding: "11px 14px",
                  background: t.role === "user" ? "var(--signal-active-soft)" : "var(--surface-well)",
                  borderColor: t.role === "user" ? "rgba(56, 217, 169, 0.35)" : "var(--rule)",
                }}
              >
                <div className="cell-label" style={{ marginBottom: 4 }}>
                  {t.role === "user" ? "你" : "RSI Copilot"}
                </div>
                <div style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>{t.text}</div>

                {t.traces && t.traces.length > 0 && (
                  <div className="mono" style={{ marginTop: 8, fontSize: 11, color: "var(--ink-muted)" }}>
                    已调只读工具：{t.traces.map((tr) => `${tr.tool}(${tr.summary})`).join(" | ")}
                  </div>
                )}

                {t.actions && t.actions.length > 0 && (
                  <div className="directive-stack" style={{ marginTop: 10 }}>
                    {t.actions.map((act, aIdx) => (
                      <div key={aIdx} className="directive-row">
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                          <strong style={{ fontSize: 12.5 }}>{act.label}</strong>
                          <button className="action-primary" style={{ padding: "4px 10px", fontSize: 12 }} onClick={() => executeAction(act)}>
                            确认执行
                          </button>
                        </div>
                        <div style={{ fontSize: 12, color: "var(--ink-secondary)" }}>{act.summary}</div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              sendMessage(input);
            }}
            style={{ display: "flex", gap: 8, paddingTop: 8, borderTop: "1px solid var(--rule)" }}
          >
            <input
              className="field-input"
              style={{ flex: 1 }}
              placeholder="输入指令，例如：分析瓶颈 / 锁定 artifact/core.py / 发布上线..."
              value={input}
              onChange={(e) => setInput(e.target.value)}
            />
            <button type="submit" className="action-primary" disabled={sending}>
              {sending ? "思考中" : "发送"}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
};
