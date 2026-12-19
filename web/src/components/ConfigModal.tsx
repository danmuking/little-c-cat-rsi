import React, { useEffect, useState } from "react";
import { IconClose } from "../icons";

interface ImproverHealth {
  kind: string;
  label: string;
  default_command: string;
  install_hint: string;
  available: boolean;
  resolved_path: string | null;
}

interface Props {
  open: boolean;
  demoMode: boolean;
  onClose: () => void;
  onSaved: (summary: string) => void;
}

const DEMO_IMPROVERS: ImproverHealth[] = [
  { kind: "antigravity", label: "Antigravity CLI (agy)", default_command: "agy", install_hint: "Ensure `agy` is on PATH", available: true, resolved_path: "/usr/local/bin/agy" },
  { kind: "claude_code", label: "Claude Code (claude)", default_command: "claude", install_hint: "npm install -g @anthropic-ai/claude-code", available: true, resolved_path: "/usr/local/bin/claude" },
  { kind: "codex", label: "OpenAI Codex CLI (codex)", default_command: "codex", install_hint: "npm install -g @openai/codex", available: true, resolved_path: "/usr/local/bin/codex" },
  { kind: "cursor", label: "Cursor Agent CLI (cursor-agent)", default_command: "cursor-agent", install_hint: "curl https://cursor.com/install -fsS | bash", available: false, resolved_path: null },
  { kind: "gemini_cli", label: "Google Gemini CLI (gemini)", default_command: "gemini", install_hint: "npm install -g @google/gemini-cli", available: false, resolved_path: null },
  { kind: "opencode", label: "OpenCode CLI (opencode)", default_command: "opencode", install_hint: "curl -fsSL https://opencode.ai/install | bash", available: false, resolved_path: null },
  { kind: "aider", label: "Aider CLI (aider)", default_command: "aider", install_hint: "uv tool install aider-chat", available: false, resolved_path: null },
  { kind: "piagent", label: "Pi Agent (OpenAI-compat)", default_command: "pi", install_hint: "npm install -g @mariozechner/pi-coding-agent", available: true, resolved_path: "/usr/local/bin/pi" },
  { kind: "command", label: "Custom CLI Command", default_command: "", install_hint: "Specify executable in command", available: true, resolved_path: null },
  { kind: "mock", label: "Mock Improver (testing)", default_command: "", install_hint: "Built-in deterministic mock", available: true, resolved_path: null },
];

