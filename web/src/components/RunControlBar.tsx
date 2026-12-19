import React, { useEffect, useState } from "react";
import type { JobStatusPayload } from "../types";

interface Props {
  job: JobStatusPayload | null;
  demoMode: boolean;
  onOpenConfig: () => void;
  onRunBaseline: () => void;
  onStartRun: (opts: { rounds: number; algo: string; maxCostUsd: number }) => void;
  onStopJob: () => void;
}

export const RunControlBar: React.FC<Props> = ({
  job,
  demoMode,
  onOpenConfig,
  onRunBaseline,
  onStartRun,
  onStopJob,
}) => {
  const [algo, setAlgo] = useState(job?.config?.algo ?? "hyperband");
  const [rounds, setRounds] = useState(job?.config?.rounds ?? 5);
  const [maxCost, setMaxCost] = useState(job?.config?.max_cost_usd ?? 20);
  const [showLogs, setShowLogs] = useState(false);

  useEffect(() => {
    if (job?.config) {
      setAlgo(job.config.algo);
      setRounds(job.config.rounds);
      setMaxCost(job.config.max_cost_usd);
    }
  }, [job?.config?.algo, job?.config?.rounds, job?.config?.max_cost_usd]);

  const running = Boolean(job?.running);
  const logs = job?.logs ?? [];

  return (
    <section className="run-bar" aria-label="网页端任务执行控制">
      <div className="run-bar-main">
        <div className="run-bar-fields">
          <label className="inline-field">
            <span>算法</span>
            <select
              className="field-input mono"
              value={algo}
              disabled={running}
              onChange={(e) => setAlgo(e.target.value)}
            >
              <option value="hyperband">hyperband</option>
              <option value="successive_halving">successive_halving</option>
              <option value="map_elites">map_elites</option>
              <option value="gepa">gepa</option>
              <option value="harness2">harness2</option>
              <option value="hill_climb">hill_climb</option>
            </select>
          </label>

          <label className="inline-field">
            <span>目标轮次</span>
            <input
              type="number"
              min={1}
              max={200}
              className="field-input mono"
              style={{ width: 76 }}
              value={rounds}
              disabled={running}
              onChange={(e) => setRounds(Math.max(1, Number(e.target.value) || 1))}
            />
          </label>

          <label className="inline-field">
            <span>预算熔断 (USD)</span>
            <input
              type="number"
              min={0}
              step={1}
              className="field-input mono"
              style={{ width: 86 }}
              value={maxCost}
              disabled={running}
              onChange={(e) => setMaxCost(Math.max(0, Number(e.target.value) || 0))}
            />
          </label>
        </div>

        <div className="run-bar-actions">
          {demoMode ? (
            <span className="panel-note">退出演示模式后可直接在此启动真实演进任务</span>
          ) : running ? (
            <>
              <span className="pill promote mono">
                正在后台运行 {job?.kind} (PID {job?.pid})
              </span>
              <button
                className="ctrl-btn"
                style={{ borderColor: "var(--signal-fault)", color: "var(--signal-fault)" }}
                onClick={onStopJob}
              >
                停止任务
              </button>
            </>
          ) : (
            <>
              <button className="ctrl-btn" onClick={onRunBaseline}>
                运行基线
              </button>
              <button
                className="action-primary"
                onClick={() => onStartRun({ rounds, algo, maxCostUsd: maxCost })}
              >
                启动演进
              </button>
            </>
          )}

          <button
            type="button"
            className="ctrl-btn"
            disabled={running}
            onClick={onOpenConfig}
            title="探测本机 CLI Agent 并实时修改 evolve.yaml"
          >
            Agent & 配置
          </button>

          {logs.length > 0 && (
            <button
              className={`ctrl-btn mono ${showLogs ? "is-active" : ""}`}
              onClick={() => setShowLogs((v) => !v)}
            >
              {showLogs ? "收起日志" : `运行日志 (${logs.length})`}
            </button>
          )}
        </div>
      </div>

      {showLogs && logs.length > 0 && (
        <pre className="json-well mono" style={{ marginTop: 10, maxHeight: 200 }}>
          {logs.join("\n")}
        </pre>
      )}
    </section>
  );
};
