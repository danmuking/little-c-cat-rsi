import React, { useState } from "react";
import { IconClose, IconCopy } from "../icons";
import type { RoundDetailPayload } from "../types";

interface Props {
  detail: RoundDetailPayload | null;
  loading: boolean;
  vetoedReason?: string;
  onVetoRound?: (roundId: string, reason: string) => void;
  onClose: () => void;
}

export const RoundDrawer: React.FC<Props> = ({ detail, loading, vetoedReason, onVetoRound, onClose }) => {
  const [viewTab, setViewTab] = useState<"timeline" | "diff" | "raw">("timeline");
  const [copied, setCopied] = useState(false);
  const [vetoOpen, setVetoOpen] = useState(false);
  const [vetoText, setVetoText] = useState("");

  if (!detail && !loading) return null;

  const rec = detail?.record;
  const primary = detail?.primary_metric ?? "score";
  const diffLines = (detail?.diff_text || "").split("\n");

  const copyPayload = (text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1400);
  };

  const submitVeto = () => {
    if (!rec || !onVetoRound) return;
    onVetoRound(rec.round, vetoText.trim() || "人工复核否决");
    setVetoText("");
    setVetoOpen(false);
  };

  return (
    <div className="drawer-mask" onClick={onClose} role="dialog" aria-modal="true">
      <div className="drawer-sheet" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong className="mono" style={{ fontSize: 16 }}>
                {rec?.round ?? "读取中"}
              </strong>
              {rec && <span className={`pill ${rec.gate.decision} mono`}>{rec.gate.decision}</span>}
              {rec && <span className="pill algo mono">{rec.algo}</span>}
              {vetoedReason && <span className="pill critical">已人工否决</span>}
            </div>
            {rec && (
              <div className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 3 }}>
                父代 {rec.parent}，提交 {rec.diff.sha}，镜像 {rec.eval_image}
              </div>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            {rec && rec.round !== "seed" && !vetoedReason && onVetoRound && (
              <button className="ctrl-btn" style={{ color: "var(--signal-fault)" }} onClick={() => setVetoOpen((v) => !v)}>
                否决此轮
              </button>
            )}
            <button className="ctrl-btn" onClick={onClose} title="关闭 (Esc)">
              <IconClose size={15} />
              关闭
            </button>
          </div>
        </div>

        <div className="drawer-content">
          {loading || !rec ? (
            <div style={{ color: "var(--ink-muted)", padding: 16 }}>正在加载该轮执行轨迹</div>
          ) : (
            <>
              {vetoOpen && (
                <div className="directive-row critical">
                  <strong style={{ fontSize: 13 }}>人工否决 {rec.round}（若为当前冠军将自动回滚）</strong>
                  <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
                    <input
                      className="search-input"
                      style={{ paddingLeft: 10 }}
                      placeholder="填写否决原因（将写入 EXPERIENCE.md 避免 AI 重复）"
                      value={vetoText}
                      onChange={(e) => setVetoText(e.target.value)}
                    />
                    <button className="ctrl-btn" style={{ borderColor: "var(--signal-fault)", color: "var(--signal-fault)" }} onClick={submitVeto}>
                      确认否决
                    </button>
                  </div>
                </div>
              )}

              {vetoedReason && (
                <div className="directive-row critical">
                  <strong style={{ fontSize: 12.5 }}>人工否决原因</strong>
                  <div style={{ fontSize: 13 }}>{vetoedReason}</div>
                </div>
              )}

              <div className="telemetry-strip" style={{ gridTemplateColumns: "1fr 1fr", marginBottom: 0 }}>
                <div className="telemetry-cell">
                  <span className="cell-label">dev 与 holdout 得分</span>
                  <div className="mono" style={{ fontSize: 17, fontWeight: 700 }}>
                    <span style={{ color: "var(--signal-active)" }}>
                      {rec.scores?.dev?.[primary]?.toFixed(4) ?? "—"}
                    </span>
                    <span style={{ color: "var(--ink-muted)", margin: "0 6px" }}>/</span>
                    <span style={{ color: "var(--signal-holdout)" }}>
                      {rec.scores?.holdout?.[primary]?.toFixed(4) ?? "—"}
                    </span>
                  </div>
                </div>
                <div className="telemetry-cell" style={{ borderRight: "none" }}>
                  <span className="cell-label">改动、耗时与开销</span>
                  <div className="mono" style={{ fontSize: 13.5, fontWeight: 600 }}>
                    {rec.diff.files} 文件 (<span className="diff-plus">+{rec.diff.added}</span>/
                    <span className="diff-minus">-{rec.diff.removed}</span>)，{rec.cost.wall_s.toFixed(1)}s，
                    {rec.cost.usd == null ? "—" : `$${rec.cost.usd.toFixed(3)}`}
                  </div>
                </div>
              </div>

              <div className="panel" style={{ padding: 14 }}>
                <div className="cell-label">门禁判定理由</div>
                <div style={{ marginTop: 4, fontSize: 13.5 }}>{rec.gate.reason || "—"}</div>
              </div>

              <div>
                <div className="panel-head" style={{ marginBottom: 10 }}>
                  <h3 className="panel-title">执行诊断</h3>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      className={`filter-chip ${viewTab === "timeline" ? "is-active" : ""}`}
                      onClick={() => setViewTab("timeline")}
                    >
                      时间轴 ({detail.trace.length})
                    </button>
                    <button
                      className={`filter-chip ${viewTab === "diff" ? "is-active" : ""}`}
                      onClick={() => setViewTab("diff")}
                    >
                      代码改动 Diff
                    </button>
                    <button
                      className={`filter-chip ${viewTab === "raw" ? "is-active" : ""}`}
                      onClick={() => setViewTab("raw")}
                    >
                      原始 JSON
                    </button>
                    <button
                      className="ctrl-btn"
                      onClick={() =>
                        copyPayload(viewTab === "diff" ? detail.diff_text || "" : JSON.stringify(detail.trace, null, 2))
                      }
                    >
                      <IconCopy size={12} />
                      {copied ? "已复制" : "复制"}
                    </button>
                  </div>
                </div>

                {viewTab === "diff" ? (
                  !detail.diff_text ? (
                    <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>该轮无代码 diff（基线或空改动）</div>
                  ) : (
                    <pre className="json-well mono" style={{ maxHeight: 420 }}>
                      {diffLines.map((line, i) => {
                        const color =
                          line.startsWith("+") && !line.startsWith("+++")
                            ? "var(--signal-active)"
                            : line.startsWith("-") && !line.startsWith("---")
                            ? "var(--signal-fault)"
                            : line.startsWith("@@")
                            ? "var(--signal-sealed)"
                            : undefined;
                        return (
                          <div key={i} style={{ color }}>
                            {line}
                          </div>
                        );
                      })}
                    </pre>
                  )
                ) : viewTab === "raw" ? (
                  <pre className="json-well mono">{JSON.stringify(detail.trace, null, 2)}</pre>
                ) : detail.trace.length === 0 ? (
                  <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>该轮未记录 Trace 事件</div>
                ) : (
                  <div className="trace-list">
                    {detail.trace.map((ev, i) => {
                      const stage = String(ev.stage ?? ev.event ?? `事件 ${i + 1}`);
                      const status = String(ev.status ?? ev.decision ?? "info");
                      const dur = ev.duration_s ?? ev.wall_s;
                      const rest = { ...ev };
                      delete rest.stage;
                      delete rest.event;
                      delete rest.status;
                      return (
                        <div key={i} className="trace-item">
                          <span className={`trace-dot ${status}`} />
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 6 }}>
                            <strong className="mono" style={{ fontSize: 12.5 }}>{stage}</strong>
                            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                              {dur != null && (
                                <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                                  {Number(dur).toFixed(2)}s
                                </span>
                              )}
                              <span className={`pill ${status} mono`}>{status}</span>
                            </div>
                          </div>
                          {Object.keys(rest).length > 0 && (
                            <pre className="json-well mono" style={{ maxHeight: 140, fontSize: 11.5 }}>
                              {JSON.stringify(rest, null, 2)}
                            </pre>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
