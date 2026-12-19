"""Structured LLM test planning for M7.

The planner is deliberately narrow: it turns an already validated API
contract and test context into a ``TestPlan``. It does not emit executable
code, call the target API, or receive credential values.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api_test_agent.context import TestContext
from api_test_agent.generation.planner_template import plan_from_contract
from api_test_agent.models import APIContract, TestPlan


class PlanningAgentError(RuntimeError):
    """Raised when the LLM planner cannot produce a valid TestPlan."""


class PlanningContext(BaseModel):
    """Sanitized, compact input shown to the planning model."""

    model_config = ConfigDict(extra="forbid")

    contract_ref: str
    title: str
    version: str
    base_url: str
    load_profile_name: str
    load_profile: dict[str, Any]
    endpoints: list[dict[str, Any]]
    security_schemes: list[dict[str, Any]]
    warnings: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class ProviderUsage:
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class PlannerResult:
    plan: TestPlan
    usage: ProviderUsage
    model: str


class Planner(Protocol):
    """Provider-neutral interface for a structured test planner."""

    def plan(
        self,
        contract: APIContract,
        context: TestContext,
    ) -> PlannerResult:
        ...


def _model_dump(model) -> dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump(mode="json")
    return dict(model)


def build_planning_context(
    contract: APIContract,
    context: TestContext,
) -> PlanningContext:
    """Build the compact prompt payload without credentials or raw secrets."""

    resolved_by_id = {
        item.endpoint.endpoint_id: item
        for item in context.endpoints
    }

    endpoints: list[dict[str, Any]] = []
    for endpoint in contract.endpoints:
        resolved = resolved_by_id.get(endpoint.endpoint_id)
        endpoints.append(
            {
                "endpoint_id": endpoint.endpoint_id,
                "method": endpoint.method.value,
                "path": endpoint.path,
                "summary": endpoint.summary,
                "parameters": [
                    {
                        "name": parameter.name,
                        "location": parameter.location.value,
                        "required": parameter.required,
                        "schema": parameter.schema.raw,
                        "example": parameter.example,
                    }
                    for parameter in endpoint.parameters
                ],
                "request_body": _model_dump(endpoint.request_body)
                if endpoint.request_body is not None
                else None,
                "responses": [
                    {
                        "status_code": response.status_code,
                        "description": response.description,
                        "content_type": response.content_type,
                        "schema": response.schema.raw
                        if response.schema is not None
                        else None,
                    }
                    for response in endpoint.responses
                ],
                "security": endpoint.security.model_dump(mode="json"),
                "thresholds": resolved.thresholds.model_dump(mode="json")
                if resolved is not None
                else None,
                "threshold_source": resolved.threshold_source
                if resolved is not None
                else None,
            }
        )

    return PlanningContext(
        contract_ref=context.contract_ref,
        title=contract.title,
        version=contract.version,
        base_url=context.base_url,
        load_profile_name=context.load_profile_name,
        load_profile=context.load_profile.model_dump(mode="json"),
        endpoints=endpoints,
        security_schemes=[
            scheme.model_dump(mode="json")
            for scheme in contract.security_schemes
        ],
        warnings=list(context.warnings),
    )


def _system_prompt() -> str:
    return """You are an API test planning agent.

Return only one JSON TestPlan matching the supplied JSON schema. Do not
return Markdown, code fences, pytest code, JMeter XML, credentials, or prose
outside the JSON object.

Plan useful, executable REST API test cases from the supplied contract and
context. Cover functional, negative, boundary, and performance cases where
they make sense. Use the real endpoint_id values. Use example values when
available and otherwise follow the declared schema.

Every planned test's inputs must be a two-level object:
{
  "path": {"parameter_name": "value"},
  "query": {"parameter_name": "value"},
  "header": {"header_name": "value"},
  "cookie": {"cookie_name": "value"},
  "body": {"field": "value"}
}
Omit empty locations. Never put parameter names directly at the top level of
inputs.

Security semantics:
- security: [] means no authentication.
- One security requirement in the plan selects one valid OpenAPI
  requirement group.
- A group with multiple schemes means all of those schemes are required
  together (AND).
- Multiple requirement groups are alternatives (OR); select a valid
  alternative you can plan and, when useful, plan separate cases for
  separate alternatives.
- Never place credentials in inputs, descriptions, or any field.
- If an endpoint has multiple authentication alternatives, do not pretend
  that one scheme is the only valid scheme; use the group structure.

