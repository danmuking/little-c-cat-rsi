import React, { useMemo, useState } from "react";
import { IconSearch } from "../icons";
import type { SliceGroup } from "../types";

interface Props {
  slices: SliceGroup[];
}

function healthColor(score: number): string {
  if (score >= 0.85) return "var(--signal-active)";
  if (score >= 0.65) return "var(--signal-sealed)";
  if (score >= 0.45) return "var(--signal-holdout)";
  return "var(--signal-fault)";
}

function polarSectorPath(cx: number, cy: number, rInner: number, rOuter: number, a0: number, a1: number): string {
  const rad = (deg: number) => ((deg - 90) * Math.PI) / 180;
  const x0 = cx + rOuter * Math.cos(rad(a0));
  const y0 = cy + rOuter * Math.sin(rad(a0));
  const x1 = cx + rOuter * Math.cos(rad(a1));
  const y1 = cy + rOuter * Math.sin(rad(a1));
  const x2 = cx + rInner * Math.cos(rad(a1));
  const y2 = cy + rInner * Math.sin(rad(a1));
  const x3 = cx + rInner * Math.cos(rad(a0));
  const y3 = cy + rInner * Math.sin(rad(a0));
  const large = a1 - a0 > 180 ? 1 : 0;
  return `M ${x0} ${y0} A ${rOuter} ${rOuter} 0 ${large} 1 ${x1} ${y1} L ${x2} ${y2} A ${rInner} ${rInner} 0 ${large} 0 ${x3} ${y3} Z`;
}

