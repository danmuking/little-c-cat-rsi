import React, { useState } from "react";
import {
  deriveRoundStages,
  normalizeStageIndex,
  PIPELINE_STAGES,
  type CheckpointInfo,
  type OverviewData,
  type RoundRecord,
  type StageState,
} from "../types";

const STAGE_DETAILS: Record<string, string> = {
  select: "从谱系池与历史记录选定父代版本，建立本轮演进工作区与断点。",
  improve: "在隔离的 Git Worktree 子进程内调用模型修改候选代码，不可见 holdout。",
  validate: "检查路径越界与软链逃逸，并通过 Diff Guard 静态拦截作弊域名与下载指令。",
  build: "编译或准备候选产物镜像与依赖，确保可被评测沙箱只读挂载。",
  evaluate_dev: "在隔离沙箱中仅挂载 dev 分片算分；GEPA 模式会先用子集快筛。",
  gate: "使用安全 AST 引擎评估 accept_if 晋级条件，未达标直接淘汰不消耗 holdout。",
  evaluate_holdout: "仅在 dev 过关后触发，独立挂载 holdout 分片校验真实泛化能力。",
  record_promote: "写入 SQLite WAL 账本与 Trace，更新冠军指针与共享经验库。",
};

interface Props {
  overview: OverviewData | null;
  activeRound: CheckpointInfo | null | undefined;
  latestRound: RoundRecord | null;
  primaryMetric: string;
  demoMode: boolean;
  simRunning: boolean;
  onToggleSim: () => void;
  onStepSim: () => void;
  onInspectRound: (roundId: string) => void;
}

function ArcRing({
  radius,
  value,
  color,
  strokeWidth = 7,
}: {
  radius: number;
  value: number | null | undefined;
  color: string;
  strokeWidth?: number;
}) {
  const circ = 2 * Math.PI * radius;
  const clamped = value == null ? 0 : Math.max(0, Math.min(1, value));
  const dashOffset = circ * (1 - clamped);
  return (
    <>
      <circle
        cx="96"
        cy="96"
        r={radius}
        fill="none"
        stroke="var(--rule)"
        strokeWidth={strokeWidth}
      />
      {value != null && (
        <circle
          cx="96"
          cy="96"
          r={radius}
          fill="none"
          stroke={color}
          strokeWidth={strokeWidth}
          strokeLinecap="round"
          strokeDasharray={circ}
          strokeDashoffset={dashOffset}
          transform="rotate(-90 96 96)"
          style={{ transition: "stroke-dashoffset 520ms cubic-bezier(0.16, 1, 0.3, 1)" }}
        />
      )}
    </>
  );
}

const fmtScore = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(4));

