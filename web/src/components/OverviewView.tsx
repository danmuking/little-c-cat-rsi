import React, { useState } from "react";
import { IconCopy, IconCrown, IconShield } from "../icons";
import type { OverviewData, RoundRecord } from "../types";

const DECISION_COLORS: Record<string, string> = {
  promote: "var(--emerald)",
  reject: "var(--ink-muted)",
  cheat_detected: "var(--rose)",
  error: "var(--amber)",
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

  // Donut Ring Geometry
  const R = 52;
  const CIRC = 2 * Math.PI * R;
  let accFraction = 0;
  const donutSegments = decisionEntries.map(([k, v]) => {
    const frac = totalDecisions > 0 ? v / totalDecisions : 0;
    const len = Math.max(0, frac * CIRC - 3);
    const offset = -accFraction * CIRC;
    accFraction += frac;
    return { key: k, count: v, frac, len, offset, color: DECISION_COLORS[k] ?? "var(--cyan)" };
  });

  const activeSeg = donutSegments.find((s) => s.key === hoveredDecision);

  return (
    <div className="view-enter">
      {/* KPI Telemetry Strip */}
      <div className="grid4">
        <div className="card hud-cut">
          <div className="kicker">演进总轮次</div>
          <div className="stat-val mono">{overview.total_rounds}</div>
          <div className="stat-foot">
            <span>晋级率</span>
            <span className="badge promote mono">{promoteRate}%</span>
          </div>
        </div>

        <div className="card hud-cut">
          <div className="kicker">晋级成功次数</div>
          <div className="stat-val mono" style={{ color: "var(--emerald)" }}>
            {overview.promotes}
          </div>
          <div className="stat-foot">
            <span>拦截 / 淘汰</span>
            <span className="mono">{Math.max(0, overview.total_rounds - overview.promotes)} 轮</span>
          </div>
        </div>

        <div className="card hud-cut">
          <div className="kicker">当前冠军版本</div>
          <div className="stat-val mono" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <IconCrown size={18} />
            <span>{overview.champion_round ?? "—"}</span>
          </div>
          <div className="stat-foot">
            {overview.champion_sha ? (
              <button
                className="icon-btn mono"
                style={{ padding: "2px 8px", fontSize: 11.5 }}
                onClick={() => copyText("sha", overview.champion_sha)}
                title="复制 Git SHA"
              >
                <IconCopy size={12} />
                {copiedKey === "sha" ? "已复制" : overview.champion_sha}
              </button>
            ) : (
              <span>等待首轮晋级</span>
            )}
          </div>
        </div>

        <div className="card hud-cut">
          <div className="kicker">累计推理开销</div>
          <div className="stat-val mono">${overview.total_cost_usd.toFixed(3)}</div>
          <div className="stat-foot mono">
            <span>均值 ${avgCost.toFixed(3)}/轮</span>
            {costPerPromote != null && <span>· ${costPerPromote.toFixed(3)}/晋级</span>}
          </div>
        </div>
      </div>

      {/* Overseer + Circular Decision Donut */}
      <div className="grid2">
        <div className="card">
          <div className="card-header">
            <div className="card-title">
              <IconShield size={16} />
              <span>Overseer 外环监控指令</span>
            </div>
            <span className={`badge ${overview.directives.length === 0 ? "promote" : "warning"}`}>
              {overview.directives.length === 0
                ? "ALL CLEAR"
                : `${overview.directives.length} 条告警`}
            </span>
          </div>

          {overview.directives.length === 0 ? (
            <div className="directive-healthy">
              <span className="pulse-dot" />
              <span>无停滞、无过拟合连发、无作弊告警，演进闭环健康运行。</span>
            </div>
          ) : (
            <div className="directive-list">
              {overview.directives.map((d, idx) => (
                <div key={idx} className={`directive-item ${d.severity}`}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <span className={`badge ${d.severity} mono`}>{d.kind}</span>
                    <span className="mono" style={{ fontSize: 11, color: "var(--ink-muted)", textTransform: "uppercase" }}>
                      {d.severity}
                    </span>
                  </div>
                  <div style={{ fontSize: 13 }}>{d.message}</div>
                  {d.suggestion && (
                    <div className="suggestion-box">
                      <code style={{ fontSize: 11.5 }}>{d.suggestion}</code>
                      <button
                        className="icon-btn"
                        style={{ padding: "2px 6px", fontSize: 11 }}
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
        </div>

        <div className="card">
          <div className="card-header">
            <div className="card-title">门禁判定环形分布</div>
            <span style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>悬停或点击扇区直达对应轮次</span>
          </div>

          {totalDecisions === 0 ? (
            <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>暂无演进判定记录</div>
          ) : (
            <div className="donut-layout">
              <svg viewBox="0 0 144 144" className="donut-svg" role="img" aria-label="判定环形图">
                <circle cx="72" cy="72" r="64" fill="none" stroke="var(--border)" strokeWidth="1" strokeDasharray="3 5" className="orbit-spin-cw" />
                <circle cx="72" cy="72" r={R} fill="none" stroke="var(--border)" strokeWidth="12" opacity="0.25" />
                {donutSegments.map((seg) => {
                  const isHov = hoveredDecision === seg.key;
                  return (
                    <circle
                      key={seg.key}
                      cx="72"
                      cy="72"
                      r={R}
                      fill="none"
                      stroke={seg.color}
                      strokeWidth={isHov ? 15 : 12}
                      strokeDasharray={`${seg.len} ${CIRC}`}
                      strokeDashoffset={seg.offset}
                      transform="rotate(-90 72 72)"
                      style={{ cursor: "pointer", transition: "stroke-width 150ms ease, opacity 150ms ease" }}
                      opacity={hoveredDecision && !isHov ? 0.35 : 1}
                      onMouseEnter={() => setHoveredDecision(seg.key)}
                      onMouseLeave={() => setHoveredDecision(null)}
                      onClick={() => onJumpDecision(seg.key)}
                    />
                  );
                })}
                <text x="72" y="68" textAnchor="middle" fill="var(--ink)" fontSize="22" fontWeight="700" className="mono">
                  {activeSeg ? activeSeg.count : totalDecisions}
                </text>
                <text x="72" y="86" textAnchor="middle" fill="var(--ink-muted)" fontSize="10.5" className="mono">
                  {activeSeg ? `${Math.round(activeSeg.frac * 100)}%` : "TOTAL"}
                </text>
              </svg>

              <div className="decision-pills" style={{ flex: 1 }}>
                {donutSegments.map((seg) => (
                  <button
                    key={seg.key}
                    className={`decision-chip ${hoveredDecision === seg.key ? "active" : ""}`}
                    onMouseEnter={() => setHoveredDecision(seg.key)}
                    onMouseLeave={() => setHoveredDecision(null)}
                    onClick={() => onJumpDecision(seg.key)}
                  >
                    <span className="diamond-dot" style={{ background: seg.color }} />
                    <span className="mono" style={{ fontWeight: 600 }}>{seg.key}</span>
                    <strong className="mono">{seg.count}</strong>
                    <span className="mono" style={{ color: "var(--ink-muted)", fontSize: 11.5 }}>
                      {Math.round(seg.frac * 100)}%
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Recent Activity */}
      <div className="card">
        <div className="card-header">
          <div className="card-title">最近轮次脉动</div>
          <span style={{ fontSize: 12, color: "var(--ink-muted)" }}>点击任意行打开 Trace 诊断抽屉</span>
        </div>
        {recentRounds.length === 0 ? (
          <div style={{ color: "var(--ink-muted)", fontSize: 13 }}>尚无轮次记录</div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>轮次</th>
                  <th>算法</th>
                  <th>DEV ({primaryMetric})</th>
                  <th>HOLDOUT</th>
                  <th>判定</th>
                  <th>耗时 / 成本</th>
                  <th>理由</th>
                </tr>
              </thead>
              <tbody>
                {recentRounds.map((r) => {
                  const dev = r.scores?.dev?.[primaryMetric];
                  const ho = r.scores?.holdout?.[primaryMetric];
                  return (
                    <tr key={r.round} className="clickable" onClick={() => onInspectRound(r.round)}>
                      <td className="mono">
                        <strong>{r.round}</strong>
                        {r.round === overview.champion_round && (
                          <span style={{ marginLeft: 6, color: "var(--emerald)" }} title="当前冠军">
                            <IconCrown size={13} />
                          </span>
                        )}
                      </td>
                      <td>
                        <span className="badge algo mono">{r.algo}</span>
                      </td>
                      <td className="mono">{dev == null ? "—" : dev.toFixed(4)}</td>
                      <td className="mono">{ho == null ? "—" : ho.toFixed(4)}</td>
                      <td>
                        <span className={`badge ${r.gate.decision} mono`}>{r.gate.decision}</span>
                      </td>
                      <td className="mono" style={{ color: "var(--ink-dim)" }}>
                        {r.cost.wall_s.toFixed(1)}s · {r.cost.usd == null ? "—" : `$${r.cost.usd.toFixed(3)}`}
                      </td>
                      <td className="reason-cell">{r.gate.reason}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};
