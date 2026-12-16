import React, { useMemo, useState } from "react";
import { IconSearch } from "../icons";
import type { SliceGroup } from "../types";

interface Props {
  slices: SliceGroup[];
}

function healthColor(score: number): string {
  if (score >= 0.85) return "var(--emerald)";
  if (score >= 0.65) return "var(--cyan)";
  if (score >= 0.45) return "var(--amber)";
  return "var(--rose)";
}

export const SlicesView: React.FC<Props> = ({ slices }) => {
  const [viewMode, setViewMode] = useState<"heatmap" | "table">("heatmap");
  const [sortBy, setSortBy] = useState<"score_asc" | "score_desc" | "failed_desc">("score_asc");
  const [query, setQuery] = useState("");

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
      <div className="card" style={{ textAlign: "center", padding: 40, color: "var(--ink-muted)" }}>
        暂无冠军分组切片数据（完成至少一轮 dev 评测后生成 <code>champion_dev_score.json</code>）
      </div>
    );
  }

  return (
    <div>
      <div className="grid4">
        <div className="card">
          <div className="kicker">能力分组总数</div>
          <div className="stat-val mono">{slices.length}</div>
          <div className="stat-foot">覆盖 {stats.totalCases} 条评测样本</div>
        </div>
        <div className="card">
          <div className="kicker">加权平均分</div>
          <div className="stat-val mono" style={{ color: "var(--cyan)" }}>
            {stats.avg.toFixed(4)}
          </div>
          <div className="stat-foot">当前冠军 dev 切片汇总</div>
        </div>
        <div className="card">
          <div className="kicker">失败样例总数</div>
          <div className="stat-val mono" style={{ color: stats.totalFailed > 0 ? "var(--rose)" : "var(--emerald)" }}>
            {stats.totalFailed}
          </div>
          <div className="stat-foot">
            通过率 {stats.totalCases > 0 ? (((stats.totalCases - stats.totalFailed) / stats.totalCases) * 100).toFixed(1) : "0.0"}%
          </div>
        </div>
        <div className="card">
          <div className="kicker">首要瓶颈分组</div>
          <div className="stat-val mono" style={{ fontSize: 18, color: "var(--rose)", wordBreak: "break-all" }}>
            {stats.weakest?.group ?? "—"}
          </div>
          <div className="stat-foot mono">
            {stats.weakest
              ? `得分 ${stats.weakest.score.toFixed(4)} · ${stats.weakest.failed_cases}/${stats.weakest.count} 失败`
              : "—"}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="toolbar">
          <div className="search-wrap">
            <IconSearch size={15} />
            <input
              className="search-input"
              placeholder="筛选分组名称..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <div className="filter-group">
            <button
              className={`filter-pill ${sortBy === "score_asc" ? "active" : ""}`}
              onClick={() => setSortBy("score_asc")}
            >
              最弱优先
            </button>
            <button
              className={`filter-pill ${sortBy === "failed_desc" ? "active" : ""}`}
              onClick={() => setSortBy("failed_desc")}
            >
              失败数最多
            </button>
            <button
              className={`filter-pill ${sortBy === "score_desc" ? "active" : ""}`}
              onClick={() => setSortBy("score_desc")}
            >
              最强优先
            </button>
          </div>

          <div className="filter-group">
            <button
              className={`filter-pill ${viewMode === "heatmap" ? "active" : ""}`}
              onClick={() => setViewMode("heatmap")}
            >
              热力矩阵
            </button>
            <button
              className={`filter-pill ${viewMode === "table" ? "active" : ""}`}
              onClick={() => setViewMode("table")}
            >
              排行表格
            </button>
          </div>
        </div>

        {viewMode === "heatmap" ? (
          <div className="heatmap-grid">
            {sorted.map((s) => {
              const color = healthColor(s.score);
              const pct = Math.min(100, Math.max(0, s.score * 100));
              return (
                <div
                  key={s.group}
                  className="slice-tile"
                  style={{ borderTop: `3px solid ${color}` }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <code style={{ fontWeight: 600, fontSize: 13 }}>{s.group}</code>
                    <span className="mono" style={{ fontWeight: 700, fontSize: 15, color }}>
                      {s.score.toFixed(3)}
                    </span>
                  </div>
                  <div className="bar-wrap">
                    <div className="bar-fill" style={{ width: `${pct}%`, background: color }} />
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5, color: "var(--ink-muted)" }} className="mono">
                    <span>样本 {s.count}</span>
                    <span style={{ color: s.failed_cases > 0 ? "var(--rose)" : "var(--emerald)" }}>
                      失败 {s.failed_cases}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>分组 (group)</th>
                  <th>样本数</th>
                  <th>失败数</th>
                  <th>得分</th>
                  <th style={{ width: "38%" }}>健康度分布</th>
                </tr>
              </thead>
              <tbody>
                {sorted.map((s) => {
                  const color = healthColor(s.score);
                  return (
                    <tr key={s.group}>
                      <td><code>{s.group}</code></td>
                      <td className="mono">{s.count}</td>
                      <td className="mono" style={{ color: s.failed_cases > 0 ? "var(--rose)" : "var(--emerald)" }}>
                        {s.failed_cases}
                      </td>
                      <td className="mono" style={{ fontWeight: 600, color }}>
                        {s.score.toFixed(4)}
                      </td>
                      <td>
                        <div className="bar-wrap">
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
        )}
      </div>
    </div>
  );
};
