import React, { useEffect, useState } from "react";
import { IconClose } from "../icons";
import type { JobStatusPayload } from "../types";

interface Props {
  open: boolean;
  job: JobStatusPayload | null;
  demoMode: boolean;
  onClose: () => void;
  onRunBaseline: () => void;
  onStartRun: (opts: { rounds: number; algo: string; maxCostUsd: number }) => void;
  onStopJob: () => void;
  onOpenConfig: () => void;
  onOpenLogs: () => void;
}

export const RunModal: React.FC<Props> = ({
  open,
  job,
  demoMode,
  onClose,
  onRunBaseline,
  onStartRun,
  onStopJob,
  onOpenConfig,
  onOpenLogs,
}) => {
  const [algo, setAlgo] = useState(job?.config?.algo ?? "hyperband");
  const [rounds, setRounds] = useState(job?.config?.rounds ?? 5);
  const [maxCost, setMaxCost] = useState(job?.config?.max_cost_usd ?? 20);

  useEffect(() => {
    if (job?.config) {
      setAlgo(job.config.algo);
      setRounds(job.config.rounds);
      setMaxCost(job.config.max_cost_usd);
    }
  }, [job?.config?.algo, job?.config?.rounds, job?.config?.max_cost_usd]);

  if (!open) return null;

  const running = Boolean(job?.running);
  const logsCount = job?.logs?.length ?? 0;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        style={{ maxWidth: 540 }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-label="演进任务启动与控制"
      >
        <div className="drawer-head">
          <div>
            <div className="eyebrow">任务调度控制</div>
            <h2 style={{ fontSize: 18, marginTop: 4 }}>启动演进 / 运行基线</h2>
          </div>
          <button className="ctrl-btn" onClick={onClose} aria-label="关闭">
            <IconClose size={14} />
          </button>
        </div>

        <div className="modal-body">
          {demoMode && (
            <div className="alert-banner">
              当前处于演示模式。退出演示模式后可直接在此触发真实基线评测与多轮演进。
            </div>
          )}

          {running && (
            <div
              className="panel"
              style={{
                padding: "12px 14px",
                borderColor: "var(--signal-active)",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
              }}
            >
              <div>
                <div className="mono" style={{ fontSize: 12.5, fontWeight: 600, color: "var(--signal-active)" }}>
                  正在后台运行：{job?.kind} (PID {job?.pid})
                </div>
                <div style={{ fontSize: 12, color: "var(--ink-secondary)", marginTop: 2 }}>
                  进度通过 SSE 自动同步至观测台与右侧 Agent。
                </div>
              </div>
              <button
                className="ctrl-btn"
                style={{ borderColor: "var(--signal-fault)", color: "var(--signal-fault)" }}
                onClick={() => {
                  onStopJob();
                  onClose();
                }}
              >
                停止任务
              </button>
            </div>
          )}

          <div className="form-grid">
            <label className="form-field" style={{ gridColumn: "1 / -1" }}>
              <span className="cell-label">演进算法 (algo)</span>
              <select
                className="field-input mono"
                value={algo}
                disabled={running}
                onChange={(e) => setAlgo(e.target.value)}
              >
                <option value="hyperband">hyperband（多保真度早停，省评测成本）</option>
                <option value="successive_halving">successive_halving（固定档位淘汰）</option>
                <option value="map_elites">map_elites（多岛屿质量-多样性）</option>
                <option value="gepa">gepa（Pareto 前沿 + 互补交叉）</option>
                <option value="harness2">harness2（并行探测 + 对比合成）</option>
                <option value="hill_climb">hill_climb（单路严格爬山）</option>
              </select>
            </label>

            <label className="form-field">
              <span className="cell-label">目标轮次 (rounds)</span>
              <input
                type="number"
                min={1}
                max={200}
                className="field-input mono"
                value={rounds}
                disabled={running}
                onChange={(e) => setRounds(Math.max(1, Number(e.target.value) || 1))}
              />
            </label>

            <label className="form-field">
              <span className="cell-label">预算熔断 (USD)</span>
              <input
                type="number"
                min={0}
                step={1}
                className="field-input mono"
                value={maxCost}
                disabled={running}
                onChange={(e) => setMaxCost(Math.max(0, Number(e.target.value) || 0))}
              />
            </label>
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              paddingTop: 10,
              borderTop: "1px solid var(--rule)",
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", gap: 6 }}>
              <button
                type="button"
                className="ctrl-btn"
                onClick={() => {
                  onClose();
                  onOpenConfig();
                }}
              >
                切换驱动 Agent
              </button>
              {logsCount > 0 && (
                <button
                  type="button"
                  className="ctrl-btn mono"
                  onClick={() => {
                    onClose();
                    onOpenLogs();
                  }}
                >
                  运行日志 ({logsCount})
                </button>
              )}
            </div>

            <div style={{ display: "flex", gap: 8 }}>
              <button
                type="button"
                className="ctrl-btn"
                disabled={demoMode || running}
                onClick={() => {
                  onRunBaseline();
                  onClose();
                }}
              >
                仅运行基线
              </button>
              <button
                type="button"
                className="action-primary"
                disabled={demoMode || running}
                onClick={() => {
                  onStartRun({ rounds, algo, maxCostUsd: maxCost });
                  onClose();
                }}
              >
                启动演进
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