export const SlicesView: React.FC<Props> = ({ slices }) => {
  const [sortBy, setSortBy] = useState<"score_asc" | "score_desc" | "failed_desc">("score_asc");
  const [query, setQuery] = useState("");
  const [focusedGroup, setFocusedGroup] = useState<string | null>(null);

  const stats = useMemo(() => {
    const totalCases = slices.reduce((a, s) => a + s.count, 0);
    const totalFailed = slices.reduce((a, s) => a + s.failed_cases, 0);
    const weakest = slices.length > 0 ? [...slices].sort((a, b) => a.score - b.score)[0] : null;
    const avg =
      totalCases > 0
        ? slices.reduce((a, s) => a + s.score * s.count, 0) / totalCases
        : 0;
    return { totalCases, totalFailed, weakest, avg };
  }, [slices]);

  const sorted = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = q ? slices.filter((s) => s.group.toLowerCase().includes(q)) : slices;
    return [...list].sort((a, b) => {
      if (sortBy === "score_asc") return a.score - b.score;
      if (sortBy === "score_desc") return b.score - a.score;
      return b.failed_cases - a.failed_cases || a.score - b.score;
    });
  }, [slices, sortBy, query]);

  if (slices.length === 0) {
    return (
      <section className="panel" style={{ padding: 36, color: "var(--ink-muted)" }}>
        尚无能力切片数据。完成至少一轮 dev 评测并生成 <code>champion_dev_score.json</code> 后此处展示极坐标雷达与瓶颈排行。
      </section>
    );
  }

  const activeSlice =
    slices.find((s) => s.group === focusedGroup) ?? stats.weakest ?? slices[0];

  // Polar Rose Chart Geometry (Nightingale Rose — radius encodes slice score)
  const CX = 160;
  const CY = 160;
  const R_IN = 28;
  const R_MAX = 132;
  const stepDeg = 360 / Math.max(slices.length, 1);

  return (
    <div>
      {/* Unified Summary Strip */}
      <div className="telemetry-strip">
        <div className="telemetry-cell">
          <span className="cell-label">能力分组总数</span>
          <span className="cell-value mono">{slices.length}</span>
          <div className="cell-sub">共 {stats.totalCases} 条评测样本</div>
        </div>
        <div className="telemetry-cell">
          <span className="cell-label">加权平均分</span>
          <span className="cell-value mono" style={{ color: "var(--signal-active)" }}>
            {stats.avg.toFixed(4)}
          </span>
          <div className="cell-sub">当前冠军 dev 分片汇总</div>
        </div>
        <div className="telemetry-cell">
          <span className="cell-label">失败样例总数</span>
          <span className="cell-value mono" style={{ color: stats.totalFailed > 0 ? "var(--signal-fault)" : "var(--signal-active)" }}>
            {stats.totalFailed}
          </span>
          <div className="cell-sub">
            通过率 {stats.totalCases > 0 ? (((stats.totalCases - stats.totalFailed) / stats.totalCases) * 100).toFixed(1) : "0.0"}%
          </div>
        </div>
        <div className="telemetry-cell">
          <span className="cell-label">首要瓶颈分组</span>
          <span className="cell-value mono" style={{ fontSize: 18, color: "var(--signal-fault)", wordBreak: "break-all" }}>
            {stats.weakest?.group ?? "—"}
          </span>
          <div className="cell-sub mono">
            {stats.weakest ? `得分 ${stats.weakest.score.toFixed(4)}（失败 ${stats.weakest.failed_cases}/${stats.weakest.count}）` : "—"}
          </div>
        </div>
      </div>

      {/* Polar Rose Plot + Interactive Ranked List */}
      <div className="slices-split">
        <div className="polar-well">
          <div style={{ width: "100%", display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
            <strong style={{ fontSize: 14 }}>能力极坐标玫瑰图</strong>
            <span className="panel-note">半径 = 分组得分</span>
          </div>

          <svg viewBox="0 0 320 320" className="polar-svg" role="img" aria-label="能力分组极坐标玫瑰图">
            {[0.25, 0.5, 0.75, 1].map((lv) => (
              <circle
                key={lv}
                cx={CX}
                cy={CY}
                r={R_IN + (R_MAX - R_IN) * lv}
                fill="none"
                stroke="var(--rule)"
                strokeDasharray={lv < 1 ? "3 4" : undefined}
              />
            ))}

            {slices.map((s, idx) => {
              const a0 = idx * stepDeg + 2;
              const a1 = (idx + 1) * stepDeg - 2;
              const rOut = R_IN + Math.max(0.08, Math.min(1, s.score)) * (R_MAX - R_IN);
              const color = healthColor(s.score);
              const isFocus = activeSlice?.group === s.group;
              return (
                <path
                  key={s.group}
                  d={polarSectorPath(CX, CY, R_IN, rOut, a0, a1)}
                  fill={color}
                  fillOpacity={isFocus ? 0.88 : 0.45}
                  stroke={color}
                  strokeWidth={isFocus ? 2 : 1}
                  style={{ cursor: "pointer", transition: "fill-opacity 150ms ease" }}
                  onMouseEnter={() => setFocusedGroup(s.group)}
                  onClick={() => setFocusedGroup(s.group)}
                />
              );
            })}

            <circle cx={CX} cy={CY} r={R_IN - 2} fill="var(--surface-plate)" stroke="var(--rule)" />
            <text x={CX} y={CY + 4} textAnchor="middle" fill="var(--ink-primary)" fontSize="11.5" fontWeight="700" className="mono">
              {activeSlice ? `${Math.round(activeSlice.score * 100)}%` : "—"}
            </text>
          </svg>

          {activeSlice && (
            <div style={{ width: "100%", paddingTop: 10, borderTop: "1px solid var(--rule)", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <code style={{ fontWeight: 600, fontSize: 13 }}>{activeSlice.group}</code>
              <span className="mono" style={{ fontSize: 12.5, color: healthColor(activeSlice.score) }}>
                {activeSlice.score.toFixed(4)}（失败 {activeSlice.failed_cases}/{activeSlice.count}）
              </span>
            </div>
          )}
        </div>

        <section className="panel">
          <div className="toolbar">
            <div className="search-box">
              <IconSearch size={15} />
              <input
                className="search-input"
                placeholder="筛选分组名称"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>

            <div className="filter-row">
              <button
                className={`filter-chip ${sortBy === "score_asc" ? "is-active" : ""}`}
                onClick={() => setSortBy("score_asc")}
              >
                最弱优先
              </button>
              <button
                className={`filter-chip ${sortBy === "failed_desc" ? "is-active" : ""}`}
                onClick={() => setSortBy("failed_desc")}
              >
                失败最多
              </button>
              <button
                className={`filter-chip ${sortBy === "score_desc" ? "is-active" : ""}`}
                onClick={() => setSortBy("score_desc")}
              >
                最强优先
              </button>
            </div>
          </div>

          <div className="table-frame">
            <table>
              <thead>
                <tr>
                  <th>分组</th>
                  <th className="num">样本数</th>
                  <th className="num">失败数</th>
                  <th className="num">得分</th>
                  <th style={{ width: "36%" }}>占比</th>
                </tr>
              </thead>
              <tbody>
                {sorted.map((s) => {
                  const color = healthColor(s.score);
                  const isFocus = activeSlice?.group === s.group;
                  return (
                    <tr
                      key={s.group}
                      className={`row-clickable ${isFocus ? "row-selected" : ""}`}
                      onMouseEnter={() => setFocusedGroup(s.group)}
                      onClick={() => setFocusedGroup(s.group)}
                    >
                      <td><code>{s.group}</code></td>
                      <td className="num mono">{s.count}</td>
                      <td className="num mono" style={{ color: s.failed_cases > 0 ? "var(--signal-fault)" : "var(--signal-active)" }}>
                        {s.failed_cases}
                      </td>
                      <td className="num mono" style={{ fontWeight: 600, color }}>
                        {s.score.toFixed(4)}
                      </td>
                      <td>
                        <div className="bar-track">
                          <div
                            className="bar-fill"
                            style={{ width: `${Math.min(100, Math.max(0, s.score * 100))}%`, background: color }}
                          />
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
};
