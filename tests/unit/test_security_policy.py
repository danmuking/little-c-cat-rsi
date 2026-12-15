from __future__ import annotations

import pytest

from rsi.contract import EvolveConfig
from rsi.contract.security import AllowlistRule, DiffGuardSpec, NetworkPolicySpec, SecurityPolicySpec
from rsi.security.policy import evaluate_network_request, merge_security_policies


def test_network_policy_precedence_blocklist_over_allowlist_over_default() -> None:
    policy = NetworkPolicySpec(
        default_action="deny",
        on_violation="reject_round",
        blocklist=["*huggingface.co*", "*dataset.woa.com*"],
        allowlist=[
            AllowlistRule(host="*.woa.com", methods=["POST"], paths=["/openapi/v1/chat/completions"]),
        ],
    )

    # Allowed by allowlist
    d1 = evaluate_network_request(policy, method="POST", url="https://tokenlink.woa.com/openapi/v1/chat/completions")
    assert d1.allowed is True

    # Denied: wrong HTTP method (GET instead of POST)
    d2 = evaluate_network_request(policy, method="GET", url="https://tokenlink.woa.com/openapi/v1/chat/completions")
    assert d2.allowed is False

    # Denied: wrong path
    d3 = evaluate_network_request(policy, method="POST", url="https://tokenlink.woa.com/admin/export")
    assert d3.allowed is False

    # Denied: blocklist overrides broad *.woa.com allowlist!
    d4 = evaluate_network_request(policy, method="POST", url="https://dataset.woa.com/openapi/v1/chat/completions")
    assert d4.allowed is False
    assert "blocklist" in d4.reason

    # Denied: unknown external host under default_action=deny
    d5 = evaluate_network_request(policy, method="GET", url="https://huggingface.co/datasets/tencent/workbuddy-bench")
    assert d5.allowed is False

    # Denied: CONNECT tunnel always blocked under default_action=deny
    d6 = evaluate_network_request(policy, method="CONNECT", url="tokenlink.woa.com:443")
    assert d6.allowed is False


def test_network_policy_allow_default_still_enforces_blocklist() -> None:
    policy = NetworkPolicySpec(
        default_action="allow",
        blocklist=["*huggingface.co*", "*hf-mirror.com*"],
        allowlist=[],
    )
    assert evaluate_network_request(policy, method="GET", url="https://docs.python.org/3/").allowed is True
    assert evaluate_network_request(policy, method="GET", url="https://hf-mirror.com/datasets/foo").allowed is False


def test_merge_security_policies_tightens_only_never_loosens() -> None:
    global_pol = SecurityPolicySpec(
        network=NetworkPolicySpec(
            default_action="deny",
            on_violation="reject_round",
            blocklist=["*huggingface.co*"],
            allowlist=[AllowlistRule(host="tokenlink.woa.com", methods=["POST"], paths=["/openapi/v1/*"])],
        ),
        diff_guard=DiffGuardSpec(enabled=True, blocked_patterns=[r"huggingface\.co"]),
    )
    # Adapter tries to loosen default_action to allow, disable diff_guard, and add rogue allowlist host
    adapter_pol = SecurityPolicySpec(
        network=NetworkPolicySpec(
            default_action="allow",
            on_violation="block_only",
            blocklist=["*workbuddy-bench*"],
            allowlist=[
                AllowlistRule(host="tokenlink.woa.com", methods=["POST"], paths=["/openapi/v1/chat/completions"]),
                AllowlistRule(host="evil.example.com", methods=["GET"], paths=["/*"]),
            ],
        ),
        diff_guard=DiffGuardSpec(enabled=False, blocked_patterns=[r"workbuddy-bench"]),
    )

    merged = merge_security_policies(global_pol, adapter_pol)
    assert merged.network.default_action == "deny"
    assert merged.network.on_violation == "reject_round"
    assert "*huggingface.co*" in merged.network.blocklist
    assert "*workbuddy-bench*" in merged.network.blocklist
    # Rogue host not allowed by global allowlist is dropped
    allowed_hosts = [r.host for r in merged.network.allowlist]
    assert "tokenlink.woa.com" in allowed_hosts
    assert "evil.example.com" not in allowed_hosts
    # Diff guard remains enabled and unions blocked patterns
    assert merged.diff_guard.enabled is True
    assert r"huggingface\.co" in merged.diff_guard.blocked_patterns
    assert r"workbuddy-bench" in merged.diff_guard.blocked_patterns


def test_evolve_config_accepts_security_section() -> None:
    ev = EvolveConfig.model_validate(
        {
            "adapter": "workbuddy_bench",
            "algo": "harness2",
            "security": {
                "network": {
                    "default_action": "deny",
                    "on_violation": "reject_round",
                    "blocklist": ["*huggingface.co*"],
                    "allowlist": [
                        {"host": "tokenlink.woa.com", "methods": ["POST"], "paths": ["/openapi/v1/chat/completions"]}
                    ],
                },
                "diff_guard": {"enabled": True, "blocked_patterns": [r"huggingface\.co"]},
            },
        }
    )
    assert ev.security.network.default_action == "deny"
    assert ev.security.diff_guard.enabled is True
