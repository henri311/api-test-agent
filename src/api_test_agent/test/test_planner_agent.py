from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import pytest

from api_test_agent.context import build_test_context
from api_test_agent.models import (
    PlannedTest,
    TestPlan,
    load_test_context,
)
from api_test_agent.parsers import load_contract
from api_test_agent.planner.agent import (
    ChatCompletionsPlanner,
    DeepSeekPlanner,
    PlanningAgentError,
    ProviderUsage,
    PlannerResult,
    build_planning_context,
    plan_from_agent,
    validate_generated_plan,
)


ROOT = Path(__file__).resolve().parents[1]
OPENAPI = ROOT / "examples" / "hk_passenger_openapi.yaml"
CONTEXT = ROOT / "examples" / "hk_passenger_test_context.yaml"


@pytest.fixture(scope="module")
def contract():
    return load_contract(OPENAPI)


@pytest.fixture(scope="module")
def context(contract):
    return build_test_context(contract, load_test_context(CONTEXT))


def _response(content: str, *, model: str = "deepseek-flash") -> dict:
    return {
        "model": model,
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 7,
        },
    }


def _valid_plan_json(contract) -> str:
    return TestPlan(
        plan_id="plan-test",
        contract_ref=contract.source.content_hash or contract.title,
        tests=[],
    ).model_dump_json()


def _invalid_plan_json(contract) -> str:
    return json.dumps(
        {
            "plan_id": "bad-plan",
            "contract_ref": contract.source.content_hash or contract.title,
            "tests": [
                {
                    "test_id": "bad-test",
                    "endpoint_id": "notAnEndpoint",
                    "category": "functional",
                    "description": "invalid endpoint",
                }
            ],
        }
    )


def _planner(monkeypatch, responses):
    planner = ChatCompletionsPlanner(
        provider_name="FakeProvider",
        default_model="fake-model",
        default_base_url="https://example.invalid",
        api_key="fake-key",
    )
    calls = []

    def fake_request(messages):
        calls.append(messages)
        return responses.pop(0)

    monkeypatch.setattr(planner, "_request_completion", fake_request)
    return planner, calls


def test_build_planning_context_is_compact_and_sanitised(
    contract,
    context,
) -> None:
    planning = build_planning_context(contract, context)

    assert planning.contract_ref == context.contract_ref
    assert planning.title == contract.title
    assert len(planning.endpoints) == len(contract.endpoints)
    assert planning.load_profile_name == context.load_profile_name
    assert planning.security_schemes == []
    assert "secret" not in planning.model_dump_json().lower()
    assert "api_key" not in planning.model_dump_json().lower()


def test_chat_completions_planner_returns_usage_and_model(
    monkeypatch,
    contract,
    context,
) -> None:
    planner, calls = _planner(
        monkeypatch,
        [_response(_valid_plan_json(contract), model="returned-model")],
    )

    result = planner.plan(contract, context)

    assert result.model == "returned-model"
    assert result.usage == ProviderUsage(
        model_calls=1,
        input_tokens=12,
        output_tokens=7,
    )
    assert len(calls) == 1
    assert calls[0][0]["role"] == "system"
    user_payload = json.loads(calls[0][1]["content"])
    assert "planning_context" in user_payload
    assert "test_plan_json_schema" in user_payload


def test_chat_completions_planner_rejects_invalid_contract_reference(
    monkeypatch,
    contract,
    context,
) -> None:
    planner, _ = _planner(
        monkeypatch,
        [_response(_invalid_plan_json(contract))],
    )

    with pytest.raises(
        PlanningAgentError,
        match="unknown endpoint",
    ):
        planner.plan(contract, context)


def test_chat_completions_planner_rejects_missing_content(
    monkeypatch,
    contract,
    context,
) -> None:
    planner, _ = _planner(
        monkeypatch,
        [{"choices": [{"message": {}}], "usage": {}}],
    )

    with pytest.raises(
        PlanningAgentError,
        match="did not contain message content",
    ):
        planner.plan(contract, context)


