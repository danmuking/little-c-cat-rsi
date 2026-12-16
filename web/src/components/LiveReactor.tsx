import React from "react";
import {
  deriveRoundStages,
  normalizeStageIndex,
  PIPELINE_STAGES,
  type CheckpointInfo,
  type RoundRecord,
  type StageState,
} from "../types";

interface Props {
  activeRound: CheckpointInfo | null | undefined;
  latestRound: RoundRecord | null;
  primaryMetric: string;
  demoMode: boolean;
  simRunning: boolean;
  onToggleSim: () => void;
  onInspectRound?: (roundId: string) => void;
}

export const LiveReactor: React.FC<Props> = ({
  activeRound,
  latestRound,
  primaryMetric,
  demoMode,
  simRunning,
  onToggleSim,
  onInspectRound,
}) => {
  const isRunning = Boolean(activeRound && activeRound.status !== "done");
  const roundLabel = isRunning ? activeRound!.round_id : latestRound?.round ?? "IDLE";
  const stages: StageState[] = isRunning
    ? deriveRoundStages(null, activeRound, primaryMetric)
    : deriveRoundStages(latestRound, null, primaryMetric);

  const doneCount = stages.filter((s) => s === "done").length;
  const activeIdx = isRunning ? normalizeStageIndex(activeRound!.stage) : -1;
  const pct = isRunning
    ? Math.round(((activeIdx + 0.5) / PIPELINE_STAGES.length) * 100)
    : latestRound
    ? Math.round((doneCount / PIPELINE_STAGES.length) * 100)
    : 0;

  const currentStageMeta =
    activeIdx >= 0 ? PIPELINE_STAGES[activeIdx] : PIPELINE_STAGES[PIPELINE_STAGES.length - 1];

  const statusText = isRunning
    ? `正在执行 · ${currentStageMeta.label} (${currentStageMeta.env})`
    : latestRound
    ? `最近轮次已完成 · 判定 ${latestRound.gate.decision.toUpperCase()}`
    : "引擎待命中 · 等待新一轮演进启动";

  return (
    <section className={`reactor-shell ${isRunning ? "is-running" : ""}`} aria-label="实时轮次推进器">
      <div className="hud-corner tl" />
      <div className="hud-corner tr" />
      <div className="hud-corner bl" />
      <div className="hud-corner br" />

      {/* Left: Orbital Radar Core */}
      <div className="reactor-core-wrap">
        <div className="orbital-core">
          <svg viewBox="0 0 132 132" className="orbital-svg" aria-hidden="true">
            <defs>
              <linearGradient id="orbGrad" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stopColor="var(--cyan)" />
                <stop offset="55%" stopColor="var(--emerald)" />
                <stop offset="100%" stopColor="var(--violet)" />
              </linearGradient>
            </defs>
            {/* Outer dashed rotating ring */}
            <circle
              cx="66"
              cy="66"
              r="58"
              fill="none"
              stroke="var(--border-strong)"
              strokeWidth="1.4"
              strokeDasharray="6 6"
              className="orbit-spin-cw"
            />
            {/* Middle arc progress ring */}
            <circle
              cx="66"
              cy="66"
              r="49"
              fill="none"
              stroke="var(--border)"
              strokeWidth="4"
              opacity="0.45"
            />
            <circle
              cx="66"
              cy="66"
              r="49"
              fill="none"
              stroke="url(#orbGrad)"
              strokeWidth="4"
              strokeLinecap="round"
              strokeDasharray={2 * Math.PI * 49}
              strokeDashoffset={2 * Math.PI * 49 * (1 - pct / 100)}
              transform="rotate(-90 66 66)"
              style={{ transition: "stroke-dashoffset 450ms ease" }}
            />
            {/* Inner counter-rotating tick ring */}
            <circle
              cx="66"
              cy="66"
              r="40"
              fill="none"
              stroke="var(--cyan)"
              strokeWidth="1.2"
              strokeDasharray="2 7"
              opacity="0.65"
              className="orbit-spin-ccw"
            />
          </svg>
          {isRunning && <div className="radar-sweep" />}
          <div className="hex-core-inner">
            <span className="mono" style={{ fontSize: 10, color: "var(--ink-muted)", letterSpacing: "0.08em" }}>
              {isRunning ? "ACTIVE" : "ROUND"}
            </span>
            <strong className="mono" style={{ fontSize: 15, color: isRunning ? "var(--cyan)" : "var(--ink)" }}>
              {roundLabel}
            </strong>
            <span className="mono" style={{ fontSize: 11, color: "var(--emerald)" }}>
              {pct}%
            </span>
          </div>
        </div>
      </div>

      {/* Right: 8-Stage Hexagonal Conduit Pipeline */}
      <div className="reactor-main">
        <div className="reactor-header">
          <div className="reactor-title-row">
            <span className={`reactor-beacon ${isRunning ? "live" : ""}`} />
            <span className="reactor-heading">8 阶段演进状态机</span>
            <span className="reactor-status-pill mono">{statusText}</span>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {demoMode && (
              <button
                className={`icon-btn ${simRunning ? "active" : ""}`}
                onClick={onToggleSim}
                title="在演示模式下模拟实时阶段推进"
              >
                {simRunning ? "⏸ 暂停模拟推进" : "▶ 模拟实时推进"}
              </button>
            )}
            {!isRunning && latestRound && onInspectRound && (
              <button
                className="icon-btn mono"
                onClick={() => onInspectRound(latestRound.round)}
              >
                查看 {latestRound.round} Trace →
              </button>
            )}
          </div>
        </div>

        <div className="hex-pipeline">
          {PIPELINE_STAGES.map((st, idx) => {
            const state = stages[idx];
            const prevDone = idx > 0 && (stages[idx - 1] === "done" || stages[idx - 1] === "active");
            return (
              <React.Fragment key={st.key}>
                {idx > 0 && (
                  <div className={`conduit ${prevDone ? "lit" : ""} ${state === "active" ? "flowing" : ""}`}>
                    <div className="conduit-beam" />
                  </div>
                )}
                <div className={`hex-stage-node state-${state}`} title={`${st.label} · ${st.env}`}>
                  <div className="hex-badge">
                    <span className="mono hex-idx">
                      {state === "done" ? "✓" : state === "blocked" ? "✕" : `0${idx + 1}`}
                    </span>
                  </div>
                  <div className="hex-stage-short mono">{st.short}</div>
                  <div className="hex-stage-label">{st.label}</div>
                </div>
              </React.Fragment>
            );
          })}
        </div>
      </div>
    </section>
  );
};
