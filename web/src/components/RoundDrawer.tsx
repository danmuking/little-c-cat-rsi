import React, { useState } from "react";
import { IconClose, IconCopy } from "../icons";
import type { RoundDetailPayload } from "../types";

interface Props {
  detail: RoundDetailPayload | null;
  loading: boolean;
  onClose: () => void;
}

export const RoundDrawer: React.FC<Props> = ({ detail, loading, onClose }) => {
  const [rawMode, setRawMode] = useState(false);
  const [copied, setCopied] = useState(false);

  if (!detail && !loading) return null;

  const rec = detail?.record;
  const primary = detail?.primary_metric ?? "score";

  const copyPayload = (text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1400);
  };

  return (
    <div className="drawer-mask" onClick={onClose} role="dialog" aria-modal="true">
      <div className="drawer-sheet" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <strong className="mono" style={{ fontSize: 16 }}>
                {rec?.round ?? "读取中"}
              </strong>
              {rec && <span className={`pill ${rec.gate.decision} mono`}>{rec.gate.decision}</span>}
              {rec && <span className="pill algo mono">{rec.algo}</span>}
            </div>
            {rec && (
              <div className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 3 }}>
                父代 {rec.parent}，提交 {rec.diff.sha}，镜像 {rec.eval_image}
              </div>
            )}
          </div>
          <button className="ctrl-btn" onClick={onClose} title="关闭 (Esc)">
            <IconClose size={15} />
            关闭
          </button>
        </div>

        <div className="drawer-content">
          {loading || !rec ? (
            <div style={{ color: "var(--ink-muted)", padding: 16 }}>正在加载该轮执行轨迹</div>
          ) : (
            <>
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
                  <h3 className="panel-title">执行轨迹（{detail.trace.length} 条事件）</h3>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      className={`filter-chip ${!rawMode ? "is-active" : ""}`}
                      onClick={() => setRawMode(false)}
                    >
                      时间轴
                    </button>
                    <button
                      className={`filter-chip ${rawMode ? "is-active" : ""}`}
                      onClick={() => setRawMode(true)}
                    >
                      原始 JSON
                    </button>
                    <button
                      className="ctrl-btn"
                      onClick={() => copyPayload(JSON.stringify(detail.trace, null, 2))}
                    >
                      <IconCopy size={12} />
                      {copied ? "已复制" : "复制"}
                    </button>
                  </div>
                </div>

                {detail.trace.length === 0 ? (
                  <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>该轮未记录 Trace 事件</div>
                ) : rawMode ? (
                  <pre className="json-well mono">{JSON.stringify(detail.trace, null, 2)}</pre>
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
