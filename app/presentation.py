"""Markdown and plan rendering for the Desktop engagement flow.

These helpers are pure formatting. Dynamic table cells go through ``md_cell``,
which redacts secrets and escapes pipes and newlines.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Protocol

from app.agent.executor import FINISHED_TEST_OUTCOMES
from app.agent.schemas import (
    BrowserAction,
    HttpAction,
    Plan,
    PlanStep,
    ReadEvidenceAction,
    ReadFileAction,
    ReadSkillAction,
    ResearchPlan,
    RunScriptAction,
    ShellAction,
    TestingPlan,
    WriteFileAction,
)
from app.engagement.models import ScopeDocument
from app.security.redaction import redact
from app.storage.models import FrameworkTest


class UsageView(Protocol):
    """Token counters needed to render the usage table."""

    requests: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cache_hit_ratio: float


def format_test_outcomes(counts: Counter[str], total: int) -> str:
    """Describe coverage using the same outcome categories across summaries."""
    finished = sum(counts[status] for status in FINISHED_TEST_OUTCOMES)
    pending = counts["pending"] + total - counts.total()
    return (
        f"{finished}/{total} checks finished ({counts['na']} not applicable, {counts['fail']} with findings) · "
        f"{counts['blocked']} blocked · {counts['error']} ended in error · {counts['skipped']} skipped · {pending} pending"
    )


def format_step_command(step: PlanStep) -> str:
    """Format the executable command or action description for a plan step."""
    if step.command:
        return step.command
    if step.action is not None:
        action = step.action
        if isinstance(action, ShellAction):
            return action.command
        if isinstance(action, HttpAction):
            return f"{action.method} {action.url}"
        if isinstance(action, BrowserAction):
            parts = [f"browser {action.operation}"]
            if action.url:
                parts.append(action.url)
            if action.selector:
                parts.append(f'"{action.selector}"')
            if action.value:
                parts.append(f'"{action.value}"')
            return " ".join(parts)
        if isinstance(action, ReadEvidenceAction):
            return f"read_evidence {action.evidence_id}"
        if isinstance(action, ReadSkillAction):
            return f"read_skill {action.skill_name}"
        if isinstance(action, ReadFileAction):
            return f"read_file {action.name}"
        if isinstance(action, WriteFileAction):
            return f"write_file {action.name}"
        if isinstance(action, RunScriptAction):
            return f"run_script {action.name}"
        return getattr(action, "purpose", action.kind)
    if step.http_url:
        return f"{step.http_method} {step.http_url}"
    if step.target and step.target.startswith(("http://", "https://")):
        return f"{step.http_method} {step.target}"
    return f"inspect {step.target or 'target'}"


def step_tool_name(step: PlanStep) -> str:
    """Return the primary tool name for a plan step."""
    if step.command:
        return step.command.split()[0]
    if step.action is not None:
        if isinstance(step.action, ShellAction):
            return step.action.command.split()[0] if step.action.command else "shell"
        return step.action.kind
    if step.http_url or (step.target and step.target.startswith(("http://", "https://"))):
        return "http"
    return "inspect"


def plan_document(plan: Plan, catalog: Sequence[FrameworkTest] | None = None) -> str:
    """Render a plan as a beautifully formatted Markdown document for operator review."""
    kind = "Research" if isinstance(plan, ResearchPlan) else "Testing"
    lines = [
        f"# {plan.title}",
        "",
        "> [!NOTE]",
        f"> **{kind} Plan Summary:** {plan.summary}",
        "",
        "## Executive Summary & Objective",
        f"> {plan.objective}",
        "",
        "## Methodology & Background",
        plan.methodology or plan.background,
        "",
        "---",
        "",
    ]
    if isinstance(plan, TestingPlan):
        framework_label = f"{plan.framework} v{plan.framework_version}"
        if plan.framework.upper() == "WSTG":
            framework_label = f"OWASP Web Security Testing Guide ({plan.framework} v{plan.framework_version})"

        lines += [
            "## Testing Framework & Category Coverage",
            "",
            f"This plan commits to testing against **{framework_label}**.",
            "",
        ]
        if plan.priority_refs:
            lines += [
                "### Initial Priorities",
                "",
                "These references guide the investigation order; they do not reduce framework coverage.",
                "",
                ", ".join(f"`{ref}`" for ref in plan.priority_refs),
                "",
            ]
        if plan.application_hypotheses:
            lines += ["### Application Hypotheses", ""]
            lines.extend(f"- {hypothesis}" for hypothesis in plan.application_hypotheses)
            lines.append("")
        if catalog:
            category_counts: dict[tuple[str, str, str], int] = {}
            for test in catalog:
                key = (test.framework, test.category_code, test.category)
                category_counts[key] = category_counts.get(key, 0) + 1

            lines += [
                "| Framework | Code | Category | Test Items |",
                "|:---|:---|:---|:---|",
            ]
            total_items = 0
            for (fw, code, cat_name), count in category_counts.items():
                fw_name = f"{fw} v{plan.framework_version}" if fw == plan.framework else fw
                lines.append(f"| {fw_name} | `{code}` | {cat_name} | {count} |")
                total_items += count

            lines += [
                f"| **Total** | | | **{total_items}** |",
                "",
                "> [!IMPORTANT]",
                "> Every applicable test item is resolved with concrete observations and linked evidence (pass / fail / na / skipped / blocked / error).",
                "",
                "---",
                "",
                f"### Framework Test Inventory ({len(catalog)} items)",
                "",
                "| Ref | Category | Test Title |",
                "|:---|:---|:---|",
            ]
            for test in catalog:
                lines.append(f"| `{test.test_ref}` | {test.category} | {test.title} |")
            lines += [
                "",
                "---",
                "",
            ]
        else:
            lines += [
                f"- **Framework:** {framework_label}",
                "",
                "> [!IMPORTANT]",
                "> Every applicable test item is resolved with concrete observations and linked evidence.",
                "",
                "---",
                "",
            ]
    else:
        lines += [
            "## Planned Steps Index",
            "",
            "| # | Step Title | Target | Command Tool |",
            "|:---|:---|:---|:---|",
        ]
        for step in sorted(plan.steps, key=lambda item: item.ordinal):
            cmd_tool = step_tool_name(step)
            lines.append(f"| **{step.ordinal}** | {step.title} | `{step.target or 'scope target'}` | `{cmd_tool}` |")
        lines += [
            "",
            "---",
            "",
            "## Detailed Step Execution Plan",
            "",
        ]
        for step in sorted(plan.steps, key=lambda item: item.ordinal):
            lines.append(f"### {step.ordinal}. {step.title}")
            lines.append(f"**Purpose:** {step.purpose}")
            if step.target:
                lines.append(f"**Target:** `{step.target}`")
            if step.expected_info:
                lines.append(f"**Expected Finding / Info:** {step.expected_info}")
            if step.refs:
                lines.append(f"**References:** {', '.join(step.refs)}")
            lines.append("")
            lines.append("```bash")
            lines.append(format_step_command(step))
            lines.append("```")
            lines.append("")
            lines.append("---")
            lines.append("")

    lines += [
        "## Boundaries & Constraints",
        "",
        "**Assumptions:**",
        bullet_list(plan.assumptions),
        "",
        "**Out of Scope:**",
        bullet_list(plan.out_of_scope),
        "",
        "## References",
        "",
    ]
    for ref in plan.references:
        lines.append(f"- {ref.label}" + (f" — [{ref.url}]({ref.url})" if ref.url else ""))
    if not plan.references:
        lines.append("- None cited.")
    return "\n".join(lines)


def bullet_list(items: list[str]) -> str:
    """Render a list as Markdown bullets, or a placeholder when empty."""
    if not items:
        return "- None stated."
    return "\n".join(f"- {item}" for item in items)


def session_label(session, name: str | None) -> str:
    """One-line session summary for the resume picker."""
    engagement = name or "(onboarding)"
    started = session.started_at.strftime("%Y-%m-%d %H:%M")
    return f"{engagement:<32}  ·  {started}  ·  {session.model:<20}  ·  ({session.id[:10]})"


def md_cell(value: object) -> str:
    """Redact a dynamic value and escape pipes and newlines so a GFM row stays intact."""
    text = redact("" if value is None else str(value))
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def md_table(headers: Sequence[str], rows: Sequence[Sequence[object]], *, right: frozenset[int] = frozenset()) -> str:
    """Render a GFM table. Every body cell is redacted and escaped."""
    head = "| " + " | ".join(headers) + " |"
    separators = ["---:" if index in right else "---" for index in range(len(headers))]
    body = ["| " + " | ".join(md_cell(cell) for cell in row) + " |" for row in rows]
    return "\n".join([head, "| " + " | ".join(separators) + " |", *body])


def scope_kind_label(kind: str) -> str:
    """Return the scope label for a target kind."""
    if kind == "wildcard":
        return "Subdomains"
    if kind == "domain":
        return "Domain"
    return kind


def scope_markdown(document: ScopeDocument) -> str:
    """Render authorized and excluded targets as a GFM table."""
    rows: list[list[object]] = [
        ["+", scope_kind_label(target.kind), target.value, target.criticality if target.criticality != "medium" else ""]
        for target in document.targets
    ]
    rows.extend(["-", target.kind, target.value, "excluded"] for target in document.excluded)
    if not rows:
        rows.append(["", "", "(none)", ""])
    intro = (
        f"engagement {md_cell(document.name)} · default criticality {md_cell(document.default_criticality)}"
    )
    return f"### Target scope\n\n{intro}\n\n" + md_table(["", "Kind", "Target", "Note"], rows)


def _usage_rows(usage: UsageView) -> list[tuple[str, str]]:
    """Return the usage metrics shown in the Markdown table."""
    return [
        ("Requests", str(usage.requests)),
        ("Input tokens", str(usage.input_tokens)),
        ("Output tokens", str(usage.output_tokens)),
        ("Cache-read tokens", str(usage.cache_read_tokens)),
        ("Cache-write tokens", str(usage.cache_write_tokens)),
        ("Cache-hit ratio", f"{usage.cache_hit_ratio:.1%}"),
    ]


def usage_markdown(usage: UsageView) -> str:
    """Render this run's token and cache totals as a GFM table."""
    return "### Usage (this run)\n\n" + md_table(["Metric", "Value"], _usage_rows(usage), right=frozenset({1}))