export const EvolutionChronometer: React.FC<Props> = ({
  overview,
  activeRound,
  latestRound,
  primaryMetric,
  demoMode,
  simRunning,
  onToggleSim,
  onStepSim,
  onInspectRound,
}) => {
  const [inspectedStageIdx, setInspectedStageIdx] = useState<number | null>(null);

  const isRunning = Boolean(activeRound && activeRound.status !== "done");
  const roundLabel = isRunning ? activeRound!.round_id : latestRound?.round ?? "待命";
  const stages: StageState[] = isRunning
    ? deriveRoundStages(null, activeRound, primaryMetric)
    : deriveRoundStages(latestRound, null, primaryMetric);

  const activeIdx = isRunning ? normalizeStageIndex(activeRound!.stage) : -1;
  const doneCount = stages.filter((s) => s === "done").length;
  const progressPct = isRunning
    ? Math.round(((activeIdx + 0.5) / PIPELINE_STAGES.length) * 100)
    : latestRound
    ? Math.round((doneCount / PIPELINE_STAGES.length) * 100)
    : 0;

  const focusIdx = inspectedStageIdx ?? (activeIdx >= 0 ? activeIdx : PIPELINE_STAGES.length - 1);
  const focusStage = PIPELINE_STAGES[focusIdx];

  const dev = overview?.metrics.dev;
  const holdout = overview?.metrics.holdout;
  const sealed = overview?.metrics.sealed;
  const gap = dev != null && holdout != null ? holdout - dev : null;

  const ticks = Array.from({ length: 24 }, (_, i) => i * 15);

  return (
    <section className="chronometer-band" aria-label="演化仪表与 8 阶段实时进度">
      {/* Left: Concentric Triple-Arc Precision Dial */}
      <div className="chronometer-dial-col">
        <svg viewBox="0 0 192 192" className="chronometer-svg" role="img" aria-label="三指标同心弧形仪表">
          {/* Bezel ticks */}
          {ticks.map((deg) => {
            const major = deg % 90 === 0;
            return (
              <line
                key={deg}
                x1="96"
                y1={major ? "5" : "8"}
                x2="96"
                y2="13"
                stroke={major ? "var(--rule-strong)" : "var(--rule)"}
                strokeWidth={major ? "1.6" : "1"}
                transform={`rotate(${deg} 96 96)`}
              />
            );
          })}

          {/* Concentric metric arcs */}
          <ArcRing radius={74} value={dev} color="var(--signal-active)" strokeWidth={7.5} />
          <ArcRing radius={60} value={holdout} color="var(--signal-holdout)" strokeWidth={7} />
          <ArcRing radius={46} value={sealed} color="var(--signal-sealed)" strokeWidth={6.5} />

          {/* Live sweeping phase needle (only rotates while a round is running) */}
          {isRunning && (
            <g className="sweep-arm">
              <line
                x1="96"
                y1="96"
                x2="96"
                y2="16"
                stroke="var(--signal-active)"
                strokeWidth="1.4"
                opacity="0.72"
              />
              <circle cx="96" cy="16" r="2.6" fill="var(--signal-active)" />
            </g>
          )}

          {/* Center readout */}
          <circle cx="96" cy="96" r="33" fill="var(--surface-plate)" stroke="var(--rule)" strokeWidth="1" />
          <text
            x="96"
            y="92"
            textAnchor="middle"
            fill="var(--ink-primary)"
            fontSize="14"
            fontWeight="700"
            className="mono"
          >
            {roundLabel}
          </text>
          <text
            x="96"
            y="110"
            textAnchor="middle"
            fill={isRunning ? "var(--signal-active)" : "var(--ink-muted)"}
            fontSize="11.5"
            className="mono"
          >
            {progressPct}%
          </text>
        </svg>

        <div className="dial-readouts">
          <div className="dial-row">
            <div className="dial-row-head">
              <span className="dial-swatch" style={{ background: "var(--signal-active)" }} />
              <span>晋级分 (dev)</span>
            </div>
            <div className="dial-row-val mono" style={{ color: "var(--signal-active)" }}>
              {fmtScore(dev)}
            </div>
          </div>

          <div className="dial-row">
            <div className="dial-row-head">
              <span className="dial-swatch" style={{ background: "var(--signal-holdout)" }} />
              <span>留出验收 (holdout)</span>
            </div>
            <div className="dial-row-val mono" style={{ color: "var(--signal-holdout)" }}>
              {fmtScore(holdout)}
            </div>
            {gap != null && (
              <div
                className="dial-gap mono"
                style={{ color: gap >= -0.03 ? "var(--signal-active)" : "var(--signal-fault)" }}
              >
                泛化差 {gap >= 0 ? "+" : ""}
                {gap.toFixed(4)}
              </div>
            )}
          </div>

          <div className="dial-row">
            <div className="dial-row-head">
              <span className="dial-swatch" style={{ background: "var(--signal-sealed)" }} />
              <span>隐藏测评 (sealed)</span>
            </div>
            <div className="dial-row-val mono" style={{ color: "var(--signal-sealed)" }}>
              {fmtScore(sealed)}
            </div>
          </div>
        </div>
      </div>

      {/* Right: 8-Stage Live Execution Phase Track */}
      <div className="chronometer-track-col">
        <div className="track-top">
          <div className="track-headline">
            <div className="track-round-line">
              <span className="track-round-id mono">{roundLabel}</span>
              <span className={`pill ${isRunning ? "promote" : latestRound?.gate.decision ?? "seed"}`}>
                {isRunning
                  ? `执行第 ${activeIdx + 1}/8 步：${PIPELINE_STAGES[activeIdx].label}`
                  : latestRound
                  ? `已完成（${latestRound.gate.decision}）`
                  : "等待启动"}
              </span>
            </div>
            <div className="track-stage-desc">
              点击任意阶段圆点查看该步的运行环境与职责
            </div>
          </div>

          <div className="track-actions">
            {demoMode && (
              <>
                <button
                  className={`ctrl-btn ${simRunning ? "is-active" : ""}`}
                  onClick={onToggleSim}
                >
                  {simRunning ? "暂停模拟" : "继续模拟"}
                </button>
                <button className="ctrl-btn" onClick={onStepSim}>
                  单步推进
                </button>
              </>
            )}
            {!isRunning && latestRound && (
              <button className="ctrl-btn" onClick={() => onInspectRound(latestRound.round)}>
                检查 {latestRound.round} 轨迹
              </button>
            )}
          </div>
        </div>

        {/* 8-Stage Circular Phase Rail */}
        <div className="phase-rail" role="list" aria-label="8 阶段执行轨道">
          {PIPELINE_STAGES.map((st, idx) => {
            const state = stages[idx];
            const prevDone = idx > 0 && (stages[idx - 1] === "done" || stages[idx - 1] === "active");
            const isInspected = inspectedStageIdx === idx;
            return (
              <React.Fragment key={st.key}>
                {idx > 0 && (
                  <div
                    className={`phase-link ${prevDone ? "is-lit" : ""} ${state === "active" ? "is-flowing" : ""}`}
                    aria-hidden="true"
                  />
                )}
                <button
                  type="button"
                  role="listitem"
                  className={`phase-node is-${state} ${isInspected ? "is-inspected" : ""}`}
                  onClick={() => setInspectedStageIdx(idx === inspectedStageIdx ? null : idx)}
                >
                  <span className="phase-circle mono">
                    {state === "done" ? "✓" : state === "blocked" ? "✕" : idx + 1}
                  </span>
                  <span className="phase-name">{st.label}</span>
                  <span className="phase-env">{st.env}</span>
                </button>
              </React.Fragment>
            );
          })}
        </div>

        {/* Focused Stage Readout */}
        <div className="stage-callout">
          <div>
            <strong>
              第 {focusIdx + 1} 步 {focusStage.label}
            </strong>
            <span style={{ marginLeft: 10 }}>{STAGE_DETAILS[focusStage.key]}</span>
          </div>
          <span className="mono" style={{ color: "var(--ink-muted)", fontSize: 12 }}>
            运行环境：{focusStage.env}
          </span>
        </div>
      </div>
    </section>
  );
};
