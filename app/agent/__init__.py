"""Agent layer: schemas, deps, prompts, and the planner/executor roles."""

from __future__ import annotations

from app.agent.deps import AgentDeps, build_agent, output_spec, record_usage
from app.agent.executor import ExecutionSummary, MatrixSummary, build_executor_agent, execute_plan, run_test_matrix
from app.agent.onboarding import build_onboarding_agent, draft_to_document
from app.agent.research import build_research_agent, generate_research_plan
from app.agent.schemas import (
    AgentDecision,
    AskUserAction,
    FindingAction,
    FinishAction,
    RecordTestAction,
    ResearchPlan,
    ShellAction,
    TestingPlan,
    action_from_json,
    action_to_json,
    plan_from_yaml,
    plan_to_yaml,
    shell_step_rows,
)
from app.agent.testing import build_test_agent, generate_testing_plan

__all__ = [
    "AgentDecision",
    "AgentDeps",
    "AskUserAction",
    "ExecutionSummary",
    "FindingAction",
    "FinishAction",
    "MatrixSummary",
    "RecordTestAction",
    "ResearchPlan",
    "ShellAction",
    "TestingPlan",
    "action_from_json",
    "action_to_json",
    "build_agent",
    "build_executor_agent",
    "build_onboarding_agent",
    "build_research_agent",
    "build_test_agent",
    "draft_to_document",
    "execute_plan",
    "generate_research_plan",
    "generate_testing_plan",
    "output_spec",
    "plan_from_yaml",
    "plan_to_yaml",
    "record_usage",
    "run_test_matrix",
    "shell_step_rows",
]
