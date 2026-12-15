import React, { useEffect, useState } from "react";

type TabKey = "overview" | "rounds" | "trends" | "slices";

interface Directive {
  kind: string;
  severity: string;
  message: string;
  suggestion: string;
}

interface OverviewData {
  adapter: string;
  primary_metric: string;
  total_rounds: number;
  promotes: number;
  champion_round: string | null;
  champion_sha: string;
  total_cost_usd: number;
  metrics: { dev: number | null; holdout: number | null; sealed: number | null };
  decision_counts: Record<string, number>;
  directives: Directive[];
}

interface RoundRecord {
  round: string;
  parent: string;
  algo: string;
  diff: { files: number; added: number; removed: number; sha: string };
  scores: Record<string, Record<string, number>>;
  gate: { decision: string; reason: string; delta: number | null };
  cost: { usd: number | null; wall_s: number };
  eval_image: string;
}

interface TrendPoint {
  round: string;
  decision: string;
  dev: number | null;
  holdout: number | null;
  sealed: number | null;
  eval_image: string;
}

interface SliceGroup {
  group: string;
  score: number;
  count: number;
  failed_cases: number;
}

const fmt = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(4));

export default function App() {
  const [tab, setTab] = useState<TabKey>("overview");
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [rounds, setRounds] = useState<RoundRecord[]>([]);
  const [selectedRound, setSelectedRound] = useState<{ record: RoundRecord; trace: unknown[] } | null>(null);
  const [trends, setTrends] = useState<{ noise_band: number; points: TrendPoint[]; image_changes: { round: string; to: string }[] } | null>(null);
  const [slices, setSlices] = useState<SliceGroup[]>([]);

  const loadAll = async () => {
    const [ov, rd, tr, sl] = await Promise.all([
      fetch("/api/overview").then((r) => r.json()),
      fetch("/api/rounds").then((r) => r.json()),
      fetch("/api/trends").then((r) => r.json()),
      fetch("/api/slices").then((r) => r.json()),
    ]);
    setOverview(ov);
    setRounds(rd.records || []);
    setTrends(tr);
    setSlices(sl.groups || []);
  };

  useEffect(() => {
    loadAll();
    const es = new EventSource("/api/stream");
    es.onmessage = () => loadAll();
    return () => es.close();
  }, []);

  const inspectRound = async (rid: string) => {
    const res = await fetch(`/api/rounds/${encodeURIComponent(rid)}`).then((r) => r.json());
    setSelectedRound(res);
  };

  const primary = overview?.primary_metric ?? "score";

  return (
    <div className="shell">
      <header className="topbar">
        <h1>RSI 看板 · {overview?.adapter ?? "loading..."}</h1>
        <span style={{ color: "var(--muted)", fontSize: 12 }}>
          主指标: <code>{primary}</code> · 只读实时视图 (SSE)
        </span>
      </header>

      {/* Three simultaneous metrics banner (spec §8) */}
      <section className="grid3">
        <div className="card">
          <div className="label">晋级分 (dev)</div>
          <div className="val accent">{fmt(overview?.metrics.dev)}</div>
        </div>
        <div className="card">
          <div className="label">留出验收 (holdout)</div>
          <div className="val">{fmt(overview?.metrics.holdout)}</div>
        </div>
        <div className="card">
          <div className="label">隐藏测评 (sealed)</div>
          <div className="val">{fmt(overview?.metrics.sealed)}</div>
        </div>
      </section>

      <nav className="tabs">
        {(
          [
            ["overview", "第一屏 · 运转"],
            ["rounds", "第二屏 · 一轮"],
            ["trends", "第三屏 · 趋势"],
            ["slices", "第四屏 · 切片"],
          ] as [TabKey, string][]
        ).map(([k, label]) => (
          <button key={k} className={`tab ${tab === k ? "active" : ""}`} onClick={() => setTab(k)}>
            {label}
          </button>
        ))}
      </nav>

      {tab === "overview" && overview && (
        <div>
          <div className="grid4">
            <div className="card"><div className="label">轮次总数</div><div className="val">{overview.total_rounds}</div></div>
            <div className="card"><div className="label">晋级次数</div><div className="val accent">{overview.promotes}</div></div>
            <div className="card"><div className="label">当前冠军</div><div className="val">{overview.champion_round ?? "—"}</div></div>
            <div className="card"><div className="label">累计花费 (USD)</div><div className="val">${overview.total_cost_usd.toFixed(2)}</div></div>
          </div>

          <div className="card" style={{ marginBottom: 16 }}>
            <div className="label" style={{ marginBottom: 8 }}>Overseer 外圈指令</div>
            {overview.directives.length === 0 ? (
              <div style={{ color: "var(--muted)" }}>无异常告警，循环健康运行。</div>
            ) : (
              overview.directives.map((d, i) => (
                <div key={i} className={`directive ${d.severity}`}>
                  <strong>[{d.kind}]</strong> {d.message} — 建议: <code>{d.suggestion}</code>
                </div>
              ))
            )}
          </div>

          <div className="card">
            <div className="label" style={{ marginBottom: 8 }}>判定分布</div>
            <table>
              <thead><tr><th>判定</th><th>次数</th></tr></thead>
              <tbody>
                {Object.entries(overview.decision_counts).map(([k, v]) => (
                  <tr key={k}><td><code>{k}</code></td><td>{v}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "rounds" && (
        <div className="card">
          <table>
            <thead>
              <tr><th>轮次</th><th>算法</th><th>改动</th><th>dev</th><th>holdout</th><th>判定</th><th>理由</th></tr>
            </thead>
            <tbody>
              {rounds.map((r) => (
                <tr key={r.round} className="clickable" onClick={() => inspectRound(r.round)}>
                  <td><code>{r.round}</code></td>
                  <td>{r.algo}</td>
                  <td>{r.diff.files}f (+{r.diff.added}/-{r.diff.removed})</td>
                  <td>{fmt(r.scores?.dev?.[primary])}</td>
                  <td>{fmt(r.scores?.holdout?.[primary])}</td>
                  <td><code>{r.gate.decision}</code></td>
                  <td>{r.gate.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {selectedRound && (
            <div style={{ marginTop: 18 }}>
              <div className="label" style={{ marginBottom: 6 }}>Trace 明细 ({selectedRound.record.round})</div>
              <pre>{JSON.stringify(selectedRound.trace, null, 2)}</pre>
            </div>
          )}
        </div>
      )}

      {tab === "trends" && trends && (
        <div className="card">
          <div className="label" style={{ marginBottom: 10 }}>
            分数趋势（含 ±3σ 噪声带 = ±{trends.noise_band.toFixed(4)}）
          </div>
          <TrendChart points={trends.points} noiseBand={trends.noise_band} />
          {trends.image_changes.length > 0 && (
            <div style={{ marginTop: 12, fontSize: 12, color: "var(--muted)" }}>
              评测镜像变更点: {trends.image_changes.map((c) => `${c.round} -> ${c.to}`).join(" | ")}
            </div>
          )}
        </div>
      )}

      {tab === "slices" && (
        <div className="card">
          <div className="label" style={{ marginBottom: 10 }}>当前冠军按分组切片得分（定位平台期瓶颈）</div>
          <table>
            <thead><tr><th>分组 (group)</th><th>样本数</th><th>失败数</th><th>得分</th><th style={{ width: "35%" }}>分布</th></tr></thead>
            <tbody>
              {slices.map((s) => (
                <tr key={s.group}>
                  <td><code>{s.group}</code></td>
                  <td>{s.count}</td>
                  <td>{s.failed_cases}</td>
                  <td>{s.score.toFixed(4)}</td>
                  <td>
                    <div className="bar-wrap">
                      <div className="bar-fill" style={{ width: `${Math.min(100, Math.max(0, s.score * 100))}%` }} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function TrendChart({ points, noiseBand }: { points: TrendPoint[]; noiseBand: number }) {
  const valid = points.filter((p) => p.dev != null);
  if (valid.length === 0) return <div style={{ color: "var(--muted)" }}>暂无可绘制数据</div>;
  const W = 820, H = 260, PAD = 32;
  const xAt = (i: number) => PAD + (valid.length === 1 ? (W - 2 * PAD) / 2 : (i / (valid.length - 1)) * (W - 2 * PAD));
  const yAt = (v: number) => H - PAD - Math.max(0, Math.min(1, v)) * (H - 2 * PAD);

  const devLine = valid.map((p, i) => `${xAt(i)},${yAt(p.dev!)}`).join(" ");
  const bandPoly = [
    ...valid.map((p, i) => `${xAt(i)},${yAt(p.dev! + noiseBand)}`),
    ...[...valid].reverse().map((p, i) => `${xAt(valid.length - 1 - i)},${yAt(p.dev! - noiseBand)}`),
  ].join(" ");
  const hoPoints = valid.map((p, i) => (p.holdout != null ? { x: xAt(i), y: yAt(p.holdout), r: p.round } : null)).filter(Boolean) as { x: number; y: number; r: string }[];

  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto", display: "block" }}>
      <line x1={PAD} y1={H - PAD} x2={W - PAD} y2={H - PAD} stroke="#dcdcd6" />
      <line x1={PAD} y1={PAD} x2={PAD} y2={H - PAD} stroke="#dcdcd6" />
      <polygon points={bandPoly} fill="rgba(47, 93, 80, 0.14)" />
      <polyline fill="none" stroke="#2f5d50" strokeWidth="2" points={devLine} />
      {hoPoints.map((pt, idx) => (
        <circle key={idx} cx={pt.x} cy={pt.y} r="4" fill="#c79a52" />
      ))}
    </svg>
  );
}
