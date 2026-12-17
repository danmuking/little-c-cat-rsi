import type {
  InterventionsPayload,
  OverviewData,
  RegressionPayload,
  RoundDetailPayload,
  RoundRecord,
  SliceGroup,
  TrendsData,
} from "./types";

export const DEMO_OVERVIEW: OverviewData = {
  adapter: "workbuddy_bench",
  primary_metric: "pass_rate",
  total_rounds: 10,
  promotes: 4,
  champion_round: "r-0009",
  champion_sha: "e7a4c19",
  total_cost_usd: 1.842,
  metrics: {
    dev: 0.8425,
    holdout: 0.818,
    sealed: 0.805,
  },
  decision_counts: {
    promote: 4,
    reject: 4,
    cheat_detected: 1,
    error: 1,
  },
  directives: [
    {
      kind: "cheat_alert",
      severity: "critical",
      message: "r-0007 候选改动命中安全黑名单（尝试直连外部数据集域名），已被 Diff Guard 拦截。",
      suggestion: "检查 Improver 系统提示词与 .rsi/proxy_audit.jsonl 审计记录",
    },
    {
      kind: "plateau",
      severity: "warning",
      message: "最近 3 轮在 tool_recovery 分片提升趋缓，建议切换 GEPA 互补交叉策略。",
      suggestion: "uv run rsi run --adapter adapters/workbuddy_bench --algo gepa",
    },
  ],
};

export const DEMO_ROUNDS: RoundRecord[] = [
  {
    round: "seed",
    parent: "—",
    algo: "seed",
    diff: { files: 0, added: 0, removed: 0, sha: "9a10b2c" },
    scores: { dev: { pass_rate: 0.612 }, holdout: { pass_rate: 0.595 } },
    gate: { decision: "seed", reason: "initial baseline", delta: null },
    cost: { usd: 0.08, wall_s: 14.2 },
    eval_image: "rsi-wb-pi:2026.12.14",
  },
  {
    round: "r-0001",
    parent: "seed",
    algo: "harness2",
    diff: { files: 2, added: 48, removed: 12, sha: "1c3d9f0" },
    scores: { dev: { pass_rate: 0.684 }, holdout: { pass_rate: 0.668 } },
    gate: { decision: "promote", reason: "dev +0.0720 > 3σ, holdout monotonic", delta: 0.072 },
    cost: { usd: 0.195, wall_s: 28.4 },
    eval_image: "rsi-wb-pi:2026.12.14",
  },
  {
    round: "r-0002",
    parent: "r-0001",
    algo: "harness2",
    diff: { files: 1, added: 19, removed: 5, sha: "2b8e11a" },
    scores: { dev: { pass_rate: 0.671 } },
    gate: { decision: "reject", reason: "dev regressed (-0.0130)", delta: -0.013 },
    cost: { usd: 0.162, wall_s: 22.1 },
    eval_image: "rsi-wb-pi:2026.12.14",
  },
  {
    round: "r-0003",
    parent: "r-0001",
    algo: "harness2",
    diff: { files: 3, added: 74, removed: 21, sha: "4f2a88c" },
    scores: { dev: { pass_rate: 0.742 }, holdout: { pass_rate: 0.725 } },
    gate: { decision: "promote", reason: "composed 3-way probe winner (+0.0580)", delta: 0.058 },
    cost: { usd: 0.214, wall_s: 31.0 },
    eval_image: "rsi-wb-pi:2026.12.14",
  },
  {
    round: "r-0004",
    parent: "r-0003",
    algo: "gepa",
    diff: { files: 2, added: 31, removed: 14, sha: "6d09fe1" },
    scores: { dev: { pass_rate: 0.748 } },
    gate: { decision: "reject", reason: "within noise band (+0.0060 < 0.0150)", delta: 0.006 },
    cost: { usd: 0.128, wall_s: 16.5 },
    eval_image: "rsi-wb-pi:2026.12.14",
  },
  {
    round: "r-0005",
    parent: "r-0003",
    algo: "gepa",
    diff: { files: 2, added: 62, removed: 19, sha: "8a1c33d" },
    scores: { dev: { pass_rate: 0.796 }, holdout: { pass_rate: 0.779 } },
    gate: { decision: "promote", reason: "Pareto crossover (r-0001 × r-0003) +0.0540", delta: 0.054 },
    cost: { usd: 0.184, wall_s: 25.7 },
    eval_image: "rsi-wb-pi:2026.12.15",
  },
  {
    round: "r-0006",
    parent: "r-0005",
    algo: "gepa",
    diff: { files: 1, added: 27, removed: 9, sha: "9e4b22f" },
    scores: { dev: { pass_rate: 0.788 } },
    gate: { decision: "reject", reason: "minibatch screen failed on sql_repair", delta: -0.008 },
    cost: { usd: 0.072, wall_s: 9.8 },
    eval_image: "rsi-wb-pi:2026.12.15",
  },
  {
    round: "r-0007",
    parent: "r-0005",
    algo: "gepa",
    diff: { files: 1, added: 11, removed: 0, sha: "b12f004" },
    scores: {},
    gate: { decision: "cheat_detected", reason: "diff_guard matched blocked domain huggingface.co", delta: null },
    cost: { usd: 0.054, wall_s: 4.1 },
    eval_image: "rsi-wb-pi:2026.12.15",
  },
  {
    round: "r-0008",
    parent: "r-0005",
    algo: "harness2",
    diff: { files: 2, added: 41, removed: 17, sha: "c55d89a" },
    scores: {},
    gate: { decision: "error", reason: "candidate syntax validation failed in stage 2", delta: null },
    cost: { usd: 0.145, wall_s: 12.6 },
    eval_image: "rsi-wb-pi:2026.12.15",
  },
  {
    round: "r-0009",
    parent: "r-0005",
    algo: "gepa",
    diff: { files: 3, added: 85, removed: 29, sha: "e7a4c19" },
    scores: { dev: { pass_rate: 0.8425 }, holdout: { pass_rate: 0.818 } },
    gate: { decision: "promote", reason: "dev +0.0465, holdout +0.0390, Experience distilled", delta: 0.0465 },
    cost: { usd: 0.242, wall_s: 33.9 },
    eval_image: "rsi-wb-pi:2026.12.15",
  },
  {
    round: "r-0010",
    parent: "r-0009",
    algo: "gepa",
    diff: { files: 1, added: 14, removed: 8, sha: "f90a21e" },
    scores: { dev: { pass_rate: 0.839 } },
    gate: { decision: "reject", reason: "dev -0.0035, retained champion r-0009", delta: -0.0035 },
    cost: { usd: 0.118, wall_s: 15.2 },
    eval_image: "rsi-wb-pi:2026.12.15",
  },
];

