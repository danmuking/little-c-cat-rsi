import React, { useMemo, useState } from "react";
import type { TrendPoint, TrendsData } from "../types";

interface Props {
  trends: TrendsData;
  onSelectRound: (roundId: string) => void;
}

export const TrendsView: React.FC<Props> = ({ trends, onSelectRound }) => {
  const [autoZoom, setAutoZoom] = useState(true);
  const [showBand, setShowBand] = useState(true);
  const [showHoldout, setShowHoldout] = useState(true);
  const [showSealed, setShowSealed] = useState(true);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const valid = useMemo(() => trends.points.filter((p) => p.dev != null), [trends.points]);

  const { yMin, yMax } = useMemo(() => {
    if (!autoZoom || valid.length === 0) return { yMin: 0, yMax: 1 };
    const vals: number[] = [];
    valid.forEach((p) => {
      if (p.dev != null) {
        vals.push(p.dev - trends.noise_band, p.dev + trends.noise_band);
      }
      if (showHoldout && p.holdout != null) vals.push(p.holdout);
      if (showSealed && p.sealed != null) vals.push(p.sealed);
    });
    const lo = Math.max(0, Math.min(...vals) - 0.04);
    const hi = Math.min(1, Math.max(...vals) + 0.04);
    if (hi - lo < 0.08) return { yMin: Math.max(0, lo - 0.04), yMax: Math.min(1, hi + 0.04) };
    return { yMin: lo, yMax: hi };
  }, [autoZoom, valid, trends.noise_band, showHoldout, showSealed]);

  const maxCost = useMemo(() => {
    const cs = valid.map((p) => p.cost_usd ?? 0);
    return Math.max(0.01, ...cs);
  }, [valid]);

  if (valid.length === 0) {
    return (
      <div className="card" style={{ textAlign: "center", padding: 40, color: "var(--ink-muted)" }}>
        暂无可绘制的分数趋势数据
      </div>
    );
  }

  const W = 920;
  const H = 310;
  const PAD_L = 56;
  const PAD_R = 24;
  const PAD_T = 22;
  const PAD_B = 34;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;

  const xAt = (i: number) =>
    PAD_L + (valid.length === 1 ? plotW / 2 : (i / (valid.length - 1)) * plotW);
  const yAt = (v: number) => {
    const norm = (Math.max(yMin, Math.min(yMax, v)) - yMin) / (yMax - yMin || 1);
    return PAD_T + (1 - norm) * plotH;
  };

  const devLine = valid.map((p, i) => `${xAt(i)},${yAt(p.dev!)}`).join(" ");
  const areaPath =
    `M ${xAt(0)},${yAt(valid[0].dev!)} ` +
    valid.map((p, i) => `L ${xAt(i)},${yAt(p.dev!)}`).join(" ") +
    ` L ${xAt(valid.length - 1)},${PAD_T + plotH} L ${xAt(0)},${PAD_T + plotH} Z`;

  const bandPoly = [
    ...valid.map((p, i) => `${xAt(i)},${yAt(p.dev! + trends.noise_band)}`),
    ...[...valid].reverse().map((p, i) => `${xAt(valid.length - 1 - i)},${yAt(p.dev! - trends.noise_band)}`),
  ].join(" ");

  const holdoutPts = valid
    .map((p, i) => (p.holdout != null ? { i, x: xAt(i), y: yAt(p.holdout), p } : null))
    .filter(Boolean) as { i: number; x: number; y: number; p: TrendPoint }[];

  const sealedPts = valid
    .map((p, i) => (p.sealed != null ? { i, x: xAt(i), y: yAt(p.sealed), p } : null))
    .filter(Boolean) as { i: number; x: number; y: number; p: TrendPoint }[];

  const yTicks = Array.from({ length: 5 }, (_, k) => yMin + ((yMax - yMin) * k) / 4);
  const imgChangeRounds = new Set(trends.image_changes.map((c) => c.round));
  const hovered = hoverIdx != null ? valid[hoverIdx] : null;

  return (
    <div className="card">
      <div className="card-header">
        <div>
          <div className="card-title">演化分数遥测曲线 · {trends.primary_metric}</div>
          <div style={{ fontSize: 12, color: "var(--ink-muted)", marginTop: 2 }}>
            ±3σ 噪声带 = ±{trends.noise_band.toFixed(4)} · 悬停查看精确指标，点击任意节点打开 Trace 抽屉
          </div>
        </div>

        <div className="filter-group">
          <button className={`filter-pill ${autoZoom ? "active" : ""}`} onClick={() => setAutoZoom(!autoZoom)}>
            {autoZoom ? "Y 轴：自动缩放" : "Y 轴：0–1 全量程"}
          </button>
          <button className={`filter-pill ${showBand ? "active" : ""}`} onClick={() => setShowBand(!showBand)}>
            ±3σ 噪声带
          </button>
          <button className={`filter-pill ${showHoldout ? "active" : ""}`} onClick={() => setShowHoldout(!showHoldout)}>
            Holdout
          </button>
          <button className={`filter-pill ${showSealed ? "active" : ""}`} onClick={() => setShowSealed(!showSealed)}>
            Sealed
          </button>
        </div>
      </div>

      <div className="chart-stage" onMouseLeave={() => setHoverIdx(null)}>
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto", display: "block" }}>
          <defs>
            <linearGradient id="devFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--cyan)" stopOpacity="0.22" />
              <stop offset="100%" stopColor="var(--cyan)" stopOpacity="0.0" />
            </linearGradient>
          </defs>

          {/* Horizontal Grid + Y ticks */}
          {yTicks.map((t, idx) => {
            const y = yAt(t);
            return (
              <g key={idx}>
                <line x1={PAD_L} y1={y} x2={W - PAD_R} y2={y} stroke="var(--border)" strokeDasharray="3 4" />
                <text x={PAD_L - 8} y={y + 4} textAnchor="end" fill="var(--ink-muted)" fontSize="11" className="mono">
                  {t.toFixed(3)}
                </text>
              </g>
            );
          })}

          {/* Image change vertical markers */}
          {valid.map((p, i) =>
            imgChangeRounds.has(p.round) ? (
              <g key={`img-${p.round}`}>
                <line x1={xAt(i)} y1={PAD_T} x2={xAt(i)} y2={PAD_T + plotH} stroke="var(--violet)" strokeDasharray="4 4" opacity="0.7" />
                <text x={xAt(i) + 4} y={PAD_T + 12} fill="var(--violet)" fontSize="10.5" className="mono">
                  镜像变更
                </text>
              </g>
            ) : null
          )}

          {/* Area & ±3σ band */}
          <path d={areaPath} fill="url(#devFill)" />
          {showBand && <polygon points={bandPoly} fill="var(--cyan)" opacity="0.13" />}

          {/* Holdout dashed trendline */}
          {showHoldout && holdoutPts.length > 1 && (
            <polyline
              fill="none"
              stroke="var(--amber)"
              strokeWidth="1.8"
              strokeDasharray="5 4"
              points={holdoutPts.map((pt) => `${pt.x},${pt.y}`).join(" ")}
            />
          )}

          {/* Dev line */}
          <polyline fill="none" stroke="var(--cyan)" strokeWidth="2.4" strokeLinejoin="round" points={devLine} />

          {/* Hover crosshair */}
          {hoverIdx != null && (
            <line
              x1={xAt(hoverIdx)}
              y1={PAD_T}
              x2={xAt(hoverIdx)}
              y2={PAD_T + plotH}
              stroke="var(--ink-muted)"
              strokeDasharray="2 3"
            />
          )}

          {/* Dev points */}
          {valid.map((p, i) => {
            const isPromote = p.decision === "promote";
            const isActive = hoverIdx === i;
            return (
              <g
                key={p.round}
                style={{ cursor: "pointer" }}
                onMouseEnter={() => setHoverIdx(i)}
                onClick={() => onSelectRound(p.round)}
              >
                {isPromote && (
                  <circle cx={xAt(i)} cy={yAt(p.dev!)} r={isActive ? 9 : 7} fill="var(--emerald)" opacity="0.22" />
                )}
                <circle
                  cx={xAt(i)}
                  cy={yAt(p.dev!)}
                  r={isActive ? 5.5 : isPromote ? 4.2 : 3.2}
                  fill={isPromote ? "var(--emerald)" : "var(--cyan)"}
                  stroke="var(--bg-card-solid)"
                  strokeWidth="1.5"
                />
                {/* Invisible wider hit target */}
                <rect
                  x={xAt(i) - Math.max(14, plotW / Math.max(valid.length, 2) / 2)}
                  y={PAD_T}
                  width={Math.max(28, plotW / Math.max(valid.length, 2))}
                  height={plotH}
                  fill="transparent"
                />
                {/* X labels */}
                {(valid.length <= 14 || i % Math.ceil(valid.length / 10) === 0 || i === valid.length - 1) && (
                  <text x={xAt(i)} y={H - 10} textAnchor="middle" fill="var(--ink-muted)" fontSize="10.5" className="mono">
                    {p.round}
                  </text>
                )}
              </g>
            );
          })}

          {/* Holdout diamonds */}
          {showHoldout &&
            holdoutPts.map((pt) => (
              <rect
                key={`ho-${pt.p.round}`}
                x={pt.x - 4}
                y={pt.y - 4}
                width="8"
                height="8"
                fill="var(--amber)"
                stroke="var(--bg-card-solid)"
                strokeWidth="1.3"
                transform={`rotate(45 ${pt.x} ${pt.y})`}
                style={{ pointerEvents: "none" }}
              />
            ))}

          {/* Sealed rings */}
          {showSealed &&
            sealedPts.map((pt) => (
              <circle
                key={`se-${pt.p.round}`}
                cx={pt.x}
                cy={pt.y}
                r="5"
                fill="var(--violet)"
                stroke="var(--bg-card-solid)"
                strokeWidth="1.6"
                style={{ pointerEvents: "none" }}
              />
            ))}
        </svg>

        {/* Floating Tooltip */}
        {hovered && hoverIdx != null && (
          <div
            className="chart-tooltip"
            style={{
              top: 16,
              left: hoverIdx > valid.length / 2 ? 20 : undefined,
              right: hoverIdx <= valid.length / 2 ? 20 : undefined,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 6 }}>
              <strong className="mono">{hovered.round}</strong>
              <span className={`badge ${hovered.decision} mono`}>{hovered.decision}</span>
            </div>
            <div className="mono" style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: "3px 12px" }}>
              <span style={{ color: "var(--cyan)" }}>dev:</span>
              <span style={{ textAlign: "right" }}>{hovered.dev?.toFixed(4) ?? "—"}</span>
              <span style={{ color: "var(--amber)" }}>holdout:</span>
              <span style={{ textAlign: "right" }}>{hovered.holdout?.toFixed(4) ?? "—"}</span>
              {hovered.sealed != null && (
                <>
                  <span style={{ color: "var(--violet)" }}>sealed:</span>
                  <span style={{ textAlign: "right" }}>{hovered.sealed.toFixed(4)}</span>
                </>
              )}
              {hovered.cost_usd != null && (
                <>
                  <span style={{ color: "var(--ink-muted)" }}>cost:</span>
                  <span style={{ textAlign: "right" }}>${hovered.cost_usd.toFixed(3)}</span>
                </>
              )}
            </div>
            <div className="mono" style={{ marginTop: 6, fontSize: 10.5, color: "var(--ink-muted)" }}>
              {hovered.eval_image}
            </div>
          </div>
        )}
      </div>

      {/* Aligned Per-Round Cost Strip */}
      <div style={{ marginTop: 14 }}>
        <div className="kicker" style={{ marginBottom: 6 }}>单轮开销分布 (USD)</div>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: `repeat(${valid.length}, minmax(0, 1fr))`,
            gap: 4,
            alignItems: "end",
            height: 46,
            padding: "6px 10px",
            borderRadius: 10,
            background: "var(--bg-input)",
            border: "1px solid var(--border)",
          }}
        >
          {valid.map((p, i) => {
            const h = Math.max(10, Math.round(((p.cost_usd ?? 0) / maxCost) * 100));
            return (
              <div
                key={p.round}
                title={`${p.round}: $${(p.cost_usd ?? 0).toFixed(3)}`}
                onMouseEnter={() => setHoverIdx(i)}
                onClick={() => onSelectRound(p.round)}
                style={{
                  height: `${h}%`,
                  borderRadius: 3,
                  cursor: "pointer",
                  background:
                    hoverIdx === i
                      ? "var(--cyan)"
                      : p.decision === "promote"
                      ? "var(--emerald)"
                      : "rgba(148, 163, 184, 0.35)",
                  transition: "background 120ms",
                }}
              />
            );
          })}
        </div>
      </div>

      <div className="legend-row">
        <span className="legend-item">
          <span className="legend-swatch" style={{ background: "var(--cyan)" }} /> Dev 曲线
        </span>
        <span className="legend-item">
          <span className="legend-swatch" style={{ background: "var(--emerald)" }} /> 晋级轮次 (Promote)
        </span>
        <span className="legend-item">
          <span className="legend-swatch" style={{ background: "var(--amber)" }} /> Holdout 盲测
        </span>
        <span className="legend-item">
          <span className="legend-swatch" style={{ background: "var(--violet)" }} /> Sealed 终局 / 镜像变更
        </span>
      </div>

      {trends.image_changes.length > 0 && (
        <div style={{ marginTop: 12, fontSize: 12, color: "var(--ink-muted)" }} className="mono">
          评测镜像变更记录：
          {trends.image_changes.map((c) => `${c.round} (${c.from ? `${c.from} → ` : ""}${c.to})`).join(" | ")}
        </div>
      )}
    </div>
  );
};