HELP_ROWS: tuple[tuple[str, str], ...] = (
    ("/research", "Plan and execute target reconnaissance"),
    ("/test", "Plan and run the framework testing matrix"),
    ("/report [path]", "Save penetration testing report to disk"),
    ("/compact", "Compact history when context grows large (500k+ tokens)"),
    ("/stop", "Call off the active testing or research pass"),
    ("/rerun", "Rerun research and testing from the beginning"),
    ("/status", "Coverage, scope, action/denial counts, phase"),
    ("/scope", "Show authorized targets"),
    ("/permissions [ask|auto|configured]", "Show or set the permission preset"),
    ("/mode [interactive|auto]", "Show or set the autonomy mode"),
    ("/model [id]", "Pick a model (and thinking level), or set one directly"),
    ("/thinking [level]", "Pick or set the thinking level"),
    ("/usage", "Tokens and cache-hit ratio for this run"),
    ("/calls [n]", "Recent LLM calls from the audit log (default 20)"),
    ("/sessions [n]", "List past sessions"),
    ("/resume <#|id>", "Resume a prior session and offer to continue its run"),
    ("/help", "Show this help"),
    ("/exit", "Exit"),
)


def help_markdown() -> str:
    """Render the command list as a GFM table."""
    return "### Commands\n\n" + md_table(["Command", "Purpose"], HELP_ROWS)