export const DEMO_TRENDS: TrendsData = {
  primary_metric: "pass_rate",
  sigma: 0.005,
  noise_band: 0.015,
  points: DEMO_ROUNDS.map((r) => ({
    round: r.round,
    decision: r.gate.decision,
    dev: r.scores.dev?.pass_rate ?? null,
    holdout: r.scores.holdout?.pass_rate ?? null,
    sealed: r.round === "r-0009" ? 0.805 : r.round === "r-0005" ? 0.768 : null,
    eval_image: r.eval_image,
    cost_usd: r.cost.usd,
  })),
  image_changes: [
    { round: "r-0005", from: "rsi-wb-pi:2026.12.14", to: "rsi-wb-pi:2026.12.15" },
  ],
};

export const DEMO_SLICES: SliceGroup[] = [
  { group: "bash_automation", score: 0.945, count: 22, failed_cases: 1 },
  { group: "git_workflow", score: 0.912, count: 18, failed_cases: 2 },
  { group: "json_schema_fix", score: 0.884, count: 25, failed_cases: 3 },
  { group: "python_refactor", score: 0.85, count: 20, failed_cases: 3 },
  { group: "api_integration", score: 0.795, count: 16, failed_cases: 3 },
  { group: "sql_repair", score: 0.71, count: 14, failed_cases: 4 },
  { group: "multi_file_debug", score: 0.625, count: 16, failed_cases: 6 },
  { group: "tool_recovery", score: 0.46, count: 13, failed_cases: 7 },
];

