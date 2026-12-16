import React, { useMemo, useState } from "react";
import { IconCrown, IconSearch } from "../icons";
import {
  deriveRoundStages,
  PIPELINE_STAGES,
  type CheckpointInfo,
  type RoundRecord,
} from "../types";

type SortKey = "round" | "dev" | "holdout" | "delta" | "cost" | "wall_s";

interface Props {
  rounds: RoundRecord[];
  checkpoints: Record<string, CheckpointInfo>;
  primaryMetric: string;
  championRound: string | null;
  selectedRoundId: string | null;
  initialDecisionFilter: string;
  searchInputRef: React.RefObject<HTMLInputElement | null>;
  onSelectRound: (roundId: string) => void;
  onClearExternalFilter: () => void;
}

const fmt = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(4));

export const RoundsView: React.FC<Props> = ({
  rounds,
  checkpoints,
  primaryMetric,
  championRound,
  selectedRoundId,
  initialDecisionFilter,
  searchInputRef,
  onSelectRound,
  onClearExternalFilter,
}) => {
  const [query, setQuery] = useState("");
  const [decisionFilter, setDecisionFilter] = useState<string>(initialDecisionFilter || "all");
  const [algoFilter, setAlgoFilter] = useState<string>("all");
  const [sortKey, setSortKey] = useState<SortKey>("round");
  const [sortAsc, setSortAsc] = useState<boolean>(false);

  React.useEffect(() => {
    if (initialDecisionFilter) {
      setDecisionFilter(initialDecisionFilter);
    }
  }, [initialDecisionFilter]);

  const decisions = useMemo(() => {
    const s = new Set<string>();
    rounds.forEach((r) => s.add(r.gate.decision));
    return ["all", ...Array.from(s)];
  }, [rounds]);

  const algos = useMemo(() => {
    const s = new Set<string>();
    rounds.forEach((r) => s.add(r.algo));
    return ["all", ...Array.from(s)];
  }, [rounds]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = rounds.filter((r) => {
      if (decisionFilter !== "all" && r.gate.decision !== decisionFilter) return false;
      if (algoFilter !== "all" && r.algo !== algoFilter) return false;
      if (!q) return true;
      return (
        r.round.toLowerCase().includes(q) ||
        r.algo.toLowerCase().includes(q) ||
        r.parent.toLowerCase().includes(q) ||
        r.diff.sha.toLowerCase().includes(q) ||
        r.gate.reason.toLowerCase().includes(q) ||
        r.gate.decision.toLowerCase().includes(q)
      );
    });

    const valOf = (r: RoundRecord, key: SortKey): number | string => {
      switch (key) {
        case "dev":
          return r.scores?.dev?.[primaryMetric] ?? -Infinity;
        case "holdout":
          return r.scores?.holdout?.[primaryMetric] ?? -Infinity;
        case "delta":
          return r.gate.delta ?? -Infinity;
        case "cost":
          return r.cost.usd ?? -Infinity;
        case "wall_s":
          return r.cost.wall_s;
        default:
          return r.round;
      }
    };

    return [...list].sort((a, b) => {
      const av = valOf(a, sortKey);
      const bv = valOf(b, sortKey);
      const cmp =
        typeof av === "string" && typeof bv === "string"
          ? av.localeCompare(bv, undefined, { numeric: true })
          : Number(av) - Number(bv);
      return sortAsc ? cmp : -cmp;
    });
  }, [rounds, query, decisionFilter, algoFilter, sortKey, sortAsc, primaryMetric]);

  const toggleSort = (k: SortKey) => {
    if (sortKey === k) {
      setSortAsc(!sortAsc);
    } else {
      setSortKey(k);
      setSortAsc(false);
    }
  };

  const sortArrow = (k: SortKey) => (sortKey === k ? (sortAsc ? " ↑" : " ↓") : "");

  return (
    <div className="card view-enter">
      <div className="toolbar">
        <div className="search-wrap">
          <IconSearch size={15} />
          <input
            ref={searchInputRef}
            className="search-input"
            placeholder="搜索轮次、SHA、算法、理由... (按 / 聚焦)"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>

        <div className="filter-group">
          {decisions.map((d) => (
            <button
              key={d}
              className={`filter-pill mono ${decisionFilter === d ? "active" : ""}`}
              onClick={() => {
                setDecisionFilter(d);
                onClearExternalFilter();
              }}
            >
              {d === "all" ? "全部判定" : d}
            </button>
          ))}
        </div>

        {algos.length > 2 && (
          <div className="filter-group">
            {algos.map((a) => (
              <button
                key={a}
                className={`filter-pill mono ${algoFilter === a ? "active" : ""}`}
                onClick={() => setAlgoFilter(a)}
              >
                {a === "all" ? "全部算法" : a}
              </button>
            ))}
          </div>
        )}
      </div>

      <div style={{ fontSize: 12, color: "var(--ink-muted)", marginBottom: 10 }}>
        共显示 <strong className="mono">{filtered.length}</strong> / {rounds.length} 轮 · 每行右侧 8 颗菱形节点实时映射 8 阶段执行状态（悬停看阶段名，点击行打开 Trace）
      </div>

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th className="sortable" onClick={() => toggleSort("round")}>
                轮次{sortArrow("round")}
              </th>
              <th>8 阶段执行进度</th>
              <th>算法</th>
              <th>代码改动</th>
              <th className="sortable" onClick={() => toggleSort("dev")}>
                dev{sortArrow("dev")}
              </th>
              <th className="sortable" onClick={() => toggleSort("delta")}>
                Δ delta{sortArrow("delta")}
              </th>
              <th className="sortable" onClick={() => toggleSort("holdout")}>
                holdout{sortArrow("holdout")}
              </th>
              <th className="sortable" onClick={() => toggleSort("cost")}>
                成本 / 耗时{sortArrow("cost")}
              </th>
              <th>判定</th>
              <th>理由</th>
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={10} style={{ textAlign: "center", padding: 28, color: "var(--ink-muted)" }}>
                  没有匹配的轮次记录
                </td>
              </tr>
            ) : (
              filtered.map((r) => {
                const dev = r.scores?.dev?.[primaryMetric];
                const ho = r.scores?.holdout?.[primaryMetric];
                const isChamp = r.round === championRound;
                const isSelected = r.round === selectedRoundId;
                const stages = deriveRoundStages(r, checkpoints[r.round], primaryMetric);
                return (
                  <tr
                    key={r.round}
                    className={`clickable ${isSelected ? "selected-row" : ""}`}
                    onClick={() => onSelectRound(r.round)}
                  >
                    <td className="mono">
                      <div>
                        <strong>{r.round}</strong>
                        {isChamp && (
                          <span style={{ marginLeft: 6, color: "var(--emerald)" }} title="当前冠军">
                            <IconCrown size={13} />
                          </span>
                        )}
                      </div>
                      <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>← {r.parent}</div>
                    </td>
                    <td>
                      <div className="mini-stage-chain" aria-label="8 阶段进度">
                        {stages.map((st, idx) => (
                          <span
                            key={PIPELINE_STAGES[idx].key}
                            className={`mini-diamond st-${st}`}
                            title={`${idx + 1}. ${PIPELINE_STAGES[idx].label} (${PIPELINE_STAGES[idx].short}): ${st}`}
                          />
                        ))}
                      </div>
                    </td>
                    <td>
                      <span className="badge algo mono">{r.algo}</span>
                    </td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      <span>{r.diff.files}f </span>
                      <span className="diff-add">+{r.diff.added}</span>
                      <span>/</span>
                      <span className="diff-del">-{r.diff.removed}</span>
                    </td>
                    <td className="mono">{fmt(dev)}</td>
                    <td className="mono">
                      {r.gate.delta == null ? (
                        <span style={{ color: "var(--ink-muted)" }}>—</span>
                      ) : (
                        <span style={{ color: r.gate.delta >= 0 ? "var(--emerald)" : "var(--rose)" }}>
                          {r.gate.delta >= 0 ? "+" : ""}
                          {r.gate.delta.toFixed(4)}
                        </span>
                      )}
                    </td>
                    <td className="mono">{fmt(ho)}</td>
                    <td className="mono" style={{ color: "var(--ink-dim)", fontSize: 12 }}>
                      {r.cost.usd == null ? "—" : `$${r.cost.usd.toFixed(3)}`} · {r.cost.wall_s.toFixed(1)}s
                    </td>
                    <td>
                      <span className={`badge ${r.gate.decision} mono`}>{r.gate.decision}</span>
                    </td>
                    <td className="reason-cell">{r.gate.reason}</td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};
