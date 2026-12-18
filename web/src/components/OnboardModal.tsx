import React, { useState } from "react";
import { IconClose } from "../icons";

interface Props {
  open: boolean;
  demoMode: boolean;
  onClose: () => void;
  onCreated: (summary: Record<string, unknown>) => void;
}

const SAMPLE_CSV = `case_id,group,input,expected,bad_output
bc-001,billing,"客户 13812345678 查询账单，邮箱 alice@shop.com","{\\"intent\\": \\"billing\\", \\"ok\\": true}","wrong"
bc-002,billing,"发票重开请求 13900001111","{\\"intent\\": \\"billing\\", \\"ok\\": true}","wrong"
bc-003,refund,"申请退款订单 #8812","{\\"intent\\": \\"refund\\", \\"ok\\": true}","wrong"
bc-004,refund,"7天无理由退货咨询","{\\"intent\\": \\"refund\\", \\"ok\\": true}","wrong"
bc-005,shipping,"物流三天未更新","{\\"intent\\": \\"shipping\\", \\"ok\\": true}","wrong"
bc-006,shipping,"修改收货地址","{\\"intent\\": \\"shipping\\", \\"ok\\": true}","wrong"`;

export const OnboardModal: React.FC<Props> = ({ open, demoMode, onClose, onCreated }) => {
  const [name, setName] = useState("my_biz_eval");
  const [filename, setFilename] = useState("badcases.csv");
  const [contentText, setContentText] = useState("");
  const [scorerKind, setScorerKind] = useState("json_schema");
  const [algo, setAlgo] = useState("hyperband");
  const [improverKind, setImproverKind] = useState("antigravity");
  const [artifactKind, setArtifactKind] = useState("prompt");
  const [redactPii, setRedactPii] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const handleFilePick = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setFilename(file.name);
    const reader = new FileReader();
    reader.onload = () => setContentText(String(reader.result || ""));
    reader.readAsText(file, "utf-8");
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!name.trim()) {
      setError("请填写评测项目名称");
      return;
    }
    if (!contentText.trim()) {
      setError("请上传或粘贴至少 2 条 Badcase 数据（CSV / JSONL / JSON）");
      return;
    }
    if (demoMode) {
      onCreated({
        adapter_name: name.trim(),
        total_cases: 6,
        train_count: 1,
        dev_count: 3,
        holdout_count: 2,
        pii_redactions: { phone: 2, email: 1 },
      });
      onClose();
      return;
    }

    setSubmitting(true);
    try {
      const resp = await fetch("/api/onboard", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: name.trim(),
          filename,
          content_text: contentText,
          scorer_kind: scorerKind,
          algo,
          improver_kind: improverKind,
          artifact_kind: artifactKind,
          redact_pii: redactPii,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setError(data.detail || "创建失败");
        return;
      }
      onCreated(data);
      onClose();
    } catch (err) {
      setError(String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="drawer-mask" onClick={onClose} role="dialog" aria-modal="true">
      <div className="drawer-sheet" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div>
            <strong style={{ fontSize: 16 }}>新建评测任务（Badcase 一键接入）</strong>
            <div style={{ fontSize: 12, color: "var(--ink-muted)", marginTop: 2 }}>
              上传 CSV / JSONL 自动脱敏 PII、分层切分 Train / Dev / Holdout 并生成内置打分器
            </div>
          </div>
          <button className="ctrl-btn" onClick={onClose}>
            <IconClose size={15} />
            关闭
          </button>
        </div>

        <form className="drawer-content" onSubmit={handleSubmit}>
          {error && (
            <div className="directive-row critical">
              <strong style={{ fontSize: 12.5 }}>创建失败</strong>
              <div style={{ fontSize: 13 }}>{error}</div>
            </div>
          )}

          <div className="form-grid2">
            <label className="form-field">
              <span className="cell-label">项目名称</span>
              <input
                className="field-input mono"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如 customer_service_v1"
              />
            </label>

            <label className="form-field">
              <span className="cell-label">产物类型</span>
              <select
                className="field-input"
                value={artifactKind}
                onChange={(e) => setArtifactKind(e.target.value)}
              >
                <option value="prompt">Prompt / 系统提示词 (PROMPT.md)</option>
                <option value="code">代码 / 脚本 (solution.py)</option>
              </select>
            </label>

            <label className="form-field">
              <span className="cell-label">内置打分器（免写评测代码）</span>
              <select
                className="field-input mono"
                value={scorerKind}
                onChange={(e) => setScorerKind(e.target.value)}
              >
                <option value="json_schema">json_schema（JSON 结构 + 字段校验）</option>
                <option value="regex">regex（正则必含 / 禁用红线）</option>
                <option value="exact_match">exact_match（精确匹配）</option>
                <option value="contains">contains（关键词包含 / 安全拦截）</option>
                <option value="token_f1">token_f1（词级 F1 相似度）</option>
                <option value="llm_judge">llm_judge（LLM-as-a-Judge）</option>
                <option value="unit_test">unit_test（单测命令回归）</option>
              </select>
            </label>

            <label className="form-field">
              <span className="cell-label">默认演进算法</span>
              <select
                className="field-input mono"
                value={algo}
                onChange={(e) => setAlgo(e.target.value)}
              >
                <option value="hyperband">hyperband（多保真度早停，省成本）</option>
                <option value="successive_halving">successive_halving（固定档位淘汰）</option>
                <option value="map_elites">map_elites（多岛屿多样性演进）</option>
                <option value="gepa">gepa（Pareto 前沿 + 反思交叉）</option>
                <option value="harness2">harness2（并行探测 + 对比合成）</option>
                <option value="hill_climb">hill_climb（单路严格爬山）</option>
              </select>
            </label>

            <label className="form-field">
              <span className="cell-label">驱动 Agent（Improver）</span>
              <select
                className="field-input mono"
                value={improverKind}
                onChange={(e) => setImproverKind(e.target.value)}
              >
                <option value="antigravity">Antigravity CLI (agy)</option>
                <option value="claude_code">Claude Code (claude)</option>
                <option value="codex">OpenAI Codex CLI (codex)</option>
                <option value="cursor">Cursor Agent CLI (cursor-agent)</option>
                <option value="gemini_cli">Google Gemini CLI (gemini)</option>
                <option value="opencode">OpenCode CLI (opencode)</option>
                <option value="aider">Aider CLI (aider)</option>
                <option value="piagent">Pi Agent (OpenAI-compat)</option>
              </select>
            </label>
          </div>

          <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={redactPii}
              onChange={(e) => setRedactPii(e.target.checked)}
            />
            <span>自动脱敏线上业务 PII（手机号、邮箱、身份证号、银行卡、API 密钥、IP）</span>
          </label>

          <div className="form-field">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className="cell-label">导入 Badcase 数据（.csv / .jsonl / .json）</span>
              <div style={{ display: "flex", gap: 6 }}>
                <button
                  type="button"
                  className="ctrl-btn"
                  style={{ fontSize: 11.5 }}
                  onClick={() => {
                    setFilename("sample_badcases.csv");
                    setContentText(SAMPLE_CSV);
                  }}
                >
                  填入 6 条示例数据
                </button>
                <label className="ctrl-btn" style={{ fontSize: 11.5 }}>
                  选择本地文件
                  <input
                    type="file"
                    accept=".csv,.jsonl,.json,.txt"
                    onChange={handleFilePick}
                    style={{ display: "none" }}
                  />
                </label>
              </div>
            </div>
            <textarea
              className="field-input mono"
              rows={9}
              placeholder="上传文件或直接粘贴 CSV / JSONL 内容..."
              value={contentText}
              onChange={(e) => setContentText(e.target.value)}
              style={{ resize: "vertical", marginTop: 6 }}
            />
          </div>

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, paddingTop: 6 }}>
            <button type="button" className="ctrl-btn" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="action-primary" disabled={submitting}>
              {submitting ? "正在生成..." : "一键生成评测并切换"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
