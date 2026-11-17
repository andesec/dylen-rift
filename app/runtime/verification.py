"""Acceptance report contract; partial observations never activate the runtime."""

from __future__ import annotations

from typing import Any

from app.runtime.protocol import PROTOCOL_VERSION

REPORT_VERSION = 1
PACING = "serialized_exchange_then_interval"
# Each name is a required scenario, not a label an operator can approve.
# Missing scenario implementations/results deliberately leave the row unpassed.
# Splitting the broad acceptance rows prevents a gateway smoke result from
# standing in for browser, production worker, native UI or crash evidence.
REQUIRED_SCENARIOS: dict[str, tuple[str, ...]] = {
    "A1": ("mixed_transport_pacing",),
    "A2": ("delayed_setup_h2_retries",),
    "A3": ("production_worker", "egress_escape_matrix"),
    "A4": ("redirect_dns_host_scope",),
    "A5": ("exception_pauses_ordinary",),
    "A6": ("terminal_races", "revocation_failure_matrix"),
    "A7": ("production_worker", "terminal_races", "agent_terminal_completion"),
    "A8": ("stream_redaction_matrix",),
    "A9": ("renderer_engine_recovery",),
    "A10": ("rate_change_requeued", "budget_settlement_matrix"),
    "A11": ("production_worker", "unsafe_export_matrix"),
    "A12": ("native_input_ipc_challenges",),
    "A13": ("local_target_trust", "egress_escape_matrix"),
    "A14": ("ownership_resource_matrix",),
    "A15": ("queue_browser_watchdog_fairness",),
    "A16": ("dns_tls_stream_matrix",),
    "A17": ("budget_settlement_matrix", "managed_tcp_probes"),
}


def passed_checks(observations: dict[str, Any]) -> list[str]:
    """Derive complete rows from measured scenarios, never caller-supplied labels."""
    return [
        check for check, scenarios in REQUIRED_SCENARIOS.items()
        if all(
            isinstance(observations.get(name), dict)
            and observations[name].get("status") == "passed"
            and isinstance(observations[name].get("facts"), dict)
            and bool(observations[name]["facts"])
            for name in scenarios
        )
    ]


def matches_verified_build(proof: Any, *, images: dict[str, str], source_manifest: str, shared_manifest: str) -> bool:
    """Reject stale, partial, failed or old label-only acceptance reports."""
    if not isinstance(proof, dict):
        return False
    observations = proof.get("observations")
    if not isinstance(observations, dict):
        return False
    derived = passed_checks(observations)
    return (
        proof.get("report_version") == REPORT_VERSION
        and proof.get("protocol_version") == PROTOCOL_VERSION
        and proof.get("pacing") == PACING
        and proof.get("images") == images
        and proof.get("source_manifest") == source_manifest
        and proof.get("shared_manifest") == shared_manifest
        and isinstance(proof.get("dependencies"), dict)
        and bool(proof["dependencies"])
        and proof.get("cleanup") == "passed"
        and proof.get("passed_checks") == derived
        and set(derived) == set(REQUIRED_SCENARIOS)
        and all(isinstance(item, dict) and item.get("status") == "passed" for item in observations.values())
    )