Keep test_id values unique. Use only these assertion kinds:
status_code, status_class, schema, latency, error_rate.
"""


def _plan_schema() -> dict[str, Any]:
    """Return a Pydantic schema suitable for a strict provider response."""

    schema = TestPlan.model_json_schema()
    schema["title"] = "TestPlan"
    return schema


def validate_generated_plan(
    plan: TestPlan,
    contract: APIContract,
) -> TestPlan:
    """Validate plan invariants against the source contract."""

    endpoints = {
        endpoint.endpoint_id: endpoint
        for endpoint in contract.endpoints
    }
    schemes = {
        scheme.name
        for scheme in contract.security_schemes
    }
    seen_ids: set[str] = set()

    for test in plan.tests:
        if test.test_id in seen_ids:
            raise PlanningAgentError(
                f"Duplicate planned test_id: {test.test_id!r}"
            )
        seen_ids.add(test.test_id)

        endpoint = endpoints.get(test.endpoint_id)
        if endpoint is None:
            raise PlanningAgentError(
                f"Test {test.test_id!r} references unknown endpoint "
                f"{test.endpoint_id!r}"
            )

        if not endpoint.security.required and test.security:
            raise PlanningAgentError(
                f"Public endpoint {test.endpoint_id!r} has a test with "
                "selected security requirements"
            )

        if test.requires_auth:
            allowed_groups = {
                frozenset(
                    (scheme.name, tuple(scheme.scopes))
                    for scheme in requirement.schemes
                )
                for requirement in endpoint.security.requirements
            }
            selected_groups = {
                frozenset(
                    (scheme.name, tuple(scheme.scopes))
                    for scheme in requirement.schemes
                )
                for requirement in test.security
            }
            if not selected_groups or not selected_groups <= allowed_groups:
                raise PlanningAgentError(
                    f"Test {test.test_id!r} selects a security requirement "
                    f"that is not valid for endpoint {test.endpoint_id!r}"
                )

        for requirement in test.security:
            for scheme in requirement.schemes:
                if scheme.name not in schemes:
                    raise PlanningAgentError(
                        f"Test {test.test_id!r} references unknown "
                        f"security scheme {scheme.name!r}"
                    )

    return plan


class ChatCompletionsPlanner:
    """Provider adapter for an OpenAI-compatible chat-completions API."""

    def __init__(
        self,
        *,
        provider_name: str,
        default_model: str,
        default_base_url: str,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key_env: str | None = None,
        base_url_env: str | None = None,
        model_env: str | None = None,
        timeout_seconds: float = 120.0,
        temperature: float = 0.0,
    ) -> None:
        self.provider_name = provider_name
        self._api_key = (
            api_key
            or (os.environ.get(api_key_env) if api_key_env else None)
        )
        self.model = (
            model
            or (os.environ.get(model_env) if model_env else None)
            or default_model
        )
        self.base_url = (
            base_url
            or (os.environ.get(base_url_env) if base_url_env else None)
            or default_base_url
        ).rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self._api_key_env = api_key_env

    def plan(
        self,
        contract: APIContract,
        context: TestContext,
    ) -> PlannerResult:
        if not self._api_key:
            env_hint = (
                f" ({self._api_key_env})" if self._api_key_env else ""
            )
            raise PlanningAgentError(
                f"{self.provider_name} API key is not configured{env_hint}"
            )

        messages = [
            {"role": "system", "content": _system_prompt()},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "planning_context": build_planning_context(
                            contract,
                            context,
                        ).model_dump(mode="json"),
                        "test_plan_json_schema": _plan_schema(),
                    },
                    ensure_ascii=False,
                ),
            },
        ]

        body = self._request_completion(messages)
        model = body.get("model") or self.model

        try:
            content = self._extract_content(body)
            plan = TestPlan.model_validate_json(content)
            plan = validate_generated_plan(plan, contract)
        except (ValidationError, ValueError) as exc:
            raise PlanningAgentError(
                f"{self.provider_name} returned an invalid TestPlan: {exc}"
            ) from exc

        usage = body.get("usage") or {}
        return PlannerResult(
            plan=plan,
            model=model,
            usage=ProviderUsage(
                model_calls=1,
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
            ),
        )

    def _extract_content(self, body: dict[str, Any]) -> str:
        content = (
            body.get("choices", [{}])[0]
            .get("message", {})
            .get("content")
        )
        if not isinstance(content, str) or not content.strip():
            raise PlanningAgentError(
                f"{self.provider_name} response did not contain "
                "message content"
            )
        return content

    def _request_completion(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "stream": False,
            "response_format": {"type": "json_object"},
            "messages": messages,
        }

        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=self.timeout_seconds,
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise PlanningAgentError(
                f"{self.provider_name} returned HTTP {exc.code}: {detail}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise PlanningAgentError(
                f"{self.provider_name} request failed: {exc}"
            ) from exc


class DeepSeekPlanner(ChatCompletionsPlanner):
    """Default DeepSeek adapter using its OpenAI-compatible endpoint."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 120.0,
        temperature: float = 0.0,
    ) -> None:
        super().__init__(
            provider_name="DeepSeek",
            default_model="deepseek-flash",
            default_base_url="https://api.deepseek.com",
            api_key=api_key,
            model=model,
            base_url=base_url,
            api_key_env="DEEPSEEK_API_KEY",
            base_url_env="DEEPSEEK_BASE_URL",
            model_env="DEEPSEEK_MODEL",
            timeout_seconds=timeout_seconds,
            temperature=temperature,
        )


def plan_from_agent(
    contract: APIContract,
    context: TestContext,
    *,
    planner: Planner | None = None,
    fallback_on_error: bool = False,
) -> tuple[TestPlan, ProviderUsage, str]:
    """Run the LLM planner, optionally using the deterministic fallback."""

    selected = planner or DeepSeekPlanner()
    try:
        result = selected.plan(contract, context)
        return result.plan, result.usage, result.model
    except PlanningAgentError:
        if not fallback_on_error:
            raise
        fallback = plan_from_contract(contract, context)
        return fallback, ProviderUsage(), "template-fallback"
