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
    <div className="drawer-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div className="drawer-panel" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-head">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <strong className="mono" style={{ fontSize: 16 }}>
                {rec?.round ?? "加载中..."}
              </strong>
              {rec && <span className={`badge ${rec.gate.decision} mono`}>{rec.gate.decision}</span>}
              {rec && <span className="badge algo mono">{rec.algo}</span>}
            </div>
            {rec && (
              <div className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 3 }}>
                parent: {rec.parent} · sha: {rec.diff.sha} · {rec.eval_image}
              </div>
            )}
          </div>
          <button className="icon-btn" onClick={onClose} title="关闭 (Esc)">
            <IconClose size={15} />
            关闭
          </button>
        </div>

        <div className="drawer-body">
          {loading || !rec ? (
            <div style={{ color: "var(--ink-muted)", padding: 20 }}>正在读取轮次 Trace 明细...</div>
          ) : (
            <>
              {/* Metrics Summary */}
              <div className="grid2" style={{ marginBottom: 0 }}>
                <div className="card" style={{ padding: 12 }}>
                  <div className="kicker">dev / holdout</div>
                  <div className="mono" style={{ fontSize: 17, fontWeight: 700, marginTop: 4 }}>
                    <span style={{ color: "var(--cyan)" }}>
                      {rec.scores?.dev?.[primary]?.toFixed(4) ?? "—"}
                    </span>
                    <span style={{ color: "var(--ink-muted)", margin: "0 6px" }}>/</span>
                    <span style={{ color: "var(--amber)" }}>
                      {rec.scores?.holdout?.[primary]?.toFixed(4) ?? "—"}
                    </span>
                  </div>
                </div>
                <div className="card" style={{ padding: 12 }}>
                  <div className="kicker">改动 / 耗时 / 成本</div>
                  <div className="mono" style={{ fontSize: 13.5, fontWeight: 600, marginTop: 6 }}>
                    {rec.diff.files}f (<span className="diff-add">+{rec.diff.added}</span>/
                    <span className="diff-del">-{rec.diff.removed}</span>) · {rec.cost.wall_s.toFixed(1)}s ·{" "}
                    {rec.cost.usd == null ? "—" : `$${rec.cost.usd.toFixed(3)}`}
                  </div>
                </div>
              </div>

              <div className="card" style={{ padding: 12 }}>
                <div className="kicker">Gate 判定理由</div>
                <div style={{ marginTop: 4, fontSize: 13 }}>{rec.gate.reason || "—"}</div>
              </div>

              {/* Trace Timeline vs Raw JSON */}
              <div>
                <div className="card-header" style={{ marginBottom: 10 }}>
                  <div className="card-title">
                    阶段执行轨迹 ({detail.trace.length} 条事件)
                  </div>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      className={`filter-pill ${!rawMode ? "active" : ""}`}
                      onClick={() => setRawMode(false)}
                    >
                      时间轴
                    </button>
                    <button
                      className={`filter-pill ${rawMode ? "active" : ""}`}
                      onClick={() => setRawMode(true)}
                    >
                      Raw JSON
                    </button>
                    <button
                      className="icon-btn"
                      onClick={() => copyPayload(JSON.stringify(detail.trace, null, 2))}
                    >
                      <IconCopy size={12} />
                      {copied ? "已复制" : "复制"}
                    </button>
                  </div>
                </div>

                {detail.trace.length === 0 ? (
                  <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>该轮暂无 Trace 事件记录</div>
                ) : rawMode ? (
                  <pre className="code-block mono">{JSON.stringify(detail.trace, null, 2)}</pre>
                ) : (
                  <div className="timeline">
                    {detail.trace.map((ev, i) => {
                      const stage = String(ev.stage ?? ev.event ?? `event-${i + 1}`);
                      const status = String(ev.status ?? ev.decision ?? "info");
                      const dur = ev.duration_s ?? ev.wall_s;
                      const rest = { ...ev };
                      delete rest.stage;
                      delete rest.event;
                      delete rest.status;
                      return (
                        <div key={i} className="tl-item">
                          <span className={`tl-dot ${status}`} />
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 6 }}>
                            <strong className="mono" style={{ fontSize: 12.5 }}>{stage}</strong>
                            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                              {dur != null && (
                                <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                                  {Number(dur).toFixed(2)}s
                                </span>
                              )}
                              <span className={`badge ${status} mono`}>{status}</span>
                            </div>
                          </div>
                          {Object.keys(rest).length > 0 && (
                            <pre className="code-block mono" style={{ maxHeight: 140, fontSize: 11.5 }}>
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
