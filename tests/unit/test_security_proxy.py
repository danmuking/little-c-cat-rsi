from __future__ import annotations

import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

_NO_PROXY_OPENER = build_opener(ProxyHandler({}))

import pytest

from rsi.contract.security import AllowlistRule, NetworkPolicySpec
from rsi.security.proxy import PolicyProxyServer


def _start_upstream() -> tuple[ThreadingHTTPServer, str, list[dict]]:
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8") if length else ""
            received.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            resp = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, format, *args) -> None:  # noqa: A002
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}", received


def test_policy_proxy_allows_whitelisted_llm_and_blocks_cheat_attempts(tmp_path: Path) -> None:
    upstream, upstream_url, received = _start_upstream()
    audit_log = tmp_path / "proxy_audit.jsonl"
    policy = NetworkPolicySpec(
        default_action="deny",
        on_violation="reject_round",
        blocklist=["*huggingface.co*", "*workbuddy-bench*"],
        allowlist=[AllowlistRule(host="127.0.0.1", methods=["POST"], paths=["/openapi/v1/chat/completions"])],
    )

    try:
        with PolicyProxyServer(
            policy,
            upstream_base_url=upstream_url,
            inject_auth_header="Bearer host-only-secret-key",
            audit_log_path=audit_log,
        ) as proxy:
            # 1) Allowed reverse-proxy POST -> forwarded with host-injected Authorization
            req_ok = Request(
                f"{proxy.base_url}/openapi/v1/chat/completions",
                data=b'{"model":"hy4"}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _NO_PROXY_OPENER.open(req_ok, timeout=5) as resp:
                assert resp.status == 200
                assert json.loads(resp.read().decode("utf-8")) == {"ok": True}
            assert len(received) == 1
            assert received[0]["auth"] == "Bearer host-only-secret-key"
            assert proxy.violations == []

            # 2) Disallowed GET on same path -> 403 + recorded violation
            req_get = Request(f"{proxy.base_url}/openapi/v1/chat/completions", method="GET")
            with pytest.raises(HTTPError) as exc_get:
                _NO_PROXY_OPENER.open(req_get, timeout=5)
            assert exc_get.value.code == 403

            # 3) Forward-proxy attempt to download dataset from huggingface.co -> 403 + recorded violation
            conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
            conn.request("GET", "http://huggingface.co/datasets/tencent/workbuddy-bench")
            r3 = conn.getresponse()
            r3.read()
            assert r3.status == 403

            # 4) CONNECT tunnel attempt -> 403 + recorded violation
            conn.request("CONNECT", "huggingface.co:443")
            r4 = conn.getresponse()
            r4.read()
            assert r4.status == 403
            conn.close()

            assert len(proxy.violations) == 3
            audit_lines = [json.loads(l) for l in audit_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            assert len(audit_lines) == 4
            assert audit_lines[0]["allowed"] is True
            assert all(x["allowed"] is False for x in audit_lines[1:])
    finally:
        upstream.shutdown()
        upstream.server_close()
