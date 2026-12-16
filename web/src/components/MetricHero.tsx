import React from "react";
import type { OverviewData } from "../types";

const fmtScore = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(4));

function RadialGauge({ value, color }: { value: number | null | undefined; color: string }) {
  const r = 24;
  const c = 2 * Math.PI * r;
  const clamped = value == null ? 0 : Math.max(0, Math.min(1, value));
  const offset = c * (1 - clamped);
  return (
    <svg width="62" height="62" viewBox="0 0 62 62" style={{ flexShrink: 0 }}>
      <circle cx="31" cy="31" r={r} fill="none" stroke="var(--border-strong)" strokeWidth="5" opacity="0.45" />
      <circle
        cx="31"
        cy="31"
        r={r}
        fill="none"
        stroke={color}
        strokeWidth="5"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={offset}
        transform="rotate(-90 31 31)"
        style={{ transition: "stroke-dashoffset 450ms ease" }}
      />
      <text
        x="31"
        y="35"
        textAnchor="middle"
        fill="var(--ink)"
        fontSize="11.5"
        fontWeight="700"
        className="mono"
      >
        {value == null ? "N/A" : `${Math.round(clamped * 100)}%`}
      </text>
    </svg>
  );
}

export const MetricHero: React.FC<{ overview: OverviewData | null }> = ({ overview }) => {
  const dev = overview?.metrics.dev;
  const holdout = overview?.metrics.holdout;
  const sealed = overview?.metrics.sealed;
  const gap = dev != null && holdout != null ? holdout - dev : null;

  return (
    <section className="hero-grid" aria-label="核心三指标">
      <div className="hero-card dev">
        <div className="hero-meta">
          <span className="kicker">晋级分 · DEV SPLIT</span>
          <div className="hero-val mono" style={{ color: "var(--cyan)" }}>
            {fmtScore(dev)}
          </div>
          <div className="hero-sub">
            <span>优化目标主分数</span>
            {overview?.champion_round && (
              <span className="badge promote mono">{overview.champion_round}</span>
            )}
          </div>
        </div>
        <RadialGauge value={dev} color="var(--cyan)" />
      </div>

      <div className="hero-card holdout">
        <div className="hero-meta">
          <span className="kicker">留出验收 · HOLDOUT SPLIT</span>
          <div className="hero-val mono" style={{ color: "var(--amber)" }}>
            {fmtScore(holdout)}
          </div>
          <div className="hero-sub">
            {gap == null ? (
              <span>尚未触发 holdout 盲测</span>
            ) : (
              <>
                <span>泛化差值</span>
                <span
                  className={`badge mono ${
                    gap >= -0.03 ? "promote" : gap >= -0.08 ? "warning" : "critical"
                  }`}
                >
                  {gap >= 0 ? "+" : ""}
                  {gap.toFixed(4)}
                </span>
              </>
            )}
          </div>
        </div>
        <RadialGauge value={holdout} color="var(--amber)" />
      </div>

      <div className="hero-card sealed">
        <div className="hero-meta">
          <span className="kicker">隐藏测评 · SEALED VAULT</span>
          <div className="hero-val mono" style={{ color: "var(--violet)" }}>
            {fmtScore(sealed)}
          </div>
          <div className="hero-sub">
            <span>{sealed == null ? "按需抽检（终局防过拟合）" : "已通过终局盲测校验"}</span>
          </div>
        </div>
        <RadialGauge value={sealed} color="var(--violet)" />
      </div>
    </section>
  );
};
