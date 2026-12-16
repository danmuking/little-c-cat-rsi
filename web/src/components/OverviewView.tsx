import React, { useState } from "react";
import { IconCopy, IconCrown, IconShield } from "../icons";
import type { OverviewData, RoundRecord } from "../types";

const DECISION_COLORS: Record<string, string> = {
  promote: "var(--signal-active)",
  reject: "var(--ink-muted)",
  cheat_detected: "var(--signal-fault)",
  error: "var(--signal-holdout)",
};

interface Props {
  overview: OverviewData;
  rounds: RoundRecord[];
  primaryMetric: string;
  onJumpDecision: (decision: string) => void;
  onInspectRound: (roundId: string) => void;
}

export const OverviewView: React.FC<Props> = ({
  overview,
  rounds,
  primaryMetric,
  onJumpDecision,
  onInspectRound,
}) => {
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [hoveredDecision, setHoveredDecision] = useState<string | null>(null);

  const copyText = (key: string, text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedKey(key);
    setTimeout(() => setCopiedKey((prev) => (prev === key ? null : prev)), 1500);
  };

  const promoteRate =
    overview.total_rounds > 0
      ? ((overview.promotes / overview.total_rounds) * 100).toFixed(1)
      : "0.0";
  const avgCost =
    overview.total_rounds > 0 ? overview.total_cost_usd / overview.total_rounds : 0;
  const costPerPromote =
    overview.promotes > 0 ? overview.total_cost_usd / overview.promotes : null;

  const decisionEntries = Object.entries(overview.decision_counts).sort((a, b) => b[1] - a[1]);
  const totalDecisions = decisionEntries.reduce((acc, [, v]) => acc + v, 0);
  const recentRounds = [...rounds].reverse().slice(0, 6);

  const R = 56;
  const CIRC = 2 * Math.PI * R;
  let accFraction = 0;
  const ringSegments = decisionEntries.map(([k, v]) => {
    const frac = totalDecisions > 0 ? v / totalDecisions : 0;
    const len = Math.max(0, frac * CIRC - 3);
    const offset = -accFraction * CIRC;
    accFraction += frac;
    return { key: k, count: v, frac, len, offset, color: DECISION_COLORS[k] ?? "var(--signal-sealed)" };
  });

  const activeSeg = ringSegments.find((s) => s.key === hoveredDecision);

  return (
    <div>
      {/* Unified Hairline-Divided Telemetry Strip */}
      <div className="telemetry-strip">
        <div className="telemetry-cell">
          <span className="cell-label">演进总轮次</span>
          <span className="cell-value mono">{overview.total_rounds}</span>
          <div className="cell-sub">
            <span>晋级率</span>
            <span className="pill promote mono">{promoteRate}%</span>
          </div>
        </div>

        <div className="telemetry-cell">
          <span className="cell-label">晋级成功次数</span>
          <span className="cell-value mono" style={{ color: "var(--signal-active)" }}>
            {overview.promotes}
          </span>
          <div className="cell-sub">
            <span>淘汰与拦截 {Math.max(0, overview.total_rounds - overview.promotes)} 轮</span>
          </div>
        </div>

        <div className="telemetry-cell">
          <span className="cell-label">当前冠军版本</span>
          <span className="cell-value mono" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <IconCrown size={18} />
            <span>{overview.champion_round ?? "—"}</span>
          </span>
          <div className="cell-sub">
            {overview.champion_sha ? (
              <button
                className="ctrl-btn mono"
                style={{ padding: "2px 8px", fontSize: 11.5 }}
                onClick={() => copyText("sha", overview.champion_sha)}
              >
                <IconCopy size={12} />
                {copiedKey === "sha" ? "已复制" : overview.champion_sha}
              </button>
            ) : (
              <span>等待首轮晋级</span>
            )}
          </div>
        </div>

        <div className="telemetry-cell">
          <span className="cell-label">累计推理开销</span>
          <span className="cell-value mono">${overview.total_cost_usd.toFixed(3)}</span>
          <div className="cell-sub mono">
            <span>每轮 ${avgCost.toFixed(3)}</span>
            {costPerPromote != null && <span>每次晋级 ${costPerPromote.toFixed(3)}</span>}
          </div>
        </div>
      </div>

      {/* Asymmetric 1.35 : 1 Split */}
      <div className="asymmetric-grid">
        <section className="panel">
          <div className="panel-head">
            <h2 className="panel-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <IconShield size={16} />
              <span>Overseer 外环诊断</span>
            </h2>
            <span className={`pill ${overview.directives.length === 0 ? "promote" : "warning"}`}>
              {overview.directives.length === 0
                ? "运行正常"
                : `${overview.directives.length} 条建议`}
            </span>
          </div>

          {overview.directives.length === 0 ? (
            <div className="directive-ok">
              <span>未检测到平台期停滞、连续过拟合或作弊行为，演进闭环保持健康。</span>
            </div>
          ) : (
            <div className="directive-stack">
              {overview.directives.map((d, idx) => (
                <div key={idx} className={`directive-row ${d.severity}`}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <span className={`pill ${d.severity} mono`}>{d.kind}</span>
                    <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                      {d.severity}
                    </span>
                  </div>
                  <div style={{ fontSize: 13.5, maxWidth: "74ch" }}>{d.message}</div>
                  {d.suggestion && (
                    <div className="cmd-chip">
                      <code style={{ fontSize: 11.5 }}>{d.suggestion}</code>
                      <button
                        className="ctrl-btn"
                        style={{ padding: "2px 7px", fontSize: 11 }}
                        onClick={() => copyText(`dir-${idx}`, d.suggestion)}
                      >
                        <IconCopy size={11} />
                        {copiedKey === `dir-${idx}` ? "已复制" : "复制"}
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="panel">
          <div className="panel-head">
            <h2 className="panel-title">门禁判定分布</h2>
            <span className="panel-note">点击分类筛选对应轮次</span>
          </div>

          {totalDecisions === 0 ? (
            <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>尚无判定记录</div>
          ) : (
            <div className="ring-layout">
              <svg viewBox="0 0 152 152" className="ring-svg" role="img" aria-label="门禁判定环形图">
                <circle cx="76" cy="76" r={R} fill="none" stroke="var(--rule)" strokeWidth="12" />
                {ringSegments.map((seg) => {
                  const isHov = hoveredDecision === seg.key;
                  return (
                    <circle
                      key={seg.key}
                      cx="76"
                      cy="76"
                      r={R}
                      fill="none"
                      stroke={seg.color}
                      strokeWidth={isHov ? 15 : 12}
                      strokeDasharray={`${seg.len} ${CIRC}`}
                      strokeDashoffset={seg.offset}
                      transform="rotate(-90 76 76)"
                      style={{ cursor: "pointer", transition: "stroke-width 150ms ease, opacity 150ms ease" }}
                      opacity={hoveredDecision && !isHov ? 0.32 : 1}
                      onMouseEnter={() => setHoveredDecision(seg.key)}
                      onMouseLeave={() => setHoveredDecision(null)}
                      onClick={() => onJumpDecision(seg.key)}
                    />
                  );
                })}
                <text x="76" y="72" textAnchor="middle" fill="var(--ink-primary)" fontSize="22" fontWeight="700" className="mono">
                  {activeSeg ? activeSeg.count : totalDecisions}
                </text>
                <text x="76" y="90" textAnchor="middle" fill="var(--ink-muted)" fontSize="11.5">
                  {activeSeg ? `${Math.round(activeSeg.frac * 100)}%` : "总判定"}
                </text>
              </svg>

              <div className="ring-legend">
                {ringSegments.map((seg) => (
                  <button
                    key={seg.key}
                    className={`ring-legend-btn ${hoveredDecision === seg.key ? "is-hovered" : ""}`}
                    onMouseEnter={() => setHoveredDecision(seg.key)}
                    onMouseLeave={() => setHoveredDecision(null)}
                    onClick={() => onJumpDecision(seg.key)}
                  >
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                      <span className="dial-swatch" style={{ background: seg.color }} />
                      <span className="mono">{seg.key}</span>
                    </span>
                    <span className="mono" style={{ color: "var(--ink-secondary)" }}>
                      <strong>{seg.count}</strong> ({Math.round(seg.frac * 100)}%)
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>
      </div>

      {/* Recent Rounds Stream */}
      <section className="panel">
        <div className="panel-head">
          <h2 className="panel-title">最近轮次记录</h2>
          <span className="panel-note">点击任意一行打开完整轨迹</span>
        </div>
        {recentRounds.length === 0 ? (
          <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>尚无演进轮次</div>
        ) : (
          <div className="table-frame">
            <table>
              <thead>
                <tr>
                  <th>轮次</th>
                  <th>算法</th>
                  <th className="num">dev ({primaryMetric})</th>
                  <th className="num">holdout</th>
                  <th>判定</th>
                  <th className="num">耗时 / 开销</th>
                  <th>判定理由</th>
                </tr>
              </thead>
              <tbody>
                {recentRounds.map((r) => {
                  const dev = r.scores?.dev?.[primaryMetric];
                  const ho = r.scores?.holdout?.[primaryMetric];
                  return (
                    <tr key={r.round} className="row-clickable" onClick={() => onInspectRound(r.round)}>
                      <td className="mono">
                        <strong>{r.round}</strong>
                        {r.round === overview.champion_round && (
                          <span style={{ marginLeft: 6, color: "var(--signal-active)" }} title="当前冠军">
                            <IconCrown size={13} />
                          </span>
                        )}
                      </td>
                      <td>
                        <span className="pill algo mono">{r.algo}</span>
                      </td>
                      <td className="num mono">{dev == null ? "—" : dev.toFixed(4)}</td>
                      <td className="num mono">{ho == null ? "—" : ho.toFixed(4)}</td>
                      <td>
                        <span className={`pill ${r.gate.decision} mono`}>{r.gate.decision}</span>
                      </td>
                      <td className="num mono" style={{ color: "var(--ink-secondary)" }}>
                        {r.cost.wall_s.toFixed(1)}s / {r.cost.usd == null ? "—" : `$${r.cost.usd.toFixed(3)}`}
                      </td>
                      <td className="reason-col">{r.gate.reason}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
};
