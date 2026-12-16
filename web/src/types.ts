export type TabKey = "overview" | "rounds" | "trends" | "slices";
export type ThemeMode = "dark" | "light";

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
}

export interface SliceGroup {
  group: string;
  score: number;
  count: number;
  failed_cases: number;
}
