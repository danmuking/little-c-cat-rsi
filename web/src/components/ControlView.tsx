import React, { useState } from "react";
import { IconCopy, IconShield } from "../icons";
import type { ExportPreviewPayload, InterventionsPayload, RegressionPayload } from "../types";

interface Props {
  adapterName: string;
  demoMode: boolean;
  regression: RegressionPayload | null;
  interventions: InterventionsPayload;
  onToggleLock: (path: string, locked: boolean) => void;
  onAddRule: (text: string) => void;
  onDeleteRule: (ruleId: string) => void;
}

export const ControlView: React.FC<Props> = ({
  adapterName,
  demoMode,
  regression,
  interventions,
  onToggleLock,
  onAddRule,
  onDeleteRule,
}) => {
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [ruleDraft, setRuleDraft] = useState("");
  const [prPreview, setPrPreview] = useState<ExportPreviewPayload | null>(null);
  const [copiedPr, setCopiedPr] = useState(false);
  const [exportErr, setExportErr] = useState<string | null>(null);

  const dev = regression?.dev ?? null;
  const ho = regression?.holdout ?? null;

  const cases = (dev?.cases ?? []).filter((c) => statusFilter === "all" || c.status === statusFilter);

  const handlePreviewPr = async () => {
    setExportErr(null);
    if (demoMode) {
      setPrPreview({
        round_id: "r-0009",
        sha: "e7a4c19",
        pr_description: `# RSI Rollout: \`${adapterName}\` (r-0009 @ \`e7a4c19\`)\n\n- Dev Score: \`0.8425\` (+0.2305)\n- Holdout Score: \`0.8180\` (VERIFIED)\n- Fixed Cases: \`4\` | Regressed Cases: \`0\`\n`,
        patch: "",
        manifest: {},
        regression_markdown: null,
      });
      return;
    }
    try {
      const r = await fetch("/api/export/preview");
      const data = await r.json();
      if (!r.ok) {
        setExportErr(data.detail || "尚无可导出的冠军版本");
        return;
      }
      setPrPreview(data);
    } catch (err) {
      setExportErr(String(err));
    }
  };

  const handleDownloadZip = () => {
    if (demoMode) {
      handlePreviewPr();
      return;
    }
    window.location.href = "/api/export/download";
  };

  const handleAddRule = (e: React.FormEvent) => {
    e.preventDefault();
    if (!ruleDraft.trim()) return;
    onAddRule(ruleDraft.trim());
    setRuleDraft("");
  };

  return (
    <div className="asymmetric-grid">
      {/* Left: Case-Level Regression Diff & Deliverable Export */}
      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 className="panel-title">Case 级回归对比（冠军 vs 基线）</h2>
            <div className="panel-note" style={{ marginTop: 2 }}>
              逐条核对修好了哪些 Badcase、有没有把原本通过的样本改坏
            </div>
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button className="ctrl-btn" onClick={handlePreviewPr}>
              预览 PR 描述
            </button>
            <button className="action-primary" onClick={handleDownloadZip}>
              下载交付包 (ZIP)
            </button>
          </div>
        </div>

        {exportErr && (
          <div className="directive-row critical" style={{ marginBottom: 12 }}>
            <div style={{ fontSize: 12.5 }}>{exportErr}</div>
          </div>
        )}

        {prPreview && (
          <div style={{ marginBottom: 16 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <span className="cell-label">PR 描述预览（{prPreview.round_id} @ {prPreview.sha}）</span>
              <div style={{ display: "flex", gap: 6 }}>
                <button
                  className="ctrl-btn"
                  style={{ fontSize: 11.5 }}
                  onClick={() => {
                    navigator.clipboard?.writeText(prPreview.pr_description).catch(() => {});
                    setCopiedPr(true);
                    setTimeout(() => setCopiedPr(false), 1400);
                  }}
                >
                  <IconCopy size={12} />
                  {copiedPr ? "已复制 PR" : "复制 PR"}
                </button>
                <button className="ctrl-btn" style={{ fontSize: 11.5 }} onClick={() => setPrPreview(null)}>
                  收起
                </button>
              </div>
            </div>
            <pre className="json-well mono" style={{ maxHeight: 200 }}>
              {prPreview.pr_description}
            </pre>
          </div>
        )}

        {!dev ? (
          <div style={{ color: "var(--ink-muted)", fontSize: 13, padding: "12px 0" }}>
            尚未生成基线与冠军分片对比数据，完成至少一轮演进后自动展示 Case 级回归表。
          </div>
        ) : (
          <>
            <div className="telemetry-strip" style={{ marginBottom: 14 }}>
              <div className="telemetry-cell">
                <span className="cell-label">修复 Badcase</span>
                <span className="cell-value mono" style={{ color: "var(--signal-active)" }}>
                  +{dev.fixed}
                </span>
                <div className="cell-sub">原错现对</div>
              </div>
              <div className="telemetry-cell">
                <span className="cell-label">回归破坏</span>
                <span
                  className="cell-value mono"
                  style={{ color: dev.regressed > 0 ? "var(--signal-fault)" : "var(--signal-active)" }}
                >
                  {dev.regressed}
                </span>
                <div className="cell-sub">原对现错</div>
              </div>
              <div className="telemetry-cell">
                <span className="cell-label">Dev 净提升</span>
                <span className="cell-value mono" style={{ color: "var(--signal-active)" }}>
                  {dev.delta >= 0 ? "+" : ""}
                  {dev.delta.toFixed(4)}
                </span>
                <div className="cell-sub mono">
                  {dev.baseline_score.toFixed(3)} → {dev.candidate_score.toFixed(3)}
                </div>
              </div>
              <div className="telemetry-cell">
                <span className="cell-label">Holdout 复检</span>
                <span className="cell-value mono" style={{ color: "var(--signal-holdout)" }}>
                  {ho ? `${ho.delta >= 0 ? "+" : ""}${ho.delta.toFixed(4)}` : "—"}
                </span>
                <div className="cell-sub mono">
                  {ho ? `修复 ${ho.fixed} / 回归 ${ho.regressed}` : "待触发"}
                </div>
              </div>
            </div>

            <div className="filter-row" style={{ marginBottom: 12 }}>
              {["all", "fixed", "regressed", "improved", "degraded", "unchanged"].map((st) => (
                <button
                  key={st}
                  className={`filter-chip mono ${statusFilter === st ? "is-active" : ""}`}
                  onClick={() => setStatusFilter(st)}
                >
                  {st === "all" ? "全部样本" : st}
                </button>
              ))}
            </div>

            <div className="table-frame">
              <table>
                <thead>
                  <tr>
                    <th>Case ID</th>
                    <th>分组</th>
                    <th className="num">基线</th>
                    <th className="num">当前冠军</th>
                    <th className="num">变化</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {cases.length === 0 ? (
                    <tr>
                      <td colSpan={6} style={{ textAlign: "center", padding: 20, color: "var(--ink-muted)" }}>
                        无匹配样本
                      </td>
                    </tr>
                  ) : (
                    cases.map((c) => (
                      <tr key={c.case_id}>
                        <td className="mono">{c.case_id}</td>
                        <td className="mono" style={{ color: "var(--ink-secondary)" }}>{c.group}</td>
                        <td className="num mono">{c.baseline_score.toFixed(3)}</td>
                        <td className="num mono">{c.candidate_score.toFixed(3)}</td>
                        <td
                          className="num mono"
                          style={{ color: c.delta > 0 ? "var(--signal-active)" : c.delta < 0 ? "var(--signal-fault)" : "var(--ink-muted)" }}
                        >
                          {c.delta >= 0 ? "+" : ""}
                          {c.delta.toFixed(3)}
                        </td>
                        <td>
                          <span
                            className={`pill mono ${
                              c.status === "fixed" || c.status === "improved"
                                ? "promote"
                                : c.status === "regressed" || c.status === "degraded"
                                ? "critical"
                                : "reject"
                            }`}
                          >
                            {c.status}
                          </span>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      {/* Right: Human-in-the-Loop Intervention Console */}
      <section className="panel">
        <div className="panel-head">
          <h2 className="panel-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <IconShield size={16} />
            <span>人机协同干预台</span>
          </h2>
          <span className="panel-note">即时生效于下一轮演进</span>
        </div>

        {/* File Locks */}
        <div style={{ marginBottom: 18 }}>
          <div className="cell-label" style={{ marginBottom: 8 }}>核心文件锁（锁定后 Improver 改动会被门禁强制拦截）</div>
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {interventions.mutable_paths.map((mp) => {
              const isLocked = interventions.locked_paths.includes(mp);
              return (
                <div
                  key={mp}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "8px 10px",
                    borderRadius: 6,
                    background: "var(--surface-well)",
                    border: "1px solid var(--rule)",
                  }}
                >
                  <code style={{ fontSize: 12 }}>{mp}</code>
                  <button
                    className={`ctrl-btn ${isLocked ? "is-active" : ""}`}
                    style={isLocked ? { borderColor: "var(--signal-holdout)", color: "var(--signal-holdout)", background: "var(--signal-holdout-soft)" } : undefined}
                    onClick={() => onToggleLock(mp, isLocked)}
                  >
                    {isLocked ? "已锁定（点击解锁）" : "锁定文件"}
                  </button>
                </div>
              );
            })}
          </div>
        </div>

        {/* Business Rules Injection */}
        <div style={{ marginBottom: 18 }}>
          <div className="cell-label" style={{ marginBottom: 8 }}>中途补充业务约束（自动注入每轮 Improver 提示词）</div>
          <form onSubmit={handleAddRule} style={{ display: "flex", gap: 8, marginBottom: 10 }}>
            <input
              className="search-input"
              style={{ paddingLeft: 10 }}
              placeholder="输入业务红线，例如：禁止修改输出字段名"
              value={ruleDraft}
              onChange={(e) => setRuleDraft(e.target.value)}
            />
            <button type="submit" className="action-primary" style={{ whiteSpace: "nowrap" }}>
              添加约束
            </button>
          </form>

          {interventions.extra_rules.length === 0 ? (
            <div style={{ fontSize: 12.5, color: "var(--ink-muted)" }}>尚未添加自定义业务约束</div>
          ) : (
            <div className="directive-stack">
              {interventions.extra_rules.map((r) => (
                <div
                  key={r.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "8px 10px",
                    borderRadius: 6,
                    background: "var(--surface-well)",
                    border: "1px solid var(--rule)",
                  }}
                >
                  <div style={{ fontSize: 12.5 }}>
                    <span className="mono" style={{ color: "var(--signal-active)", marginRight: 8 }}>{r.id}</span>
                    <span>{r.text}</span>
                  </div>
                  <button className="ctrl-btn" style={{ padding: "2px 8px", fontSize: 11.5 }} onClick={() => onDeleteRule(r.id)}>
                    移除
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Vetoed Rounds */}
        <div>
          <div className="cell-label" style={{ marginBottom: 8 }}>已否决轮次（在轮次抽屉中可手动否决并回滚冠军）</div>
          {Object.keys(interventions.vetoed_rounds).length === 0 ? (
            <div style={{ fontSize: 12.5, color: "var(--ink-muted)" }}>暂无人工否决记录</div>
          ) : (
            <div className="directive-stack">
              {Object.entries(interventions.vetoed_rounds).map(([rid, info]) => (
                <div key={rid} className="directive-row critical">
                  <strong className="mono" style={{ fontSize: 12.5 }}>{rid}</strong>
                  <div style={{ fontSize: 12.5 }}>{info.reason}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  );
};
