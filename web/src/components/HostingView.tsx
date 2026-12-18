import React, { useState } from "react";
import { IconCopy } from "../icons";
import type { FeedbackPayload, HostedListPayload } from "../types";

interface Props {
  adapterName: string;
  demoMode: boolean;
  hosted: HostedListPayload;
  feedback: FeedbackPayload;
  onRefresh: () => void;
  onNotify: (msg: string) => void;
}

export const HostingView: React.FC<Props> = ({
  adapterName,
  demoMode,
  hosted,
  feedback,
  onRefresh,
  onNotify,
}) => {
  const [inputVal, setInputVal] = useState("");
  const [invoking, setInvoking] = useState(false);
  const [lastOutput, setLastOutput] = useState<{
    output: string;
    latency_ms: number;
    release_id: string;
    mode: string;
  } | null>(null);
  const [flagOpen, setFlagOpen] = useState(false);
  const [expectedVal, setExpectedVal] = useState("");
  const [fbGroup, setFbGroup] = useState("online");
  const [fbReason, setFbReason] = useState("");
  const [copiedCurl, setCopiedCurl] = useState(false);

  const pendingItems = feedback.items.filter((i) => i.status === "pending");
  const curlCmd = `curl -s http://127.0.0.1:8765/v1/chat/completions -H "Content-Type: application/json" -d '{"model":"${adapterName}","messages":[{"role":"user","content":"测试输入"}]}'`;

  const handlePublish = async () => {
    if (demoMode) {
      onNotify("演示模式下已模拟发布当前冠军");
      return;
    }
    const resp = await fetch("/api/hosted/publish", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ require_holdout: true }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      onNotify(data.detail || "发布失败");
      return;
    }
    onNotify(`已发布托管版本 ${data.release_id} (${data.round_id})`);
    onRefresh();
  };

  const handleRollback = async (releaseId: string) => {
    if (demoMode) return;
    const resp = await fetch("/api/hosted/rollback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ release_id: releaseId }),
    });
    if (resp.ok) {
      onNotify(`已回滚线上托管版本至 ${releaseId}`);
      onRefresh();
    }
  };

  const handleInvoke = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!inputVal.trim()) return;
    if (demoMode) {
      setLastOutput({
        output: `[演示托管输出] 已使用 ${adapterName} 当前冠军处理输入：${inputVal}`,
        latency_ms: 42.5,
        release_id: "rel-001",
        mode: "demo",
      });
      return;
    }
    setInvoking(true);
    try {
      const resp = await fetch("/api/hosted/invoke", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input: inputVal }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        onNotify(data.detail || "调用失败，请先发布托管版本");
        return;
      }
      setLastOutput(data);
    } finally {
      setInvoking(false);
    }
  };

  const handleIngestBadcase = async () => {
    if (!expectedVal.trim()) {
      onNotify("请填写期望正确输出");
      return;
    }
    if (demoMode) {
      onNotify("演示模式下已记录 1 条 Badcase（自动脱敏 PII）");
      setFlagOpen(false);
      return;
    }
    const resp = await fetch("/api/feedback/ingest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        input: inputVal,
        expected: expectedVal,
        actual_output: lastOutput?.output ?? "",
        group: fbGroup.trim() || "online",
        reason: fbReason.trim(),
        source: "playground",
        redact_pii: true,
      }),
    });
    if (resp.ok) {
      onNotify("已自动脱敏并加入在线回流收件箱");
      setFlagOpen(false);
      setExpectedVal("");
      setFbReason("");
      onRefresh();
    }
  };

  const handleMergeFeedback = async () => {
    if (demoMode) {
      onNotify("演示模式下已分层合入数据集并升级版本");
      return;
    }
    const resp = await fetch("/api/feedback/merge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dev_ratio: 0.7 }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      onNotify(data.detail || "合入失败");
      return;
    }
    onNotify(`已合入 ${data.merged} 条线上 Badcase（dev +${data.dev_added} / holdout +${data.holdout_added}），数据集升级为 ${data.version?.version}`);
    onRefresh();
  };

  return (
    <div className="asymmetric-grid">
      {/* Left: Hosted Playground + Mark as Badcase Flywheel */}
      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 className="panel-title">在线试用 Playground（托管产物直接调用）</h2>
            <div className="panel-note" style={{ marginTop: 2 }}>
              直接调用当前已发布的托管版本，不满意可一键标记为线上 Badcase 回流下一轮 RSI
            </div>
          </div>
          <span className={`pill mono ${hosted.active_release ? "promote" : "reject"}`}>
            {hosted.active_release ? `在线 ${hosted.active_release}` : "尚未发布"}
          </span>
        </div>

        <form onSubmit={handleInvoke} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <textarea
            className="field-input mono"
            rows={4}
            placeholder="输入业务测试内容，体验当前托管冠军版本的实时输出..."
            value={inputVal}
            onChange={(e) => setInputVal(e.target.value)}
          />
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="ctrl-btn mono"
              style={{ fontSize: 11.5 }}
              onClick={() => {
                navigator.clipboard?.writeText(curlCmd).catch(() => {});
                setCopiedCurl(true);
                setTimeout(() => setCopiedCurl(false), 1400);
              }}
            >
              <IconCopy size={12} />
              {copiedCurl ? "已复制 OpenAI 兼容 curl" : "复制 OpenAI API 调用示例"}
            </button>
            <button type="submit" className="action-primary" disabled={invoking}>
              {invoking ? "调用中..." : "调用托管产物"}
            </button>
          </div>
        </form>

        {lastOutput && (
          <div style={{ marginTop: 16 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <span className="cell-label mono">
                输出（{lastOutput.release_id} · {lastOutput.mode} · {lastOutput.latency_ms}ms）
              </span>
              <button
                className="ctrl-btn"
                style={{ color: "var(--signal-holdout)", borderColor: "var(--signal-holdout)" }}
                onClick={() => setFlagOpen((v) => !v)}
              >
                标为 Badcase 回流
              </button>
            </div>
            <pre className="json-well mono" style={{ maxHeight: 240 }}>
              {lastOutput.output || "(空输出)"}
            </pre>

            {flagOpen && (
              <div className="directive-row" style={{ marginTop: 12 }}>
                <strong style={{ fontSize: 13 }}>回流至下一轮 RSI（自动脱敏 PII）</strong>
                <div className="form-grid2" style={{ marginTop: 6 }}>
                  <input
                    className="field-input"
                    placeholder="分组名称（如 billing / refund）"
                    value={fbGroup}
                    onChange={(e) => setFbGroup(e.target.value)}
                  />
                  <input
                    className="field-input"
                    placeholder="失败原因（可选）"
                    value={fbReason}
                    onChange={(e) => setFbReason(e.target.value)}
                  />
                </div>
                <textarea
                  className="field-input mono"
                  rows={2}
                  placeholder="填写该输入对应的期望正确输出..."
                  value={expectedVal}
                  onChange={(e) => setExpectedVal(e.target.value)}
                  style={{ marginTop: 6 }}
                />
                <div style={{ display: "flex", justifyContent: "flex-end", gap: 6, marginTop: 6 }}>
                  <button className="ctrl-btn" onClick={() => setFlagOpen(false)}>取消</button>
                  <button className="action-primary" onClick={handleIngestBadcase}>确认回流收件箱</button>
                </div>
              </div>
            )}
          </div>
        )}
      </section>

      {/* Right: Hosted Release Manager + Online Badcase Feedback Inbox */}
      <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
        <section className="panel">
          <div className="panel-head">
            <h2 className="panel-title">托管版本管理与一键回滚</h2>
            <button className="action-primary" onClick={handlePublish}>
              发布当前冠军上线
            </button>
          </div>

          {hosted.releases.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--ink-muted)" }}>
              尚未发布托管版本。点击右上角即可将通过 Holdout 验收的冠军发布为在线服务（同时支持 `/v1/chat/completions`）。
            </div>
          ) : (
            <div className="directive-stack">
              {hosted.releases.map((r) => (
                <div
                  key={r.release_id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "9px 12px",
                    borderRadius: 6,
                    background: "var(--surface-well)",
                    border: "1px solid var(--rule)",
                  }}
                >
                  <div>
                    <div className="mono" style={{ fontSize: 13 }}>
                      <strong>{r.release_id}</strong> ({r.round_id} / {r.sha})
                      {r.active && <span className="pill promote" style={{ marginLeft: 8 }}>线上运行中</span>}
                    </div>
                    {r.note && <div style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>{r.note}</div>}
                  </div>
                  {!r.active && (
                    <button className="ctrl-btn" onClick={() => handleRollback(r.release_id)}>
                      回滚到此版
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="panel">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">在线 Badcase 回流收件箱（{pendingItems.length} 条待合入）</h2>
              <div className="panel-note">自动按 70% dev / 30% holdout 分层合入并升级数据集版本</div>
            </div>
            <button
              className="action-primary"
              disabled={pendingItems.length === 0 && !demoMode}
              onClick={handleMergeFeedback}
            >
              分层合入数据集
            </button>
          </div>

          {pendingItems.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--ink-muted)" }}>
              收件箱暂无待合入样本。可在左侧 Playground 标记 Badcase，或通过 `POST /api/feedback/ingest` 接入线上日志。
            </div>
          ) : (
            <div className="directive-stack">
              {pendingItems.slice(0, 8).map((it) => (
                <div key={it.feedback_id} className="directive-row">
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }} className="mono">
                    <strong>{it.feedback_id} ({it.group})</strong>
                    <span style={{ color: "var(--ink-muted)" }}>{it.source}</span>
                  </div>
                  <div className="mono" style={{ fontSize: 12, color: "var(--ink-secondary)" }}>
                    输入：{typeof it.input === "string" ? it.input : JSON.stringify(it.input)}
                  </div>
                </div>
              ))}
            </div>
          )}

          {feedback.versions.length > 0 && (
            <div className="panel-note mono" style={{ marginTop: 10 }}>
              数据集版本记录：{feedback.versions.map((v) => `${v.version} (+${v.merged_count})`).join(" / ")}
            </div>
          )}
        </section>
      </div>
    </div>
  );
};
