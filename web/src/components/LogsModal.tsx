import React, { useEffect, useRef } from "react";
import { IconClose } from "../icons";
import type { JobStatusPayload } from "../types";

interface Props {
  open: boolean;
  job: JobStatusPayload | null;
  onClose: () => void;
  onStopJob: () => void;
}

export const LogsModal: React.FC<Props> = ({ open, job, onClose, onStopJob }) => {
  const preRef = useRef<HTMLPreElement | null>(null);
  const logs = job?.logs ?? [];
  const running = Boolean(job?.running);

  useEffect(() => {
    if (open && preRef.current) {
      preRef.current.scrollTop = preRef.current.scrollHeight;
    }
  }, [open, logs.length]);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        style={{ maxWidth: 780 }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-label="后台任务实时日志"
      >
        <div className="drawer-head">
          <div>
            <div className="eyebrow">SSE 实时流</div>
            <h2 style={{ fontSize: 18, marginTop: 4 }}>
              后台运行日志 {running ? `· 运行中 (${job?.kind} / PID ${job?.pid})` : `· 共 ${logs.length} 行`}
            </h2>
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            {running && (
              <button
                className="ctrl-btn"
                style={{ borderColor: "var(--signal-fault)", color: "var(--signal-fault)" }}
                onClick={onStopJob}
              >
                停止任务
              </button>
            )}
            <button className="ctrl-btn" onClick={onClose} aria-label="关闭">
              <IconClose size={14} />
            </button>
          </div>
        </div>

        <div className="modal-body">
          {logs.length === 0 ? (
            <div className="panel-note">暂无运行日志。点击顶部「启动演进」或「仅运行基线」后日志将实时推送至此。</div>
          ) : (
            <pre
              ref={preRef}
              className="json-well mono"
              style={{ maxHeight: "62vh", overflowY: "auto", margin: 0, fontSize: 12, lineHeight: 1.55 }}
            >
              {logs.join("\n")}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
};
