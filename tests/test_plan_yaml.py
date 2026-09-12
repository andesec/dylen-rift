"""Plan YAML serialize -> edit -> parse -> validate round-trip."""

from __future__ import annotations

import pytest
import yaml
from pydantic import ValidationError

from app.agent.schemas import ResearchPlan, TestingPlan, plan_from_yaml, plan_to_yaml


def sample_research() -> ResearchPlan:
    """Return a small valid research plan."""
    return ResearchPlan(
        title="Research Plan — local app",
        summary="Reconnaissance for the local application.",
        objective="Establish the application surface and entry points.",
        background="A single in-scope web service on localhost.",
        methodology="OWASP WSTG v4.2 Information Gathering; PTES intelligence gathering.",
        steps=[
            {
                "ordinal": 1,
                "title": "Reachability",
                "purpose": "Confirm the target responds",
                "command": "curl -s -o /dev/null -w '%{http_code}' http://localhost:3000/",
                "target": "http://localhost:3000",
                "expected_info": "HTTP status",
                "refs": ["WSTG-INFO-02"],
            }
        ],
    )


def sample_testing() -> TestingPlan:
    """Return a small valid testing plan."""
    return TestingPlan(
        title="Testing Plan — local app",
        summary="Test login for SQL injection.",
        objective="Confirm whether the login endpoint is injectable.",
        background="Research found a JSON login endpoint at /rest/user/login.",
        methodology="OWASP WSTG v4.2; PTES phases.",
        steps=[
            {
                "ordinal": 1,
                "title": "Login bypass SQLi",
                "purpose": "Confirm authentication bypass",
                "command": "curl -s -X POST http://localhost:3000/rest/user/login -d payload.json",
                "target": "http://localhost:3000",
                "refs": ["WSTG-INPV-05", "CWE-89"],
            }
        ],
    )


@pytest.mark.parametrize("model_cls,sample", [(ResearchPlan, sample_research), (TestingPlan, sample_testing)])
def test_round_trip(model_cls, sample):
    plan = sample()
    text = plan_to_yaml(plan)
    restored = plan_from_yaml(text, model_cls)
    assert restored == plan


def test_edited_yaml_is_revalidated():
    plan = sample_research()
    data = yaml.safe_load(plan_to_yaml(plan))
    data["steps"][0]["title"] = "Edited reachability"
    restored = plan_from_yaml(yaml.safe_dump(data), ResearchPlan)
    assert restored.steps[0].title == "Edited reachability"


def test_invalid_plan_raises_validation_error():
    with pytest.raises(ValidationError):
        plan_from_yaml("summary: x\nsteps:\n  - ordinal: 1\n", ResearchPlan)


def test_malformed_yaml_raises():
    with pytest.raises(yaml.YAMLError):
        plan_from_yaml("summary: [unterminated\n", ResearchPlan)
