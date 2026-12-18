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
      if (p.dev != null) vals.push(p.dev - trends.noise_band, p.dev + trends.noise_band);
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
      <section className="panel" style={{ padding: 36, color: "var(--ink-muted)" }}>
        尚无包含 dev 分数的轮次，完成首轮评测后此处自动绘制曲线。
      </section>
    );
  }

  const W = 940;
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
  const dsVerByRound = new Map((trends.dataset_versions ?? []).map((v) => [v.after_round, v]));
  const hovered = hoverIdx != null ? valid[hoverIdx] : null;

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">分数演化曲线（主指标 {trends.primary_metric}）</h2>
          <div className="panel-note" style={{ marginTop: 2 }}>
            ±3σ 噪声带宽为 ±{trends.noise_band.toFixed(4)}，悬停读取精确值，点击节点打开该轮轨迹
          </div>
        </div>

        <div className="filter-row">
          <button className={`filter-chip ${autoZoom ? "is-active" : ""}`} onClick={() => setAutoZoom(!autoZoom)}>
            {autoZoom ? "Y 轴自动缩放" : "Y 轴 0–1 全量程"}
          </button>
          <button className={`filter-chip ${showBand ? "is-active" : ""}`} onClick={() => setShowBand(!showBand)}>
            ±3σ 噪声带
          </button>
          <button className={`filter-chip ${showHoldout ? "is-active" : ""}`} onClick={() => setShowHoldout(!showHoldout)}>
            Holdout
          </button>
          <button className={`filter-chip ${showSealed ? "is-active" : ""}`} onClick={() => setShowSealed(!showSealed)}>
            Sealed
          </button>
        </div>
      </div>

      <div className="scope-well" onMouseLeave={() => setHoverIdx(null)}>
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto", display: "block" }}>
          {yTicks.map((t, idx) => {
            const y = yAt(t);
            return (
              <g key={idx}>
                <line x1={PAD_L} y1={y} x2={W - PAD_R} y2={y} stroke="var(--rule)" strokeDasharray="3 4" />
                <text x={PAD_L - 8} y={y + 4} textAnchor="end" fill="var(--ink-muted)" fontSize="11" className="mono">
                  {t.toFixed(3)}
                </text>
              </g>
            );
          })}

          {valid.map((p, i) =>
            imgChangeRounds.has(p.round) ? (
              <g key={`img-${p.round}`}>
                <line x1={xAt(i)} y1={PAD_T} x2={xAt(i)} y2={PAD_T + plotH} stroke="var(--signal-sealed)" strokeDasharray="4 4" />
                <text x={xAt(i) + 5} y={PAD_T + 12} fill="var(--signal-sealed)" fontSize="10.5">
                  评测镜像变更
                </text>
              </g>
            ) : null
          )}

          {valid.map((p, i) => {
            const dv = dsVerByRound.get(p.round);
            if (!dv) return null;
            return (
              <g key={`ds-${dv.version}-${p.round}`}>
                <line x1={xAt(i)} y1={PAD_T} x2={xAt(i)} y2={PAD_T + plotH} stroke="var(--signal-holdout)" strokeDasharray="3 3" />
                <text x={xAt(i) + 5} y={PAD_T + 26} fill="var(--signal-holdout)" fontSize="10.5" className="mono">
                  数据集 {dv.version} (+{dv.merged_count})
                </text>
              </g>
            );
          })}

          {showBand && <polygon points={bandPoly} fill="var(--signal-active)" opacity="0.12" />}

          {showHoldout && holdoutPts.length > 1 && (
            <polyline
              fill="none"
              stroke="var(--signal-holdout)"
              strokeWidth="1.8"
              strokeDasharray="5 4"
              points={holdoutPts.map((pt) => `${pt.x},${pt.y}`).join(" ")}
            />
          )}

          <polyline fill="none" stroke="var(--signal-active)" strokeWidth="2.2" strokeLinejoin="round" points={devLine} />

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
                  <circle cx={xAt(i)} cy={yAt(p.dev!)} r={isActive ? 9 : 7} fill="var(--signal-active)" opacity="0.2" />
                )}
                <circle
                  cx={xAt(i)}
                  cy={yAt(p.dev!)}
                  r={isActive ? 5.2 : isPromote ? 4 : 3}
                  fill="var(--signal-active)"
                  stroke="var(--surface-well)"
                  strokeWidth="1.5"
                />
                <rect
                  x={xAt(i) - Math.max(14, plotW / Math.max(valid.length, 2) / 2)}
                  y={PAD_T}
                  width={Math.max(28, plotW / Math.max(valid.length, 2))}
                  height={plotH}
                  fill="transparent"
                />
                {(valid.length <= 14 || i % Math.ceil(valid.length / 10) === 0 || i === valid.length - 1) && (
                  <text x={xAt(i)} y={H - 10} textAnchor="middle" fill="var(--ink-muted)" fontSize="10.5" className="mono">
                    {p.round}
                  </text>
                )}
              </g>
            );
          })}

          {showHoldout &&
            holdoutPts.map((pt) => (
              <rect
                key={`ho-${pt.p.round}`}
                x={pt.x - 4}
                y={pt.y - 4}
                width="8"
                height="8"
                fill="var(--signal-holdout)"
                stroke="var(--surface-well)"
                strokeWidth="1.4"
                transform={`rotate(45 ${pt.x} ${pt.y})`}
                style={{ pointerEvents: "none" }}
              />
            ))}

          {showSealed &&
            sealedPts.map((pt) => (
              <circle
                key={`se-${pt.p.round}`}
                cx={pt.x}
                cy={pt.y}
                r="4.8"
                fill="var(--signal-sealed)"
                stroke="var(--surface-well)"
                strokeWidth="1.6"
                style={{ pointerEvents: "none" }}
              />
            ))}
        </svg>

        {hovered && hoverIdx != null && (
          <div
            className="scope-tooltip"
            style={{
              top: 16,
              left: hoverIdx > valid.length / 2 ? 20 : undefined,
              right: hoverIdx <= valid.length / 2 ? 20 : undefined,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 6 }}>
              <strong className="mono">{hovered.round}</strong>
              <span className={`pill ${hovered.decision} mono`}>{hovered.decision}</span>
            </div>
            <div className="mono" style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: "3px 12px" }}>
              <span style={{ color: "var(--signal-active)" }}>dev</span>
              <span style={{ textAlign: "right" }}>{hovered.dev?.toFixed(4) ?? "—"}</span>
              <span style={{ color: "var(--signal-holdout)" }}>holdout</span>
              <span style={{ textAlign: "right" }}>{hovered.holdout?.toFixed(4) ?? "—"}</span>
              {hovered.sealed != null && (
                <>
                  <span style={{ color: "var(--signal-sealed)" }}>sealed</span>
                  <span style={{ textAlign: "right" }}>{hovered.sealed.toFixed(4)}</span>
                </>
              )}
              {hovered.cost_usd != null && (
                <>
                  <span style={{ color: "var(--ink-muted)" }}>cost</span>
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

      {/* Aligned Per-Round Cost Stem Plot */}
      <div style={{ marginTop: 14 }}>
        <div className="panel-note" style={{ marginBottom: 6 }}>单轮推理开销（美元）</div>
        <div
          className="cost-stem-strip"
          style={{ gridTemplateColumns: `repeat(${valid.length}, minmax(0, 1fr))` }}
        >
          {valid.map((p, i) => {
            const h = Math.max(12, Math.round(((p.cost_usd ?? 0) / maxCost) * 100));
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
                      ? "var(--signal-active)"
                      : p.decision === "promote"
                      ? "var(--signal-holdout)"
                      : "var(--rule-strong)",
                }}
              />
            );
          })}
        </div>
      </div>

      {trends.image_changes.length > 0 && (
        <div className="panel-note mono" style={{ marginTop: 12 }}>
          镜像变更记录：
          {trends.image_changes.map((c) => `${c.round} (${c.from ? `${c.from} 至 ` : ""}${c.to})`).join(" / ")}
        </div>
      )}
    </section>
  );
};
