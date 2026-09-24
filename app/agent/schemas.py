"""Structured agent schemas.

The model never calls a function: every turn returns one validated
:class:`AgentDecision`, and plans are structured step lists serialized to YAML
for user editing.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

import yaml
from pydantic import BaseModel, Field, TypeAdapter


class ShellAction(BaseModel):
    """Run a shell command through the gated pipeline."""

    kind: Literal["shell"] = "shell"
    command: str
    purpose: str
    timeout_seconds: int = 120


class HttpAction(BaseModel):
    """Bounded, read-only HTTP discovery with a deterministic policy decision."""

    kind: Literal["http"] = "http"
    url: str
    method: Literal["GET", "HEAD"] = "GET"
    purpose: str
    timeout_seconds: int = Field(default=15, ge=1, le=30)


class WriteFileAction(BaseModel):
    """Save a small source or notes file in this engagement's private workspace."""

    kind: Literal["write_file"] = "write_file"
    name: str
    content: str
    purpose: str


class ReadFileAction(BaseModel):
    """Read one source or notes file from this engagement's workspace."""

    kind: Literal["read_file"] = "read_file"
    name: str


class RunScriptAction(BaseModel):
    """Request operator approval to run one saved Python or shell script offline."""

    kind: Literal["run_script"] = "run_script"
    name: str
    purpose: str
    timeout_seconds: int = Field(default=30, ge=1, le=120)


OutcomeStatus = Literal["pass", "na", "skipped", "blocked", "error"]


class RecordTestAction(BaseModel):
    """Conclude the current framework test with an honest outcome.

    ``pass`` means the test was executed and cleared; ``na`` means the class does
    not apply to this target (a reason is required in ``notes``).
    """

    kind: Literal["record_test"] = "record_test"
    test_ref: str
    status: OutcomeStatus
    notes: str
    evidence_id: int | None = None


class FindingAction(BaseModel):
    """Record a confirmed finding; the linked test is marked failed."""

    kind: Literal["record_finding"] = "record_finding"
    title: str
    severity: Literal["critical", "high", "medium", "low", "info"]
    target: str
    description: str
    impact: str
    remediation: str | None = None
    test_ref: str | None = None
    evidence_id: int | None = None


class AskUserAction(BaseModel):
    """Ask the user a question and wait for the answer."""

    kind: Literal["ask_user"] = "ask_user"
    question: str


class FinishAction(BaseModel):
    """End the current execution loop."""

    kind: Literal["finish"] = "finish"
    summary: str


Action = Annotated[
    Union[ShellAction, HttpAction, WriteFileAction, ReadFileAction, RunScriptAction, RecordTestAction, FindingAction, AskUserAction, FinishAction],
    Field(discriminator="kind"),
]

_ACTION_ADAPTER: TypeAdapter[Action] = TypeAdapter(Action)


class AgentDecision(BaseModel):
    """One executor turn: optional narration plus exactly one action."""

    say: str | None = None
    hypothesis: str | None = None
    expected_signal: str | None = None
    unresolved_questions: list[str] = Field(default_factory=list)
    next_proposed_step: str | None = None
    checkpoint: Literal["continue", "change_course", "ask_operator", "conclude"] = "continue"
    action: Action


class PlanReference(BaseModel):
    """One source a plan cites, with a stable, versioned link where available.

    Specific framework identifiers (WSTG, CWE, ATT&CK) belong on the steps that
    use them; this list names the source documents themselves so the plan can be
    verified against published method.
    """

    label: str
    url: str | None = None


class PlanStep(BaseModel):
    """One concrete, executable, evidence-producing step in a plan."""

    ordinal: int
    title: str
    purpose: str
    command: str = ""
    http_url: str | None = None
    http_method: Literal["GET", "HEAD"] = "GET"
    target: str | None = None
    expected_info: str | None = None
    timeout_seconds: int = 120
    refs: list[str] = Field(default_factory=list)


Severity = Literal["critical", "high", "medium", "low"]


class PlanDocument(BaseModel):
    """The professional document body shared by research and testing plans.

    Objective, background, named methodology and versions, assumptions, explicit
    exclusions, and cited references. It carries no test list of its own.
    """

    title: str
    summary: str
    objective: str
    background: str
    methodology: str
    assumptions: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    references: list[PlanReference] = Field(default_factory=list)


class ResearchPlan(PlanDocument):
    """A research plan: reconnaissance grounded in a named method."""

    steps: list[PlanStep]