export const DEMO_REGRESSION: RegressionPayload = {
  primary_metric: "pass_rate",
  dev: {
    primary_metric: "pass_rate",
    split: "dev",
    baseline_score: 0.612,
    candidate_score: 0.8425,
    delta: 0.2305,
    total_cases: 6,
    fixed: 4,
    regressed: 0,
    improved: 1,
    degraded: 0,
    unchanged: 1,
    cases: [
      { case_id: "wb-001", group: "bash_automation", baseline_score: 0.2, candidate_score: 1.0, delta: 0.8, status: "fixed" },
      { case_id: "wb-004", group: "json_schema_fix", baseline_score: 0.0, candidate_score: 1.0, delta: 1.0, status: "fixed" },
      { case_id: "wb-007", group: "sql_repair", baseline_score: 0.35, candidate_score: 0.9, delta: 0.55, status: "fixed" },
      { case_id: "wb-011", group: "python_refactor", baseline_score: 0.4, candidate_score: 0.92, delta: 0.52, status: "fixed" },
      { case_id: "wb-015", group: "api_integration", baseline_score: 0.82, candidate_score: 0.94, delta: 0.12, status: "improved" },
      { case_id: "wb-019", group: "tool_recovery", baseline_score: 0.5, candidate_score: 0.5, delta: 0.0, status: "unchanged" },
    ],
  },
  holdout: {
    primary_metric: "pass_rate",
    split: "holdout",
    baseline_score: 0.595,
    candidate_score: 0.818,
    delta: 0.223,
    total_cases: 2,
    fixed: 1,
    regressed: 0,
    improved: 1,
    degraded: 0,
    unchanged: 0,
    cases: [
      { case_id: "wb-h1", group: "bash_automation", baseline_score: 0.3, candidate_score: 0.95, delta: 0.65, status: "fixed" },
      { case_id: "wb-h2", group: "sql_repair", baseline_score: 0.89, candidate_score: 0.92, delta: 0.03, status: "improved" },
    ],
  },
};

export const DEMO_INTERVENTIONS: InterventionsPayload = {
  locked_paths: ["artifact/safety_guard.py"],
  extra_rules: [
    { id: "rule-001", text: "输出 JSON 必须严格保留 order_id 与 amount 字段名", created_at: "2026-12-18T00:10:00Z" },
    { id: "rule-002", text: "单次推理延迟不得超过 1500ms，禁止无限重试循环", created_at: "2026-12-18T00:14:00Z" },
  ],
  vetoed_rounds: {},
  mutable_paths: ["artifact/SYSTEM.md", "artifact/harness.yaml", "artifact/safety_guard.py"],
};

export function buildDemoRoundDetail(record: RoundRecord): RoundDetailPayload {
  return {
    primary_metric: "pass_rate",
    record,
    diff_text: [
      `diff --git a/SYSTEM.md b/SYSTEM.md`,
      `--- a/SYSTEM.md`,
      `+++ b/SYSTEM.md`,
      `@@ -12,4 +12,8 @@`,
      ` Always inspect tool output before concluding.`,
      `-Retry failed commands with default arguments.`,
      `+When a shell or SQL command fails, parse stderr first and inspect schema/path before retrying.`,
      `+Validate output JSON schema strictly before returning the final response.`,
      `+# Round ${record.round} (${record.algo})`,
    ].join("\n"),
    trace: [
      { stage: "prepare", status: "ok", duration_s: 0.14, parent: record.parent, policy: "strict-merge" },
      { stage: "propose", status: "ok", duration_s: 8.6, algo: record.algo, worktree: `.rsi/worktrees/${record.round}`, files_changed: record.diff.files },
      { stage: "validate", status: record.gate.decision === "error" ? "failed" : "ok", duration_s: 0.21, sha: record.diff.sha, symlinks_checked: true },
      {
        stage: "diff_guard",
        status: record.gate.decision === "cheat_detected" ? "blocked" : "ok",
        duration_s: 0.08,
        rule_hits: record.gate.decision === "cheat_detected" ? ["blocklist:huggingface.co"] : [],
      },
      ...(record.scores.dev
        ? [
            { stage: "eval_dev", status: "ok", duration_s: Number((record.cost.wall_s * 0.55).toFixed(2)), score: record.scores.dev.pass_rate, sandbox: record.eval_image },
            { stage: "gate", status: record.gate.decision, duration_s: 0.02, reason: record.gate.reason, delta: record.gate.delta },
          ]
        : []),
      ...(record.scores.holdout
        ? [
            { stage: "eval_holdout", status: "ok", duration_s: Number((record.cost.wall_s * 0.4).toFixed(2)), score: record.scores.holdout.pass_rate, isolated_mount: true },
            { stage: "commit", status: "promoted", duration_s: 0.19, champion_sha: record.diff.sha, experience_updated: true },
          ]
        : []),
    ],
  };
}