def test_chat_completions_planner_requires_api_key(
    contract,
    context,
) -> None:
    planner = ChatCompletionsPlanner(
        provider_name="FakeProvider",
        default_model="fake-model",
        default_base_url="https://example.invalid",
    )

    with pytest.raises(
        PlanningAgentError,
        match="API key is not configured",
    ):
        planner.plan(contract, context)


def test_deepseek_is_the_default_provider() -> None:
    planner = DeepSeekPlanner(api_key="test-key")

    assert planner.provider_name == "DeepSeek"
    assert planner.model == "deepseek-flash"
    assert planner.base_url == "https://api.deepseek.com"


def test_deepseek_model_can_be_overridden() -> None:
    planner = DeepSeekPlanner(
        api_key="test-key",
        model="deepseek-v4-pro",
    )

    assert planner.model == "deepseek-v4-pro"


def test_plan_from_agent_accepts_provider_neutral_planner(
    monkeypatch,
    contract,
    context,
) -> None:
    class FakePlanner:
        def plan(self, contract, context):
            return PlannerResult(
                plan=TestPlan(
                    plan_id="fake",
                    contract_ref=context.contract_ref,
                    tests=[],
                ),
                usage=ProviderUsage(
                    model_calls=1,
                    input_tokens=3,
                    output_tokens=4,
                ),
                model="fake-model",
            )

    plan, usage, model = plan_from_agent(
        contract,
        context,
        planner=FakePlanner(),
    )

    assert plan.plan_id == "fake"
    assert usage.model_calls == 1
    assert model == "fake-model"


def test_plan_from_agent_uses_template_fallback(
    monkeypatch,
    contract,
    context,
) -> None:
    planner = ChatCompletionsPlanner(
        provider_name="FakeProvider",
        default_model="fake-model",
        default_base_url="https://example.invalid",
        api_key="fake-key",
    )

    def fail(messages):
        return _response(_invalid_plan_json(contract))

    monkeypatch.setattr(planner, "_request_completion", fail)

    plan, usage, model = plan_from_agent(
        contract,
        context,
        planner=planner,
        fallback_on_error=True,
    )

    assert plan.tests
    assert usage.model_calls == 0
    assert model == "template-fallback"


def test_validate_generated_plan_rejects_duplicate_test_ids(contract) -> None:
    test = PlannedTest(
        test_id="duplicate",
        endpoint_id=contract.endpoints[0].endpoint_id,
        category="functional",
        description="duplicate",
    )
    plan = TestPlan(
        plan_id="duplicate-plan",
        contract_ref=contract.source.content_hash or contract.title,
        tests=[test, test],
    )

    with pytest.raises(PlanningAgentError, match="Duplicate planned test_id"):
        validate_generated_plan(plan, contract)


def test_validate_generated_plan_rejects_unknown_scheme(contract) -> None:
    test = PlannedTest(
        test_id="unknown-scheme",
        endpoint_id=contract.endpoints[0].endpoint_id,
        category="functional",
        description="unknown scheme",
        requires_auth=True,
        security=[
            {
                "schemes": [
                    {
                        "name": "missingScheme",
                        "scopes": [],
                    }
                ]
            }
        ],
    )
    plan = TestPlan(
        plan_id="unknown-scheme-plan",
        contract_ref=contract.source.content_hash or contract.title,
        tests=[test],
    )

    with pytest.raises(
        PlanningAgentError,
        match="security requirement",
    ):
        validate_generated_plan(plan, contract)


def test_http_error_is_wrapped_without_leaking_the_key(
    monkeypatch,
    contract,
    context,
) -> None:
    planner = ChatCompletionsPlanner(
        provider_name="FakeProvider",
        default_model="fake-model",
        default_base_url="https://example.invalid",
        api_key="very-secret-key",
    )

    def raise_http_error(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            hdrs=None,
            fp=None,
        )

    monkeypatch.setattr("urllib.request.urlopen", raise_http_error)

    with pytest.raises(PlanningAgentError, match="HTTP 401") as exc_info:
        planner.plan(contract, context)

    assert "very-secret-key" not in str(exc_info.value)
