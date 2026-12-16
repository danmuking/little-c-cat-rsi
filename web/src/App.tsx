import React, { useCallback, useEffect, useRef, useState } from "react";
import { LiveReactor } from "./components/LiveReactor";
import { MetricHero } from "./components/MetricHero";
import { OverviewView } from "./components/OverviewView";
import { RoundDrawer } from "./components/RoundDrawer";
import { RoundsView } from "./components/RoundsView";
import { SlicesView } from "./components/SlicesView";
import { TrendsView } from "./components/TrendsView";
import {
  buildDemoRoundDetail,
  DEMO_OVERVIEW,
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
  IconSpark,
  IconSun,
  IconTrend,
} from "./icons";
import {
  PIPELINE_STAGES,
  type CheckpointInfo,
  type OverviewData,
  type RoundDetailPayload,
  type RoundRecord,
  type SliceGroup,
  type TabKey,
  type ThemeMode,
  type TrendsData,
} from "./types";

const TABS: { key: TabKey; label: string; shortcut: string; Icon: React.FC<{ size?: number }> }[] = [
  { key: "overview", label: "运转总览", shortcut: "1", Icon: IconActivity },
  { key: "rounds", label: "轮次账本", shortcut: "2", Icon: IconLayers },
  { key: "trends", label: "演化趋势", shortcut: "3", Icon: IconTrend },
  { key: "slices", label: "能力切片", shortcut: "4", Icon: IconGrid },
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

  const [decisionFilter, setDecisionFilter] = useState<string>("");
  const [drawerDetail, setDrawerDetail] = useState<RoundDetailPayload | null>(null);
  const [drawerLoading, setDrawerLoading] = useState(false);

  const searchInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("rsi-theme", theme);
  }, [theme]);

  // Smooth stage ticker in Demo Mode so user can watch live stage transitions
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
      setLastSync(new Date().toLocaleTimeString());
      return;
    }

    setRefreshing(true);
    try {
      const [ov, rd, tr, sl] = await Promise.all([
        fetch("/api/overview").then((r) => {
          if (!r.ok) throw new Error("overview failed");
          return r.json();
        }),
        fetch("/api/rounds").then((r) => r.json()),
        fetch("/api/trends").then((r) => r.json()),
        fetch("/api/slices").then((r) => r.json()),
      ]);
      setOverview(ov);
      setRounds(rd.records || []);
      setCheckpoints(rd.checkpoints || {});
      setTrends(tr);
      setSlices(sl.groups || []);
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
    es.onmessage = () => {
      setSseState("live");
      loadAll();
    };
    es.onerror = () => setSseState("offline");
    return () => es.close();
  }, [demoMode, loadAll]);

  // Keyboard shortcuts: 1-4 switch tabs, / search, Esc close drawer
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
    <div className="app-bg">
      {/* Ambient Drifting Energy Orbs */}
      <div className="ambient-orb orb-1" aria-hidden="true" />
      <div className="ambient-orb orb-2" aria-hidden="true" />
      <div className="scanline-overlay" aria-hidden="true" />

      <div className="shell">
        {/* Top Telemetry Bar */}
        <header className="topbar hud-cut">
          <div className="brand">
            <div className="brand-hex" aria-hidden="true">
              <IconActivity size={18} />
            </div>
            <div>
              <div className="brand-title">
                <h1>RSI Observatory</h1>
                <span className="adapter-pill mono">{overview?.adapter ?? "connecting..."}</span>
              </div>
              <div className="brand-sub">
                <span>
                  主指标 <code style={{ color: "var(--ink)" }}>{primary}</code>
                </span>
                <span>·</span>
                <span className="mono">同步 {lastSync}</span>
              </div>
            </div>
          </div>

          <div className="topbar-actions">
            {demoMode ? (
              <span className="status-chip demo mono">
                <IconSpark size={13} />
                DEMO TELEMETRY
              </span>
            ) : (
              <span className={`status-chip mono ${sseState === "live" ? "live" : ""}`}>
                <span className="pulse-dot" />
                {sseState === "live" ? "LIVE · SSE" : sseState === "connecting" ? "CONNECTING" : "API OFFLINE"}
              </span>
            )}

            <button
              className={`icon-btn ${demoMode ? "active" : ""}`}
              onClick={() => {
                setDrawerDetail(null);
                setDemoMode((v) => !v);
              }}
              title="切换演示数据预览"
            >
              <IconSpark size={14} />
              {demoMode ? "退出演示" : "演示模式"}
            </button>

            <button className="icon-btn" onClick={loadAll} title="手动刷新数据">
              <IconRefresh size={14} className={refreshing ? "spin" : ""} />
              刷新
            </button>

            <button
              className="icon-btn"
              onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
              title="切换深色 / 浅色主题"
            >
              {theme === "dark" ? <IconSun size={14} /> : <IconMoon size={14} />}
              {theme === "dark" ? "浅色" : "深色"}
            </button>
          </div>
        </header>

        {/* Live Orbital Round Execution Reactor */}
        <LiveReactor
          activeRound={activeRound}
          latestRound={latestRound}
          primaryMetric={primary}
          demoMode={demoMode}
          simRunning={simRunning}
          onToggleSim={() => setSimRunning((v) => !v)}
          onInspectRound={inspectRound}
        />

        {/* Hero 3-Metric Orbital Dial Strip */}
        <MetricHero overview={overview} />

        {/* Navigation Tabs */}
        <div className="nav-bar">
          <nav className="tabs" role="tablist">
            {TABS.map(({ key, label, shortcut, Icon }) => (
              <button
                key={key}
                role="tab"
                aria-selected={tab === key}
                className={`tab ${tab === key ? "active" : ""}`}
                onClick={() => setTab(key)}
              >
                <Icon size={15} />
                <span>{label}</span>
                <span className="kbd mono">{shortcut}</span>
              </button>
            ))}
          </nav>

          <div style={{ fontSize: 12, color: "var(--ink-muted)" }} className="mono">
            快捷键: <span className="kbd">1-4</span> 切屏 · <span className="kbd">/</span> 搜索 ·{" "}
            <span className="kbd">Esc</span> 关闭抽屉
          </div>
        </div>

        {/* Empty State Banner */}
        {hasNoData && (
          <div className="empty-box" style={{ marginBottom: 16 }}>
            <div style={{ fontSize: 15, fontWeight: 600 }}>当前 Adapter 尚未产生演进轮次</div>
            <div style={{ fontSize: 13, color: "var(--ink-dim)", maxWidth: 520 }}>
              运行 <code>uv run rsi run --adapter &lt;dir&gt; --rounds 5</code> 后看板会通过 SSE 实时点亮 8 阶段推进器，或先加载演示数据体验完整特效。
            </div>
            <button className="primary-btn" onClick={() => setDemoMode(true)}>
              <IconSpark size={15} />
              加载演示遥测数据
            </button>
          </div>
        )}

        {/* Offline API Fallback */}
        {!overview && sseState === "offline" && !demoMode && (
          <div className="empty-box">
            <div style={{ fontSize: 15, fontWeight: 600 }}>未连接到本地只读 API（/api/overview）</div>
            <div style={{ fontSize: 13, color: "var(--ink-dim)" }}>
              请先运行 <code>uv run rsi serve --adapter examples/toy/log_parse</code>，或点击下方按钮预览演示界面。
            </div>
            <button className="primary-btn" onClick={() => setDemoMode(true)}>
              <IconSpark size={15} />
              进入演示模式
            </button>
          </div>
        )}

        {/* Main Screen Views */}
        {tab === "overview" && overview && (
          <OverviewView
            overview={overview}
            rounds={rounds}
            primaryMetric={primary}
            onJumpDecision={handleJumpDecision}
            onInspectRound={inspectRound}
          />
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

        {/* Slide-over Round Inspector Drawer */}
        <RoundDrawer
          detail={drawerDetail}
          loading={drawerLoading}
          onClose={() => {
            setDrawerDetail(null);
            setDrawerLoading(false);
          }}
        />
      </div>
    </div>
  );
}
