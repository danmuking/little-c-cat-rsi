from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatch
from urllib.parse import urlparse

from rsi.contract.security import AllowlistRule, DiffGuardSpec, NetworkPolicySpec, SecurityPolicySpec


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    matched_rule: str
    reason: str


def _parse_target(url: str) -> tuple[str, str, str]:
    """Return (full_normalized_lower, host_lower, path)."""
    raw = url.strip()
    if "://" in raw:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        path = parsed.path or "/"
        return raw.lower(), host, path
    # Handle CONNECT host:port targets
    host_only = raw.split("/", 1)[0].split(":", 1)[0].lower()
    return raw.lower(), host_only, "/"


def evaluate_network_request(policy: NetworkPolicySpec, *, method: str, url: str) -> PolicyDecision:
    """Evaluate a request strictly with precedence: blocklist > allowlist > default_action."""
    m_upper = method.strip().upper()
    full_lower, host, path = _parse_target(url)

    # 1. Blocklist (highest priority — always denies)
    for pat in policy.blocklist:
        p_low = pat.strip().lower()
        if not p_low:
            continue
        if fnmatch(full_lower, p_low) or fnmatch(host, p_low):
            return PolicyDecision(allowed=False, matched_rule=pat, reason=f"denied by blocklist pattern {pat!r}")

    # CONNECT tunnels are never permitted under default_action=deny (would bypass path/method inspection)
    if m_upper == "CONNECT" and policy.default_action == "deny":
        return PolicyDecision(allowed=False, matched_rule="CONNECT", reason="CONNECT tunnel forbidden under default_action=deny")

    # 2. Allowlist
    for rule in policy.allowlist:
        if not fnmatch(host, rule.host):
            continue
        if "*" not in rule.methods and m_upper not in rule.methods:
            continue
        if any(fnmatch(path, p_pat) for p_pat in rule.paths):
            return PolicyDecision(
                allowed=True,
                matched_rule=f"{rule.host} {m_upper} {path}",
                reason="allowed by allowlist",
            )

    # 3. Global default_action
    if policy.default_action == "allow":
        return PolicyDecision(allowed=True, matched_rule="default:allow", reason="allowed by default_action=allow")
    return PolicyDecision(allowed=False, matched_rule="default:deny", reason=f"denied by default_action=deny ({m_upper} {url})")


def _rule_permitted_by_global(adapter_rule: AllowlistRule, global_allowlist: list[AllowlistRule]) -> AllowlistRule | None:
    """Intersect an adapter allowlist rule with global allowlist so adapters can only narrow, never widen."""
    if not global_allowlist:
        return adapter_rule
    for g in global_allowlist:
        if fnmatch(adapter_rule.host, g.host):
            if "*" in g.methods:
                methods = list(adapter_rule.methods)
            else:
                methods = [m for m in adapter_rule.methods if m in g.methods]
            if not methods:
                continue
            paths = [p for p in adapter_rule.paths if any(fnmatch(p, gp) for gp in g.paths)]
            if not paths:
                continue
            return AllowlistRule(host=adapter_rule.host, methods=methods, paths=paths)
    return None


def merge_security_policies(
    global_policy: SecurityPolicySpec | None,
    adapter_policy: SecurityPolicySpec,
) -> SecurityPolicySpec:
    """Merge global + adapter security policies with strict tightening-only semantics."""
    if global_policy is None:
        return adapter_policy

    default_action = (
        "deny"
        if (global_policy.network.default_action == "deny" or adapter_policy.network.default_action == "deny")
        else "allow"
    )
    on_violation = (
        "reject_round"
        if (global_policy.network.on_violation == "reject_round" or adapter_policy.network.on_violation == "reject_round")
        else "block_only"
    )
    blocklist = list(dict.fromkeys([*global_policy.network.blocklist, *adapter_policy.network.blocklist]))

    if global_policy.network.allowlist and adapter_policy.network.allowlist:
        narrowed: list[AllowlistRule] = []
        for rule in adapter_policy.network.allowlist:
            clipped = _rule_permitted_by_global(rule, global_policy.network.allowlist)
            if clipped is not None:
                narrowed.append(clipped)
        allowlist = narrowed
    elif global_policy.network.allowlist:
        allowlist = list(global_policy.network.allowlist)
    else:
        allowlist = list(adapter_policy.network.allowlist)

    diff_enabled = global_policy.diff_guard.enabled or adapter_policy.diff_guard.enabled
    blocked_patterns = list(
        dict.fromkeys([*global_policy.diff_guard.blocked_patterns, *adapter_policy.diff_guard.blocked_patterns])
    )

    return SecurityPolicySpec(
        network=NetworkPolicySpec(
            default_action=default_action,
            on_violation=on_violation,
            blocklist=blocklist,
            allowlist=allowlist,
        ),
        diff_guard=DiffGuardSpec(
            enabled=diff_enabled,
            blocked_patterns=blocked_patterns,
        ),
    )