export const ConfigModal: React.FC<Props> = ({ open, demoMode, onClose, onSaved }) => {
  const [improvers, setImprovers] = useState<ImproverHealth[]>([]);
  const [algo, setAlgo] = useState("hyperband");
  const [improverKind, setImproverKind] = useState("antigravity");
  const [improverModel, setImproverModel] = useState("");
  const [improverCommand, setImproverCommand] = useState("");
  const [improverEffort, setImproverEffort] = useState("");
  const [timeout, setTimeoutVal] = useState(300);
  const [rounds, setRounds] = useState(15);
  const [maxCostUsd, setMaxCostUsd] = useState(30);
  const [maxTokens, setMaxTokens] = useState("");
  const [maxWallSec, setMaxWallSec] = useState("");
  const [evalCache, setEvalCache] = useState(true);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    if (demoMode) {
      setImprovers(DEMO_IMPROVERS);
      return;
    }
    setLoading(true);
    Promise.all([
      fetch("/api/improvers").then((r) => r.json()),
      fetch("/api/config").then((r) => r.json()),
    ])
      .then(([impRes, cfgRes]) => {
        if (Array.isArray(impRes?.improvers)) setImprovers(impRes.improvers);
        if (cfgRes) {
          setAlgo(cfgRes.algo ?? "hyperband");
          setImproverKind(cfgRes.improver?.kind ?? "antigravity");
          setImproverModel(cfgRes.improver?.model ?? "");
          setImproverCommand(cfgRes.improver?.command ?? "");
          setImproverEffort(cfgRes.improver?.effort ?? "");
          setTimeoutVal(Number(cfgRes.improver?.timeout ?? 300));
          setRounds(Number(cfgRes.budget?.rounds ?? 15));
          setMaxCostUsd(Number(cfgRes.budget?.max_cost_usd ?? 30));
          setMaxTokens(cfgRes.budget?.max_tokens != null ? String(cfgRes.budget.max_tokens) : "");
          setMaxWallSec(cfgRes.budget?.max_wall_seconds != null ? String(cfgRes.budget.max_wall_seconds) : "");
          setEvalCache(Boolean(cfgRes.budget?.eval_cache ?? true));
        }
      })
      .catch((err) => setError(String(err)))
      .finally(() => setLoading(false));
  }, [open, demoMode]);

  if (!open) return null;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (demoMode) {
      onSaved(`演示模式：已切换驱动 Agent 为 ${improverKind}（算法 ${algo}）`);
      onClose();
      return;
    }
    setSaving(true);
    try {
      const resp = await fetch("/api/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          algo,
          improver_kind: improverKind,
          improver_command: improverCommand,
          improver_model: improverModel,
          improver_effort: improverEffort,
          improver_timeout: timeout,
          rounds,
          max_cost_usd: maxCostUsd,
          max_tokens: maxTokens.trim() ? Number(maxTokens) : 0,
          max_wall_seconds: maxWallSec.trim() ? Number(maxWallSec) : 0,
          eval_cache: evalCache,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setError(data.detail || "保存失败");
        return;
      }
      onSaved(`已保存 evolve.yaml：Agent=${data.improver?.kind} · 算法=${data.algo}`);
      onClose();
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  };

  const selectedHealth = improvers.find((i) => i.kind === improverKind);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        style={{ maxWidth: 740 }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-label="运行配置与 Agent 体检"
      >
        <div className="drawer-head">
          <div>
            <div className="eyebrow">热配置与环境体检</div>
            <h2 style={{ fontSize: 18, marginTop: 4 }}>驱动 Agent 探测 & evolve.yaml 实时配置</h2>
          </div>
          <button className="ctrl-btn" onClick={onClose} aria-label="关闭">
            <IconClose size={14} />
          </button>
        </div>

        <form className="modal-body" onSubmit={handleSave}>
          {error && <div className="alert-banner fault">{error}</div>}
          {loading && <div className="panel-note">正在探测本机已安装的 CLI Agent...</div>}

          <div>
            <div className="cell-label" style={{ marginBottom: 8 }}>
              本机 CLI Agent 可用性体检（点击卡片即可切换）
            </div>
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(195px, 1fr))",
                gap: 8,
              }}
            >
              {improvers.map((item) => {
                const selected = item.kind === improverKind;
                return (
                  <button
                    key={item.kind}
                    type="button"
                    onClick={() => setImproverKind(item.kind)}
                    className="ctrl-btn"
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      alignItems: "flex-start",
                      gap: 4,
                      padding: "8px 10px",
                      textAlign: "left",
                      borderColor: selected ? "var(--signal-accent)" : undefined,
                      background: selected ? "rgba(245, 183, 79, 0.08)" : undefined,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 6, width: "100%" }}>
                      <span
                        style={{
                          width: 7,
                          height: 7,
                          borderRadius: "50%",
                          background: item.available ? "var(--signal-ok)" : "var(--ink-muted)",
                          flexShrink: 0,
                        }}
                      />
                      <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
                        {item.kind}
                      </span>
                      <span
                        className="mono"
                        style={{
                          marginLeft: "auto",
                          fontSize: 10,
                          color: item.available ? "var(--signal-ok)" : "var(--ink-muted)",
                        }}
                      >
                        {item.available ? "READY" : "MISSING"}
                      </span>
                    </div>
                    <span
                      style={{
                        fontSize: 11,
                        color: "var(--ink-secondary)",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                        width: "100%",
                      }}
                    >
                      {item.label}
                    </span>
                  </button>
                );
              })}
            </div>
            {selectedHealth && (
              <div className="panel-note mono" style={{ marginTop: 8, fontSize: 11.5 }}>
                {selectedHealth.available
                  ? `已就绪${selectedHealth.resolved_path ? `：${selectedHealth.resolved_path}` : "（内置/自定义）"}`
                  : `未在 PATH 中检测到 ${selectedHealth.default_command}，安装参考：${selectedHealth.install_hint}`}
              </div>
            )}
          </div>

          <div className="form-grid" style={{ marginTop: 6 }}>
            <label className="form-field">
              <span className="cell-label">演进算法 (algo)</span>
              <select className="field-input mono" value={algo} onChange={(e) => setAlgo(e.target.value)}>
                <option value="hyperband">hyperband</option>
                <option value="successive_halving">successive_halving</option>
                <option value="map_elites">map_elites</option>
                <option value="gepa">gepa</option>
                <option value="harness2">harness2</option>
                <option value="hill_climb">hill_climb</option>
              </select>
            </label>

            <label className="form-field">
              <span className="cell-label">模型名称（可选，如 sonnet-4 / o3）</span>
              <input
                className="field-input mono"
                value={improverModel}
                onChange={(e) => setImproverModel(e.target.value)}
                placeholder="留空则使用 Agent 默认模型"
              />
            </label>

            <label className="form-field">
              <span className="cell-label">自定义命令覆盖（可选）</span>
              <input
                className="field-input mono"
                value={improverCommand}
                onChange={(e) => setImproverCommand(e.target.value)}
                placeholder={selectedHealth?.default_command || "例如 agent / /path/to/cli"}
              />
            </label>

            <label className="form-field">
              <span className="cell-label">推理强度 effort（可选）</span>
              <input
                className="field-input mono"
                value={improverEffort}
                onChange={(e) => setImproverEffort(e.target.value)}
                placeholder="low / medium / high"
              />
            </label>

            <label className="form-field">
              <span className="cell-label">目标轮次 / 单轮超时 (s)</span>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                <input
                  type="number"
                  min={1}
                  className="field-input mono"
                  style={{ width: "100%", minWidth: 0 }}
                  value={rounds}
                  onChange={(e) => setRounds(Math.max(1, Number(e.target.value) || 1))}
                  title="rounds"
                />
                <input
                  type="number"
                  min={10}
                  className="field-input mono"
                  style={{ width: "100%", minWidth: 0 }}
                  value={timeout}
                  onChange={(e) => setTimeoutVal(Math.max(10, Number(e.target.value) || 300))}
                  title="timeout_s"
                />
              </div>
            </label>

            <label className="form-field">
              <span className="cell-label">三维熔断：USD / Token / Wall(s)</span>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 6 }}>
                <input
                  type="number"
                  min={0}
                  step={1}
                  className="field-input mono"
                  style={{ width: "100%", minWidth: 0 }}
                  value={maxCostUsd}
                  onChange={(e) => setMaxCostUsd(Math.max(0, Number(e.target.value) || 0))}
                  placeholder="USD"
                  title="max_cost_usd"
                />
                <input
                  type="number"
                  min={0}
                  className="field-input mono"
                  style={{ width: "100%", minWidth: 0 }}
                  value={maxTokens}
                  onChange={(e) => setMaxTokens(e.target.value)}
                  placeholder="Tokens"
                  title="max_tokens"
                />
                <input
                  type="number"
                  min={0}
                  className="field-input mono"
                  style={{ width: "100%", minWidth: 0 }}
                  value={maxWallSec}
                  onChange={(e) => setMaxWallSec(e.target.value)}
                  placeholder="Sec"
                  title="max_wall_seconds"
                />
              </div>
            </label>
          </div>

          <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}>
            <input type="checkbox" checked={evalCache} onChange={(e) => setEvalCache(e.target.checked)} />
            <span>启用内容寻址评测缓存（.rsi/eval_cache/，跳过重复候选评测）</span>
          </label>

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, paddingTop: 6 }}>
            <button type="button" className="ctrl-btn" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="action-primary" disabled={saving}>
              {saving ? "正在写入..." : "保存至 evolve.yaml"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