def calls_markdown(calls: Sequence[object]) -> str:
    """Render audited model calls as a GFM table."""
    headers = ["Time", "Agent", "Purpose", "Model", "Status", "In", "Out", "Cache", "ms"]
    call_rows = [
        [
            call.started_at.strftime("%H:%M:%S"),
            call.agent,
            call.purpose or "-",
            call.model,
            call.status,
            str(call.input_tokens or 0),
            str(call.output_tokens or 0),
            str(call.cache_read_tokens or 0),
            str(call.duration_ms or 0),
        ]
        for call in calls
    ]
    return f"### LLM calls (last {len(calls)})\n\n" + md_table(headers, call_rows, right=frozenset(range(5, 9)))


def sessions_markdown(rows: Sequence[tuple[object, str | None]], *, current_session_id: str) -> str:
    """Render recent sessions as a GFM table, marking the active session."""
    headers = ["#", "Session", "Engagement", "Model", "Started", "Last seen", "Status"]
    session_rows = [
        [
            index,
            session.id + (" *" if session.id == current_session_id else ""),
            name or "(onboarding)",
            session.model,
            session.started_at.strftime("%m-%d %H:%M"),
            session.last_seen_at.strftime("%m-%d %H:%M"),
            session.status,
        ]
        for index, (session, name) in enumerate(rows, start=1)
    ]
    return (
        f"### Sessions (last {len(rows)})\n\n"
        + md_table(headers, session_rows, right=frozenset({0}))
        + "\n\nResume with `/resume` (picker) or `/resume <session id>` (`*` is current)."
    )


