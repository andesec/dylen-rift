"""Pentest report Markdown and file persistence."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from app.agent.executor import FINISHED_TEST_OUTCOMES
from app.engagement.models import ScopeDocument
from app.storage.session_dir import secure_file


def build_report_markdown(*, engagement_name: str, session_id: str, scope_document: ScopeDocument, observations: Sequence[str], coverage_rows: Sequence[Mapping[str, object]], findings: Sequence[object], testing_recorded: bool) -> str:
    """Build the session report without overstating work that was not recorded."""
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    counts = Counter(row["status"] for row in coverage_rows)
    finished = sum(counts[status] for status in FINISHED_TEST_OUTCOMES)
    if not testing_recorded:
        testing_summary = "No testing was recorded for this session."
    elif coverage_rows and finished == len(coverage_rows):
        testing_summary = "Testing was completed for the selected framework tiers."
    else:
        testing_summary = "Testing coverage is incomplete for the selected framework tiers."

    lines: list[str] = [
        f"# Penetration Testing Report & Executive Debrief — {engagement_name}",
        "",
        f"**Generated**: {now_utc}  ",
        f"**Session ID**: `{session_id}`  ",
        f"**Environment Criticality**: `{scope_document.default_criticality.upper()}`  ",
        "",
        "---",
        "",
        "## 1. Executive Summary & Scope",
        "",
        testing_summary,
        "",
        "### Authorized In-Scope Targets",
        "",
        "| Kind | Target | Criticality |",
        "|---|---|---|",
    ]

    for entry in scope_document.allowed_entries():
        lines.append(f"| `{entry.kind}` | `{entry.value}` | `{entry.criticality}` |")

    if scope_document.excluded_entries():
        lines.extend(["", "### Explicit Exclusions", ""])
        for entry in scope_document.excluded_entries():
            lines.append(f"- `{entry.kind}`: `{entry.value}` (Excluded)")

    lines.extend([
        "",
        "---",
        "",
        "## 2. Infrastructure Topography & Reconnaissance Profile",
        "",
    ])

    if observations:
        lines.append("### Key Reconnaissance Observations")
        lines.append("")
        for item in observations:
            lines.append(f"- {item.strip()}")
        lines.append("")
    else:
        lines.append("No separate reconnaissance observations were recorded in this session.\n")

    lines.extend([
        "---",
        "",
        "## 3. Security Testing Matrix & Framework Coverage",
        "",
        f"- **Framework tests in scope**: `{len(coverage_rows)}`",
        f"- **Clean / Passed**: `{counts['pass']}`",
        f"- **Confirmed finding**: `{counts['fail']}`",
        f"- **Not applicable**: `{counts['na']}`",
        f"- **Unresolved / pending**: `{counts['pending']}`",
        f"- **Operator skipped**: `{counts['skipped']}`",
        f"- **Blocked by controls**: `{counts['blocked']}`",
        f"- **Technical errors**: `{counts['error']}`",
        "",
    ])

    if coverage_rows:
        lines.extend([
            "### Detailed Framework Test Outcomes",
            "",
            "| Test Reference | Status | Evidence | Technical Notes |",
            "|---|---|---|---|",
        ])
        for row in coverage_rows:
            notes_clean = (row["notes"] or "").replace("|", "\\|").replace("\n", " ")
            evidence_label = f"#{row['evidence_id']}" if row["evidence_id"] is not None else "—"
            lines.append(f"| `{row['ref']}` | `{row['status']}` | {evidence_label} | {notes_clean} |")
        lines.append("")

    lines.extend([
        "---",
        "",
        f"## 4. Confirmed Vulnerability Findings ({len(findings)})",
        "",
    ])

    if findings:
        for finding in findings:
            sev_str = str(finding.severity or "info").upper()
            evidence_labels = ", ".join(f"`#{evidence_id}`" for evidence_id in finding.evidence_ids)
            lines.extend([
                f"### [{sev_str}] {finding.title}",
                "",
                f"- **Target**: `{finding.target}`",
                f"- **Severity**: **{sev_str}**",
                f"- **Evidence IDs**: {evidence_labels or 'None recorded'}",
                "",
                "#### Technical Description & Proof",
                f"{finding.description}",
                "",
                "#### Impact",
                f"{finding.impact}",
                "",
            ])
            if finding.remediation:
                lines.extend([
                    "#### Root-Cause Remediation",
                    f"{finding.remediation}",
                    "",
                ])
            lines.append("---")
            lines.append("")
    else:
        lines.append("No confirmed findings were recorded for this session.\n")

    lines.extend([
        "## 5. Epistemic Classification & Strategic Recommendations",
        "",
        "- **Evidence**: Confirmed findings cite evidence. Pending, skipped, blocked, and error rows remain separate; an empty evidence cell means no capture is linked to that outcome.",
        "- **Hypotheses & Next Steps**: Unverified surfaces and deferred framework categories should be scheduled for future test passes or verified with provisioned role credentials.",
        "",
    ])
    return "\n".join(lines)


def write_report_file(report_path: Path, content: str) -> None:
    """Write the report and restrict it to the owning user."""
    with open(report_path, "w", encoding="utf-8") as handle:
        handle.write(content)
    secure_file(report_path)
