from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from rsi.contract.security import NetworkPolicySpec
from rsi.security.policy import evaluate_network_request


@dataclass(frozen=True)
class NetworkViolation:
    ts: str
    method: str
    target: str
    reason: str


class PolicyProxyServer:
    """Host-side HTTP reverse/forward proxy enforcing NetworkPolicySpec with audit logging."""

    def __init__(
        self,
        policy: NetworkPolicySpec,
        *,
        bind_host: str = "127.0.0.1",
        bind_port: int = 0,
        upstream_base_url: str | None = None,
        inject_auth_header: str | None = None,
        audit_log_path: Path | None = None,
        forward_timeout_s: float = 60.0,
    ) -> None:
        self.policy = policy
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.upstream_base_url = upstream_base_url.rstrip("/") if upstream_base_url else None
        self.inject_auth_header = inject_auth_header
        self.audit_log_path = audit_log_path
        self.forward_timeout_s = forward_timeout_s

        self._lock = threading.Lock()
        self._violations: list[NetworkViolation] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("PolicyProxyServer is not started")
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.bind_host}:{self.port}"

    @property
    def violations(self) -> list[NetworkViolation]:
        with self._lock:
            return list(self._violations)

    def _record_audit(self, *, method: str, target: str, allowed: bool, reason: str) -> None:
        ts = datetime.now(timezone.utc).isoformat()
        with self._lock:
            if not allowed:
                self._violations.append(NetworkViolation(ts=ts, method=method, target=target, reason=reason))
            if self.audit_log_path is not None:
                self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
                row = {"ts": ts, "method": method, "target": target, "allowed": allowed, "reason": reason}
                with self.audit_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    fh.flush()

    def start(self) -> PolicyProxyServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _resolve_target(self, method: str) -> str | None:
                if method == "CONNECT":
                    return self.path
                if self.path.startswith(("http://", "https://")):
                    return self.path
                if parent.upstream_base_url:
                    rel = self.path if self.path.startswith("/") else "/" + self.path
                    return parent.upstream_base_url + rel
                return None

            def _handle_any(self, method: str) -> None:
                target = self._resolve_target(method)
                if target is None:
                    parent._record_audit(method=method, target=self.path, allowed=False, reason="no upstream configured")
                    self._send_json(403, {"error": "forbidden", "reason": "no upstream configured"})
                    return

                decision = evaluate_network_request(parent.policy, method=method, url=target)
                parent._record_audit(method=method, target=target, allowed=decision.allowed, reason=decision.reason)
                if not decision.allowed:
                    self._send_json(403, {"error": "blocked_by_rsi_policy", "reason": decision.reason})
                    return

                if method == "CONNECT":
                    # Even under default_action=allow, raw CONNECT tunneling is disabled in M2 proxy
                    self._send_json(405, {"error": "connect_tunnel_not_supported"})
                    return

                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else None

                fwd_headers: dict[str, str] = {}
                for k, v in self.headers.items():
                    kl = k.lower()
                    if kl in ("host", "proxy-connection", "connection", "content-length", "transfer-encoding"):
                        continue
                    fwd_headers[k] = v
                if parent.inject_auth_header:
                    fwd_headers["Authorization"] = parent.inject_auth_header

                req = urllib.request.Request(target, data=body, headers=fwd_headers, method=method)
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    with opener.open(req, timeout=parent.forward_timeout_s) as resp:
                        data = resp.read()
                        self.send_response(resp.status)
                        ct = resp.headers.get("Content-Type")
                        if ct:
                            self.send_header("Content-Type", ct)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                except urllib.error.HTTPError as exc:
                    data = exc.read()
                    self.send_response(exc.code)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except Exception as exc:  # noqa: BLE001
                    self._send_json(502, {"error": "upstream_error", "detail": str(exc)})

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self._handle_any("GET")

            def do_POST(self) -> None:
                self._handle_any("POST")

            def do_PUT(self) -> None:
                self._handle_any("PUT")

            def do_DELETE(self) -> None:
                self._handle_any("DELETE")

            def do_PATCH(self) -> None:
                self._handle_any("PATCH")

            def do_HEAD(self) -> None:
                self._handle_any("HEAD")

            def do_OPTIONS(self) -> None:
                self._handle_any("OPTIONS")

            def do_CONNECT(self) -> None:
                self._handle_any("CONNECT")

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer((self.bind_host, self.bind_port), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> PolicyProxyServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
