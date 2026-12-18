export type TabKey = "overview" | "rounds" | "trends" | "slices" | "control" | "hosting";
export type ThemeMode = "dark" | "light";

export interface CheckpointInfo {
  round_id: string;
  stage: string;
  status: string;
  parent_ref: string;
  candidate_sha: string | null;
  updated_at: string;
}

export interface Directive {
  kind: string;
  severity: "info" | "warning" | "critical" | string;
  message: string;
  suggestion: string;
}

export interface OverviewData {
  adapter: string;
  primary_metric: string;
  total_rounds: number;
  promotes: number;
  champion_round: string | null;
  champion_sha: string;
  total_cost_usd: number;
  metrics: {
    dev: number | null;
    holdout: number | null;
    sealed: number | null;
  };
  decision_counts: Record<string, number>;
  directives: Directive[];
  active_round?: CheckpointInfo | null;
}

export interface RoundRecord {
  round: string;
  parent: string;
  algo: string;
  diff: {
    files: number;
    added: number;
    removed: number;
    sha: string;
  };
  scores: Record<string, Record<string, number>>;
  gate: {
    decision: string;
    reason: string;
    delta: number | null;
  };
  cost: {
    usd: number | null;
    wall_s: number;
  };
  eval_image: string;
  sealed?: Record<string, unknown> | null;
}

export interface RoundDetailPayload {
  primary_metric: string;
  record: RoundRecord;
  trace: Record<string, unknown>[];
  diff_text?: string;
}

export interface CaseDiffItem {
  case_id: string;
  group: string;
  baseline_score: number;
  candidate_score: number;
  delta: number;
  status: "fixed" | "regressed" | "improved" | "degraded" | "unchanged" | string;
}

export interface RegressionSplitReport {
  primary_metric: string;
  split: string;
  baseline_score: number;
  candidate_score: number;
  delta: number;
  total_cases: number;
  fixed: number;
  regressed: number;
  improved: number;
  degraded: number;
  unchanged: number;
  cases: CaseDiffItem[];
}

export interface RegressionPayload {
  primary_metric: string;
  dev: RegressionSplitReport | null;
  holdout: RegressionSplitReport | null;
}

export interface InterventionsPayload {
  locked_paths: string[];
  extra_rules: { id: string; text: string; created_at: string }[];
  vetoed_rounds: Record<string, { reason: string; created_at: string }>;
  mutable_paths: string[];
}

export interface AdapterSummary {
  name: string;
  path: string;
  algo: string;
  primary_metric: string;
  active: boolean;
}

export interface JobStatusPayload {
  running: boolean;
  kind: string | null;
  adapter: string | null;
  pid: number | null;
  started_at: string | null;
  finished_at: string | null;
  exit_code: number | null;
  logs: string[];
  config?: {
    algo: string;
    rounds: number;
    max_cost_usd: number;
  };
}

export interface ExportPreviewPayload {
  round_id: string;
  sha: string;
  pr_description: string;
  patch: string;
  manifest: Record<string, unknown>;
  regression_markdown: string | null;
}

export interface HostedRelease {
  release_id: string;
  adapter: string;
  round_id: string;
  sha: string;
  active: boolean;
  published_at: string;
  note?: string;
}

export interface HostedListPayload {
  adapter: string;
  active_release: string | null;
  releases: HostedRelease[];
}

export interface FeedbackItem {
  feedback_id: string;
  group: string;
  input: unknown;
  gold: unknown;
  actual_output?: unknown;
  reason?: string;
  source: string;
  status: string;
  created_at: string;
}

export interface FeedbackPayload {
  items: FeedbackItem[];
  versions: { version: string; merged_count: number; dev_added: number; holdout_added: number; after_round: string }[];
}

export interface CopilotAction {
  tool_name: string;
  arguments: Record<string, unknown>;
  label: string;
  summary: string;
}

export interface CopilotReply {
  reply: string;
  tool_traces: { tool: string; summary: string }[];
  proposed_actions: CopilotAction[];
}

export interface TrendPoint {
  round: string;
  decision: string;
  dev: number | null;
  holdout: number | null;
  sealed: number | null;
  eval_image: string;
  cost_usd?: number | null;
}

export interface TrendsData {
  primary_metric: string;
  sigma: number;
  noise_band: number;
  points: TrendPoint[];
  image_changes: { round: string; from?: string; to: string }[];
  dataset_versions?: {
    version: string;
    merged_count: number;
    dev_added: number;
    holdout_added: number;
    after_round: string;
  }[];
}

export interface SliceGroup {
  group: string;
  score: number;
  count: number;
  failed_cases: number;
}

export const PIPELINE_STAGES = [
  { key: "select", short: "SELECT", label: "选父准备", env: "WSL 主控" },
  { key: "improve", short: "PROPOSE", label: "AI 改写", env: "Worktree" },
  { key: "validate", short: "GUARD", label: "校验防作弊", env: "Diff Guard" },
  { key: "build", short: "BUILD", label: "构建打包", env: "WSL 主控" },
  { key: "evaluate_dev", short: "DEV", label: "Dev 评测", env: "隔离沙箱" },
  { key: "gate", short: "GATE", label: "数值门禁", env: "AST Gate" },
  { key: "evaluate_holdout", short: "HOLDOUT", label: "盲测验收", env: "隔离沙箱" },
  { key: "record_promote", short: "PROMOTE", label: "落盘晋级", env: "Git + DB" },
] as const;

export type StageState = "done" | "active" | "pending" | "skipped" | "blocked";

export function normalizeStageIndex(stage: string): number {
  const s = stage.toLowerCase();
  if (s === "compose") return 2;
  const idx = PIPELINE_STAGES.findIndex((st) => st.key === s);
  return idx >= 0 ? idx : 0;
}

export function deriveRoundStages(
  record: RoundRecord | null,
  checkpoint?: CheckpointInfo | null,
  primaryMetric = "score"
): StageState[] {
  // Active in-flight round from SQLite checkpoint
  if (checkpoint && checkpoint.status !== "done") {
    const activeIdx = normalizeStageIndex(checkpoint.stage);
    return PIPELINE_STAGES.map((_, i) => {
      if (i < activeIdx) return "done";
      if (i === activeIdx) return "active";
      return "pending";
    });
  }

  if (!record) {
    return PIPELINE_STAGES.map(() => "pending");
  }

  const dec = record.gate.decision;
  const hasDev = record.scores?.dev?.[primaryMetric] != null;
  const hasHo = record.scores?.holdout?.[primaryMetric] != null;

  if (dec === "seed") {
    return ["done", "skipped", "skipped", "skipped", "done", "skipped", hasHo ? "done" : "skipped", "done"];
  }
  if (dec === "cheat_detected") {
    return ["done", "done", "blocked", "skipped", "skipped", "skipped", "skipped", "done"];
  }
  if (dec === "error") {
    return hasDev
      ? ["done", "done", "done", "done", "blocked", "skipped", "skipped", "done"]
      : ["done", "done", "blocked", "skipped", "skipped", "skipped", "skipped", "done"];
  }
  if (dec === "reject") {
    return ["done", "done", "done", "done", hasDev ? "done" : "skipped", "blocked", "skipped", "done"];
  }
  // promote
  return ["done", "done", "done", "done", "done", "done", hasHo ? "done" : "skipped", "done"];
}
