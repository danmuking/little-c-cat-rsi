import React from "react";
import type { OverviewData } from "../types";

const fmtScore = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(4));

function OrbitalDial({
  value,
  color,
  id,
}: {
  value: number | null | undefined;
  color: string;
  id: string;
}) {
  const r = 27;
  const c = 2 * Math.PI * r;
  const clamped = value == null ? 0 : Math.max(0, Math.min(1, value));
  const offset = c * (1 - clamped);
  return (
    <svg width="78" height="78" viewBox="0 0 78 78" style={{ flexShrink: 0 }} className="dial-svg">
      <defs>
        <filter id={`glow-${id}`} x="-30%" y="-30%" width="160%" height="160%">
          <feGaussianBlur stdDeviation="2.2" result="blur" />
          <feMerge>
            <feMergeNode in="blur" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
      </defs>
      {/* Outer dashed HUD tick ring */}
      <circle
        cx="39"
        cy="39"
        r="35"
        fill="none"
        stroke={color}
        strokeWidth="1"
        strokeDasharray="2 5"
        opacity="0.45"
        className="orbit-spin-cw"
      />
      {/* Track */}
      <circle cx="39" cy="39" r={r} fill="none" stroke="var(--border-strong)" strokeWidth="4.5" opacity="0.35" />
      {/* Active glowing arc */}
      <circle
        cx="39"
        cy="39"
        r={r}
        fill="none"
        stroke={color}
        strokeWidth="4.8"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={offset}
        transform="rotate(-90 39 39)"
        filter={`url(#glow-${id})`}
        style={{ transition: "stroke-dashoffset 600ms cubic-bezier(0.16, 1, 0.3, 1)" }}
      />
      {/* Inner delicate ring */}
      <circle cx="39" cy="39" r="20" fill="none" stroke="var(--border)" strokeWidth="1" opacity="0.6" />
      <text
        x="39"
        y="43"
        textAnchor="middle"
        fill="var(--ink)"
        fontSize="12"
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
      <div className="hero-card hud-cut dev">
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
        <OrbitalDial value={dev} color="var(--cyan)" id="dev" />
      </div>

      <div className="hero-card hud-cut holdout">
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
        <OrbitalDial value={holdout} color="var(--amber)" id="holdout" />
      </div>

      <div className="hero-card hud-cut sealed">
        <div className="hero-meta">
          <span className="kicker">隐藏测评 · SEALED VAULT</span>
          <div className="hero-val mono" style={{ color: "var(--violet)" }}>
            {fmtScore(sealed)}
          </div>
          <div className="hero-sub">
            <span>{sealed == null ? "按需抽检（终局防过拟合）" : "已通过终局盲测校验"}</span>
          </div>
        </div>
        <OrbitalDial value={sealed} color="var(--violet)" id="sealed" />
      </div>
    </section>
  );
};
