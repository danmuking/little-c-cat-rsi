import React, { useCallback, useEffect, useRef, useState } from "react";
import { ControlView } from "./components/ControlView";
import { ConfigModal } from "./components/ConfigModal";
import { CopilotDrawer } from "./components/CopilotDrawer";
import { EvolutionChronometer } from "./components/EvolutionChronometer";
import { HostingView } from "./components/HostingView";
import { LogsModal } from "./components/LogsModal";
import { OnboardModal } from "./components/OnboardModal";
import { OverviewView } from "./components/OverviewView";
import { RoundDrawer } from "./components/RoundDrawer";
import { RoundsView } from "./components/RoundsView";
import { RunModal } from "./components/RunModal";
import { SlicesView } from "./components/SlicesView";
import { TrendsView } from "./components/TrendsView";
import {
  buildDemoRoundDetail,
  DEMO_INTERVENTIONS,
  DEMO_OVERVIEW,
  DEMO_REGRESSION,
  DEMO_ROUNDS,
  DEMO_SLICES,
  DEMO_TRENDS,
} from "./demoData";
import {
  IconActivity,
  IconGrid,
  IconLayers,
  IconMoon,
  IconRefresh,
  IconShield,
  IconSpark,
  IconSun,
  IconTrend,
} from "./icons";
import {
  PIPELINE_STAGES,
  type AdapterSummary,
  type CheckpointInfo,
  type FeedbackPayload,
  type HostedListPayload,
  type InterventionsPayload,
  type JobStatusPayload,
  type OverviewData,
  type RegressionPayload,
  type RoundDetailPayload,
  type RoundRecord,
  type SliceGroup,
  type TabKey,
  type ThemeMode,
  type TrendsData,
} from "./types";

const TABS: { key: TabKey; label: string; shortcut: string; Icon: React.FC<{ size?: number }> }[] = [
  { key: "overview", label: "总览", shortcut: "1", Icon: IconActivity },
  { key: "rounds", label: "轮次", shortcut: "2", Icon: IconLayers },
  { key: "trends", label: "趋势", shortcut: "3", Icon: IconTrend },
  { key: "slices", label: "切片", shortcut: "4", Icon: IconGrid },
  { key: "control", label: "交付与干预", shortcut: "5", Icon: IconShield },
  { key: "hosting", label: "托管与回流", shortcut: "6", Icon: IconSpark },
];