def permissions_markdown(*, permission_mode: str, mode: str, config_path: object, policy_fingerprint: str, rule_count: int) -> str:
    """Render the current permission preset and configuration location."""
    rule_line = f"\n\n**Configured action rules:** {md_cell(rule_count)}" if rule_count else ""
    return (
        "### Permissions\n\n"
        f"**Permission preset:** `{md_cell(permission_mode)}` · **Mode:** `{md_cell(mode)}`\n\n"
        "Approval rules are stored in engagement.yaml. In auto mode, only configured automatic HTTP methods and bounded DNS lookups run without individual review. Browser state changes and scripts ask unless an exact rule allows them."
        f"{rule_line}\n\n"
        f"**Configuration:** `{md_cell(config_path)}`\n\n"
        f"**Policy version:** `{md_cell(policy_fingerprint)}`"
    )


def coverage_markdown(records: Sequence[object]) -> str:
    """Render saved coverage records as a GFM table."""
    headers = ["Status", "Target", "Phase", "Reason"]
    rows = [
        [record.status, record.target, record.phase, record.reason[:80]]
        for record in records
    ] or [["(none)", "-", "-", "-"]]
    return "### Coverage\n\n" + md_table(headers, rows)


def matrix_markdown(framework: str, version: str, catalog: Sequence[FrameworkTest], outcomes: dict[str, str]) -> str:
    """Render one framework catalog as a per-section outcome table."""
    statuses = ("pass", "fail", "na", "skipped", "blocked", "error", "pending")
    sections: list[str] = []
    section_labels: dict[str, str] = {}
    counts: dict[str, dict[str, int]] = {}
    for test in catalog:
        sec_key = test.category_code or test.category
        if sec_key not in sections:
            sections.append(sec_key)
            code_short = sec_key.replace("WSTG-", "")
            cat_name = test.category.replace(" Testing", "").replace("Testing for ", "").replace(" Management Management", " Management")
            section_labels[sec_key] = f"{code_short} · {cat_name}"
        bucket = counts.setdefault(sec_key, {name: 0 for name in statuses})
        bucket[outcomes.get(test.test_ref, "pending")] += 1
    headers = ["Section", *[name.capitalize() for name in statuses]]
    matrix_rows = [
        [section_labels[sec], *[counts[sec][name] for name in statuses]]
        for sec in sections
    ]
    matrix_rows.append(["Total", *[sum(counts[sec][name] for sec in sections) for name in statuses]])
    return (
        f"### Framework matrix — {md_cell(framework)} v{md_cell(version)}\n\n"
        + md_table(headers, matrix_rows, right=frozenset(range(1, len(headers))))
    )


def plan_progress(kind: str, plan_row: object | None, steps: Sequence[object]) -> str:
    """Render one plan's progress line."""
    if plan_row is None:
        return f"{kind} plan: none\n"
    done = sum(1 for step in steps if step.status == "done")
    return f"{kind} plan: v{plan_row.version} · {done}/{len(steps)} steps done · {plan_row.status}\n"