class TestingPlan(PlanDocument):
    """A commitment to execute the framework, not a list of chosen tests.

    The work list is the materialised framework catalog; the plan states which
    tiers are run and how the document is executed.
    """

    framework: str = "WSTG"
    framework_version: str = "4.2"
    tiers_in_scope: list[Severity] = Field(default_factory=lambda: ["critical", "high", "medium", "low"])


Plan = Union[ResearchPlan, TestingPlan]


class ScopeDraftTarget(BaseModel):
    """One target the onboarding conversation has captured."""

    kind: Literal["domain", "wildcard", "cidr", "ip", "url"]
    value: str
    criticality: str = "medium"
    note: str | None = None


class ScopeDraft(BaseModel):
    """The onboarding agent's running understanding of the engagement scope."""

    name: str | None = None
    default_criticality: str = "medium"
    rate_limit_rps: float | None = None
    targets: list[ScopeDraftTarget] = Field(default_factory=list)
    excluded: list[ScopeDraftTarget] = Field(default_factory=list)


class OnboardingTurn(BaseModel):
    """One onboarding chat turn: a message plus the updated scope draft."""

    say: str
    draft: ScopeDraft
    ready: bool = False


class DiscussTurnOutput(BaseModel):
    """Conversational guidance, explanation, or response intended for the Discuss panel."""

    say: str = Field(description="Conversational narrative, explanations, rationale, answers to questions, or debrief.")
    intent: Literal["chat", "instruction", "debrief", "plan_review"] = "chat"
    guidance: str | None = Field(default=None, description="Optional direction or guidance promoted to the agent or planner.")
    action_trigger: Literal["none", "research", "test", "stop", "repeat", "rerun", "status", "scope"] = Field(
        default="none",
        description="Action trigger requested by the user: 'research', 'test', 'stop', 'repeat', 'rerun', 'status', 'scope', or 'none'.",
    )
    test_limit: int | None = Field(
        default=None,
        description="When action_trigger is 'test', number of tests to execute in this slice (e.g. 1, 5, 10). None means full matrix.",
    )
    test_refs: list[str] | None = Field(
        default=None,
        description="When action_trigger is 'test' or 'repeat', specific test IDs or categories to run (e.g. ['WSTG-INPV-01', 'INPV']). None means all in scope.",
    )


class AgentTurnOutput(BaseModel):
    """Tactical tool action intended for the Agent execution engine on the left."""

    action: Action | None = Field(default=None, description="Concrete tool action to execute, or None if purely conversational.")
    summary: str | None = Field(default=None, description="Short summary for the agent activity card.")


class UnifiedTurn(BaseModel):
    """Unified model turn covering both panels simultaneously."""

    discuss: DiscussTurnOutput | None = None
    agent: AgentTurnOutput | None = None


def action_to_json(action: Action) -> dict:
    """Serialize an action to a JSON-safe mapping."""
    return action.model_dump(mode="json")


def action_from_json(data: dict) -> Action:
    """Validate a stored action mapping back into an action object."""
    return _ACTION_ADAPTER.validate_python(data)


def plan_to_yaml(plan: Plan) -> str:
    """Serialize a plan to YAML for editor round-tripping."""
    return yaml.safe_dump(plan.model_dump(mode="json"), sort_keys=False, allow_unicode=True)


def plan_from_yaml(text: str, model_cls: type[Plan]) -> Plan:
    """Parse and validate a plan from YAML, raising ``ValidationError`` on bad input."""
    data = yaml.safe_load(text)
    return model_cls.model_validate(data)


def shell_step_rows(plan: ResearchPlan) -> list[dict]:
    """Map research steps to stored typed HTTP or reviewed shell actions."""
    rows: list[dict] = []
    for step in plan.steps:
        if step.http_url:
            action = HttpAction(url=step.http_url, method=step.http_method, purpose=step.purpose, timeout_seconds=min(step.timeout_seconds, 30))
        elif step.command:
            action = ShellAction(command=step.command, purpose=step.purpose, timeout_seconds=step.timeout_seconds)
        else:
            raise ValueError(f"Plan step {step.ordinal} has no executable action")
        rows.append(
            {
                "ordinal": step.ordinal,
                "title": step.title,
                "purpose": step.purpose,
                "action_kind": action.kind,
                "action_json": action_to_json(action),
                "target": step.target,
                "expected_info": step.expected_info,
            }
        )
    return rows