export default function App() {
  const [tab, setTab] = useState<TabKey>("overview");
  const [theme, setTheme] = useState<ThemeMode>(() => {
    const saved = localStorage.getItem("rsi-theme");
    return saved === "light" ? "light" : "dark";
  });
  const [demoMode, setDemoMode] = useState(false);
  const [simRunning, setSimRunning] = useState(true);
  const [simStageIdx, setSimStageIdx] = useState(4);

  const [sseState, setSseState] = useState<"connecting" | "live" | "offline">("connecting");
  const [refreshing, setRefreshing] = useState(false);
  const [lastSync, setLastSync] = useState<string>("—");

  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [rounds, setRounds] = useState<RoundRecord[]>([]);
  const [checkpoints, setCheckpoints] = useState<Record<string, CheckpointInfo>>({});
  const [trends, setTrends] = useState<TrendsData | null>(null);
  const [slices, setSlices] = useState<SliceGroup[]>([]);
  const [regression, setRegression] = useState<RegressionPayload | null>(null);
  const [interventions, setInterventions] = useState<InterventionsPayload>({
    locked_paths: [],
    extra_rules: [],
    vetoed_rounds: {},
    mutable_paths: [],
  });
  const [adapters, setAdapters] = useState<AdapterSummary[]>([]);
  const [job, setJob] = useState<JobStatusPayload | null>(null);
  const [hosted, setHosted] = useState<HostedListPayload>({ adapter: "", active_release: null, releases: [] });
  const [feedback, setFeedback] = useState<FeedbackPayload>({ items: [], versions: [] });
  const [onboardOpen, setOnboardOpen] = useState(false);
  const [configOpen, setConfigOpen] = useState(false);
  const [runModalOpen, setRunModalOpen] = useState(false);
  const [logsModalOpen, setLogsModalOpen] = useState(false);
  const [copilotOpen, setCopilotOpen] = useState(true);
  const [toastMsg, setToastMsg] = useState<string | null>(null);

  const [decisionFilter, setDecisionFilter] = useState<string>("");
  const [drawerDetail, setDrawerDetail] = useState<RoundDetailPayload | null>(null);
  const [drawerLoading, setDrawerLoading] = useState(false);

  const searchInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("rsi-theme", theme);
  }, [theme]);

  useEffect(() => {
    if (!demoMode || !simRunning) return;
    const timer = window.setInterval(() => {
      setSimStageIdx((prev) => (prev + 1) % PIPELINE_STAGES.length);
    }, 2400);
    return () => window.clearInterval(timer);
  }, [demoMode, simRunning]);

  const loadAll = useCallback(async () => {
    if (demoMode) {
      setOverview(DEMO_OVERVIEW);
      setRounds(DEMO_ROUNDS);
      setCheckpoints({});
      setTrends(DEMO_TRENDS);
      setSlices(DEMO_SLICES);
      setRegression(DEMO_REGRESSION);
      setInterventions((prev) => (prev.mutable_paths.length > 0 ? prev : DEMO_INTERVENTIONS));
      setLastSync(new Date().toLocaleTimeString());
      return;
    }

    setRefreshing(true);
    try {
      const [ov, rd, tr, sl, reg, hitl, ads, jst, hst, fb] = await Promise.all([
        fetch("/api/overview").then((r) => {
          if (!r.ok) throw new Error("overview failed");
          return r.json();
        }),
        fetch("/api/rounds").then((r) => r.json()),
        fetch("/api/trends").then((r) => r.json()),
        fetch("/api/slices").then((r) => r.json()),
        fetch("/api/regression").then((r) => (r.ok ? r.json() : null)),
        fetch("/api/interventions").then((r) => (r.ok ? r.json() : null)),
        fetch("/api/adapters").then((r) => (r.ok ? r.json() : null)),
        fetch("/api/job/status").then((r) => (r.ok ? r.json() : null)),
        fetch("/api/hosted/releases").then((r) => (r.ok ? r.json() : null)),
        fetch("/api/feedback").then((r) => (r.ok ? r.json() : null)),
      ]);
      setOverview(ov);
      setRounds(rd.records || []);
      setCheckpoints(rd.checkpoints || {});
      setTrends(tr);
      setSlices(sl.groups || []);
      if (reg) setRegression(reg);
      if (hitl) setInterventions(hitl);
      if (ads?.adapters) setAdapters(ads.adapters);
      if (jst) setJob(jst);
      if (hst) setHosted(hst);
      if (fb) setFeedback(fb);
      setLastSync(new Date().toLocaleTimeString());
    } catch {
      setSseState("offline");
    } finally {
      setRefreshing(false);
    }
  }, [demoMode]);

  useEffect(() => {
    loadAll();
    if (demoMode) {
      setSseState("live");
      return;
    }
    const es = new EventSource("/api/stream");
    es.onopen = () => setSseState("live");
    es.onmessage = (evt) => {
      setSseState("live");
      try {
        const msg = JSON.parse(evt.data);
        if (Array.isArray(msg.job_logs_tail)) {
          setJob((prev) =>
            prev
              ? {
                  ...prev,
                  running: Boolean(msg.job_running),
                  logs: msg.job_logs_tail,
                }
              : prev
          );
        }
      } catch {
        // ignore malformed SSE chunk
      }
      loadAll();
    };
    es.onerror = () => setSseState("offline");
    return () => es.close();
  }, [demoMode, loadAll]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (e.key === "Escape") {
        setDrawerDetail(null);
        setDrawerLoading(false);
        return;
      }
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "1") setTab("overview");
      else if (e.key === "2") setTab("rounds");
      else if (e.key === "3") setTab("trends");
      else if (e.key === "4") setTab("slices");
      else if (e.key === "5") setTab("control");
      else if (e.key === "6") setTab("hosting");
      else if (e.key === "/") {
        e.preventDefault();
        setTab("rounds");
        setTimeout(() => searchInputRef.current?.focus(), 40);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const inspectRound = useCallback(
    async (roundId: string) => {
      if (demoMode) {
        const rec = DEMO_ROUNDS.find((r) => r.round === roundId);
        if (rec) setDrawerDetail(buildDemoRoundDetail(rec));
        return;
      }
      setDrawerLoading(true);
      try {
        const res = await fetch(`/api/rounds/${encodeURIComponent(roundId)}`).then((r) => r.json());
        setDrawerDetail(res);
      } finally {
        setDrawerLoading(false);
      }
    },
    [demoMode]
  );

  const handleJumpDecision = (decision: string) => {
    setDecisionFilter(decision);
    setTab("rounds");
  };

  const handleToggleLock = async (path: string, isLocked: boolean) => {
    if (demoMode) {
      setInterventions((prev) => ({
        ...prev,
        locked_paths: isLocked
          ? prev.locked_paths.filter((p) => p !== path)
          : [...prev.locked_paths, path],
      }));
      return;
    }
    const res = await fetch("/api/interventions/locks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, action: isLocked ? "unlock" : "lock" }),
    }).then((r) => r.json());
    setInterventions(res);
  };

  const handleAddRule = async (text: string) => {
    if (demoMode) {
      setInterventions((prev) => ({
        ...prev,
        extra_rules: [
          ...prev.extra_rules,
          { id: `rule-${String(prev.extra_rules.length + 1).padStart(3, "0")}`, text, created_at: new Date().toISOString() },
        ],
      }));
      return;
    }
    const res = await fetch("/api/interventions/rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    }).then((r) => r.json());
    setInterventions(res);
  };

  const handleDeleteRule = async (ruleId: string) => {
    if (demoMode) {
      setInterventions((prev) => ({
        ...prev,
        extra_rules: prev.extra_rules.filter((r) => r.id !== ruleId),
      }));
      return;
    }
    const res = await fetch(`/api/interventions/rules/${encodeURIComponent(ruleId)}`, {
      method: "DELETE",
    }).then((r) => r.json());
    setInterventions(res);
  };

  const handleVetoRound = async (roundId: string, reason: string) => {
    if (demoMode) {
      setInterventions((prev) => ({
        ...prev,
        vetoed_rounds: { ...prev.vetoed_rounds, [roundId]: { reason, created_at: new Date().toISOString() } },
      }));
      return;
    }
    const res = await fetch("/api/interventions/veto", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ round_id: roundId, reason }),
    }).then((r) => r.json());
    if (res.interventions) setInterventions(res.interventions);
    loadAll();
  };

  const notify = (msg: string) => {
    setToastMsg(msg);
    setTimeout(() => setToastMsg((prev) => (prev === msg ? null : prev)), 4000);
  };

  const handleSelectAdapter = async (path: string) => {
    const resp = await fetch("/api/adapters/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      notify(err.detail || "切换项目失败");
      return;
    }
    setDrawerDetail(null);
    await loadAll();
    notify("已切换评测项目");
  };

  const handleRunBaseline = async () => {
    const resp = await fetch("/api/job/baseline", { method: "POST" });
    const data = await resp.json();
    if (!resp.ok) {
      notify(data.detail || "启动基线失败");
      return;
    }
    setJob(data);
    notify("已启动基线评测");
  };

  const handleStartRun = async (opts: { rounds: number; algo: string; maxCostUsd: number }) => {
    const resp = await fetch("/api/job/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rounds: opts.rounds,
        algo: opts.algo,
        max_cost_usd: opts.maxCostUsd,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      notify(data.detail || "启动演进失败");
      return;
    }
    setJob(data);
    notify(`已启动演进（${opts.algo}，目标 ${opts.rounds} 轮）`);
  };

  const handleStopJob = async () => {
    const resp = await fetch("/api/job/stop", { method: "POST" });
    if (resp.ok) {
      setJob(await resp.json());
      notify("已发送停止信号，已完成轮次已安全落盘");
    }
  };

  const primary = overview?.primary_metric ?? "score";
  const hasNoData = !demoMode && overview && overview.total_rounds === 0 && rounds.length <= 1;

  const activeRound: CheckpointInfo | null | undefined = demoMode
    ? {
        round_id: "r-0011",
        stage: PIPELINE_STAGES[simStageIdx].key,
        status: "running",
        parent_ref: "r-0009",
        candidate_sha: "a91f3c2",
        updated_at: new Date().toISOString(),
      }
    : overview?.active_round;

  const latestRound = rounds.length > 0 ? rounds[rounds.length - 1] : null;

  return (
    <div className={`workspace-frame ${copilotOpen ? "has-agent-dock" : ""}`}>
      <div className="workspace-main">
        <div className="bench-shell">
      {/* Top Instrument Rail */}
      <header className="rail">
        <div className="rail-brand">
          <div className="brand-mark" aria-hidden="true" />
          <div>
            <div className="rail-title-group">
              <h1 className="rail-title">little-c-cat-rsi 演进观测台</h1>
              {!demoMode && adapters.length > 0 ? (
                <select
                  className="adapter-select mono"
                  value={adapters.find((a) => a.active)?.path ?? ""}
                  disabled={Boolean(job?.running)}
                  onChange={(e) => handleSelectAdapter(e.target.value)}
                  title="切换评测项目"
                >
                  {adapters.map((a) => (
                    <option key={a.path} value={a.path}>
                      {a.name} ({a.algo})
                    </option>
                  ))}
                </select>
              ) : (
                <span className="adapter-tag mono">{overview?.adapter ?? "连接中"}</span>
              )}
            </div>
            <div className="rail-meta">
              <span>主指标 <code style={{ color: "var(--ink-primary)" }}>{primary}</code></span>
              <span className="mono">最近同步 {lastSync}</span>
            </div>
          </div>
        </div>

        <div className="rail-controls">
          {job?.running ? (
            <button
              className="action-primary"
              style={{ padding: "6px 12px" }}
              onClick={() => setRunModalOpen(true)}
            >
              ● 运行中 · 管理
            </button>
          ) : (
            <button
              className="action-primary"
              style={{ padding: "6px 12px" }}
              onClick={() => setRunModalOpen(true)}
            >
              启动演进
            </button>
          )}

          <button className="ctrl-btn" onClick={() => setOnboardOpen(true)}>
            新建评测
          </button>

          <button className="ctrl-btn" onClick={() => setConfigOpen(true)}>
            Agent & 配置
          </button>

          <button
            className="ctrl-btn mono"
            onClick={() => setLogsModalOpen(true)}
            title="查看 SSE 实时运行日志"
          >
            日志{job?.logs?.length ? ` (${job.logs.length})` : ""}
          </button>

          <button
            className={`ctrl-btn ${demoMode ? "is-active" : ""}`}
            onClick={() => {
              setDrawerDetail(null);
              setDemoMode((v) => !v);
            }}
            title="切换演示数据集"
          >
            {demoMode ? "退出演示" : "演示"}
          </button>

          <button
            className="ctrl-btn"
            style={{ padding: "6px 8px" }}
            onClick={loadAll}
            title={`手动刷新（最近同步 ${lastSync}）`}
            aria-label="刷新"
          >
            <IconRefresh size={14} className={refreshing ? "spin" : ""} />
          </button>

          <button
            className="ctrl-btn"
            style={{ padding: "6px 8px" }}
            onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
            title={theme === "dark" ? "切换浅色主题" : "切换深色主题"}
            aria-label="切换主题"
          >
            {theme === "dark" ? <IconSun size={14} /> : <IconMoon size={14} />}
          </button>

          {!copilotOpen && (
            <button className="ctrl-btn is-active" onClick={() => setCopilotOpen(true)}>
              <IconSpark size={14} />
              Agent
            </button>
          )}
        </div>
      </header>

      {toastMsg && (
        <div className="directive-ok" style={{ marginTop: 12 }}>
          <span>{toastMsg}</span>
        </div>
      )}

      {/* Clean Single-Row Navigation Strip */}
      <div className="nav-strip">
        <nav className="nav-tabs" role="tablist">
          {TABS.map(({ key, label, Icon }) => (
            <button
              key={key}
              role="tab"
              aria-selected={tab === key}
              className={`nav-tab ${tab === key ? "is-active" : ""}`}
              onClick={() => setTab(key)}
            >
              <Icon size={14} />
              <span>{label}</span>
            </button>
          ))}
        </nav>

        <div style={{ display: "flex", alignItems: "center", gap: 8, paddingBottom: 4 }}>
          {demoMode ? (
            <span className="live-indicator is-demo" style={{ padding: "3px 9px", fontSize: 11.5 }}>
              演示数据
            </span>
          ) : (
            <span
              className={`live-indicator ${sseState === "live" ? "is-live" : ""}`}
              style={{ padding: "3px 9px", fontSize: 11.5 }}
            >
              <span className="live-dot" />
              {sseState === "live" ? "实时同步" : sseState === "connecting" ? "连接中" : "离线"}
            </span>
          )}
        </div>
      </div>

      {/* Live 1-line running banner on non-overview tabs */}
      {tab !== "overview" && job?.running && (
        <div className="inline-running-strip">
          <span className="mono">
            正在后台执行 <strong>{job.kind}</strong> (PID {job.pid})
            {activeRound?.stage ? ` · 当前阶段：${activeRound.stage}` : ""}
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            <button className="ctrl-btn" style={{ padding: "3px 8px", fontSize: 11.5 }} onClick={() => setLogsModalOpen(true)}>
              实时日志
            </button>
            <button
              className="ctrl-btn"
              style={{ padding: "3px 8px", fontSize: 11.5, borderColor: "var(--signal-fault)", color: "var(--signal-fault)" }}
              onClick={handleStopJob}
            >
              停止
            </button>
          </div>
        </div>
      )}

      {/* Compact Actionable Empty / Offline Strip */}
      {hasNoData && (
        <div
          className="panel"
          style={{
            padding: "12px 16px",
            marginBottom: 16,
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <div>
            <strong style={{ fontSize: 13.5 }}>当前项目尚无演进记录</strong>
            <span style={{ fontSize: 12.5, color: "var(--ink-secondary)", marginLeft: 10 }}>
              可立即启动首轮演进，或载入演示数据预览完整 6 屏仪表盘。
            </span>
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <button className="ctrl-btn" onClick={() => setRunModalOpen(true)}>
              启动演进 / 基线
            </button>
            <button className="action-primary" style={{ padding: "6px 12px" }} onClick={() => setDemoMode(true)}>
              <IconSpark size={13} />
              加载演示数据
            </button>
          </div>
        </div>
      )}

      {!overview && sseState === "offline" && !demoMode && (
        <div className="empty-well">
          <strong style={{ fontSize: 15 }}>无法连接本地服务</strong>
          <div style={{ fontSize: 13, color: "var(--ink-secondary)", maxWidth: "72ch" }}>
            请先运行 <code>uv run rsi serve --adapter examples/toy/log_parse</code> 启动后端接口，或先载入演示数据浏览界面。
          </div>
          <button className="action-primary" onClick={() => setDemoMode(true)}>
            <IconSpark size={14} />
            加载演示数据
          </button>
        </div>
      )}

      {/* Workspace Views */}
      {tab === "overview" && overview && (
        <>
          <EvolutionChronometer
            overview={overview}
            activeRound={activeRound}
            latestRound={latestRound}
            primaryMetric={primary}
            demoMode={demoMode}
            simRunning={simRunning}
            onToggleSim={() => setSimRunning((v) => !v)}
            onStepSim={() => setSimStageIdx((prev) => (prev + 1) % PIPELINE_STAGES.length)}
            onInspectRound={inspectRound}
          />
          <OverviewView
            overview={overview}
            rounds={rounds}
            primaryMetric={primary}
            onJumpDecision={handleJumpDecision}
            onInspectRound={inspectRound}
          />
        </>
      )}

      {tab === "rounds" && (
        <RoundsView
          rounds={rounds}
          checkpoints={checkpoints}
          primaryMetric={primary}
          championRound={overview?.champion_round ?? null}
          selectedRoundId={drawerDetail?.record.round ?? null}
          initialDecisionFilter={decisionFilter}
          searchInputRef={searchInputRef}
          onSelectRound={inspectRound}
          onClearExternalFilter={() => setDecisionFilter("")}
        />
      )}

      {tab === "trends" && trends && <TrendsView trends={trends} onSelectRound={inspectRound} />}

      {tab === "slices" && <SlicesView slices={slices} />}

      {tab === "control" && (
        <ControlView
          adapterName={overview?.adapter ?? "adapter"}
          demoMode={demoMode}
          regression={regression}
          interventions={interventions}
          onToggleLock={handleToggleLock}
          onAddRule={handleAddRule}
          onDeleteRule={handleDeleteRule}
        />
      )}

      {tab === "hosting" && (
        <HostingView
          adapterName={overview?.adapter ?? "adapter"}
          demoMode={demoMode}
          hosted={hosted}
          feedback={feedback}
          onRefresh={loadAll}
          onNotify={notify}
        />
      )}

      <RunModal
        open={runModalOpen}
        job={job}
        demoMode={demoMode}
        onClose={() => setRunModalOpen(false)}
        onRunBaseline={handleRunBaseline}
        onStartRun={handleStartRun}
        onStopJob={handleStopJob}
        onOpenConfig={() => setConfigOpen(true)}
        onOpenLogs={() => setLogsModalOpen(true)}
      />

      <LogsModal
        open={logsModalOpen}
        job={job}
        onClose={() => setLogsModalOpen(false)}
        onStopJob={handleStopJob}
      />

      <ConfigModal
        open={configOpen}
        demoMode={demoMode}
        onClose={() => setConfigOpen(false)}
        onSaved={(msg) => {
          notify(msg);
          if (!demoMode) loadAll();
        }}
      />

      <OnboardModal
        open={onboardOpen}
        demoMode={demoMode}
        onClose={() => setOnboardOpen(false)}
        onCreated={(summary) => {
          const name = String(summary.adapter_name ?? "new_adapter");
          const total = Number(summary.total_cases ?? 0);
          const dev = Number(summary.dev_count ?? 0);
          const ho = Number(summary.holdout_count ?? 0);
          notify(`已创建并切换到 ${name}（共 ${total} 条：dev ${dev} / holdout ${ho}）`);
          if (!demoMode) loadAll();
        }}
      />

      <RoundDrawer
        detail={drawerDetail}
        loading={drawerLoading}
        vetoedReason={
          drawerDetail?.record.round
            ? interventions.vetoed_rounds[drawerDetail.record.round]?.reason
            : undefined
        }
        onVetoRound={handleVetoRound}
        onClose={() => {
          setDrawerDetail(null);
          setDrawerLoading(false);
        }}
      />
        </div>
      </div>

      <CopilotDrawer
        open={copilotOpen}
        demoMode={demoMode}
        adapterName={overview?.adapter}
        championRound={overview?.champion_round}
        jobRunning={Boolean(job?.running)}
        onClose={() => setCopilotOpen(false)}
        onExecuted={(msg) => {
          notify(msg);
          loadAll();
        }}
      />
    </div>
  );
}
