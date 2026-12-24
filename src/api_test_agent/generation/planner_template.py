"""Deterministic, template-based test planning.

No LLM is involved. Every case is produced by a rule that can be traced
back to a field in the contract or the test context:

* a positive case per endpoint, using each parameter's example or a
  value synthesised from its schema;
* a negative case per typed parameter, violating its type;
* boundary cases for parameters that declare a minimum or maximum;
* a negative case for each required parameter, omitting it;
* one performance case per endpoint, when the context has a load profile.

The output is tool-neutral: nothing here mentions pytest or JMeter.
"""

from __future__ import annotations

from typing import Any

from api_test_agent.context import TestContext
from api_test_agent.models import (
    EndpointCard,
    Parameter,
    ParameterLocation,
    SecurityRequirement,
    TestCategory,
)
from api_test_agent.models.test_plan import (
    Assertion,
    ErrorRateAssertion,
    LatencyAssertion,
    PlannedTest,
    StatusClassAssertion,
    StatusCodeAssertion,
    TestPlan,
)


_SUCCESS_PREFIX = "2"
_CLIENT_ERROR_PREFIX = "4"


def _response_codes(endpoint: EndpointCard) -> list[str]:
    return [response.status_code for response in endpoint.responses]


def _expected_status(endpoint: EndpointCard, prefix: str) -> tuple[str, bool]:
    """Resolve the expected status for a response class.

    Returns ``(value, is_exact)``. An explicit code is preferred; a
    wildcard such as ``4XX`` applies when no explicit code matches.
    """

    for code in _response_codes(endpoint):
        if code.startswith(prefix) and "X" not in code.upper():
            return code, True

    for code in _response_codes(endpoint):
        if code.upper() == f"{prefix}XX":
            return prefix, False

    return prefix, False


def _status_assertion(
    endpoint: EndpointCard,
    prefix: str,
) -> StatusCodeAssertion | StatusClassAssertion:
    value, is_exact = _expected_status(endpoint, prefix)

    if is_exact:
        return StatusCodeAssertion(
            expected=int(value),
            detail=f"{endpoint.endpoint_id} declares {value}",
        )

    return StatusClassAssertion(
        status_class=int(value),
        detail=f"{endpoint.endpoint_id} declares no explicit {prefix}xx code",
    )


def _value_for(parameter: Parameter) -> Any:
    """Choose a valid value for a parameter.

    The declared example wins. Otherwise a value is synthesised from the
    schema: a minimum for integers, the first enum, or a string pattern.
    """

    if parameter.example is not None:
        return parameter.example

    schema = parameter.schema
    raw = schema.raw or {}

    if "enum" in raw and raw["enum"]:
        return raw["enum"][0]

    schema_type = schema.type
    if schema_type in {"integer", "number"}:
        return raw.get("minimum", 1)
    if schema_type == "boolean":
        return True
    if schema_type == "array":
        return []
    if schema_type == "string":
        return "test"

    return None


def _invalid_value_for(parameter: Parameter) -> Any:
    """Produce a value that violates the parameter's schema type."""

    schema_type = parameter.schema.type

    if schema_type in {"integer", "number"}:
        return "not-a-number"
    if schema_type == "boolean":
        return "not-a-boolean"
    if schema_type == "array":
        return "not-an-array"
    if schema_type == "string":
        return 12345

    return "invalid"


def _boundary_values(parameter: Parameter) -> list[tuple[str, Any]]:
    """Return labelled boundary values declared by the schema."""

    raw = parameter.schema.raw or {}
    values: list[tuple[str, Any]] = []

    if "minimum" in raw:
        minimum = raw["minimum"]
        values.append(("min", minimum))
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool):
            values.append(("below_min", minimum - 1))

    if "maximum" in raw:
        maximum = raw["maximum"]
        values.append(("max", maximum))
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
            values.append(("above_max", maximum + 1))

    return values


def _base_inputs(endpoint: EndpointCard) -> dict[str, dict[str, Any]]:
    inputs: dict[str, dict[str, Any]] = {}

    for parameter in endpoint.parameters:
        if not parameter.required:
            continue
        inputs.setdefault(parameter.location.value, {})[
            parameter.name
        ] = _value_for(parameter)

    if endpoint.request_body is not None:
        body = _body_example(endpoint)
        if body is not None:
            inputs["body"] = body

    return inputs


def _body_example(endpoint: EndpointCard) -> dict[str, Any] | None:
    body = endpoint.request_body

    if body is None:
        return None

    examples = body.examples or {}
    if examples:
        return dict(examples)

    if body.schema is not None:
        example = (body.schema.raw or {}).get("example")
        if isinstance(example, dict):
            return dict(example)

    return None


def _test_id(endpoint: EndpointCard, suffix: str) -> str:
    return f"{endpoint.endpoint_id}_{suffix}"


def _security_for_test(endpoint: EndpointCard) -> list[SecurityRequirement]:
    """Return the endpoint security requirement selected for M6.

    M6 supports public endpoints and one single-scheme requirement. More
    complex OR/AND security is preserved on the endpoint for later stages
    and is not guessed here.
    """

    if not endpoint.security.required:
        return []

    if not endpoint.security.supports_template_auth():
        return []

    return [
        requirement.model_copy(deep=True)
        for requirement in endpoint.security.requirements
    ]


def _auth_enabled(endpoint: EndpointCard) -> bool:
    return (
        endpoint.security.required
        and endpoint.security.supports_template_auth()
    )


def _copy_inputs(
    inputs: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    return {
        location: dict(values)
        for location, values in inputs.items()
    }


def _positive_test(endpoint: EndpointCard) -> PlannedTest:
    return PlannedTest(
        test_id=_test_id(endpoint, "positive"),
        endpoint_id=endpoint.endpoint_id,
        category=TestCategory.FUNCTIONAL,
        description=(
            f"{endpoint.method.value} {endpoint.path} with valid inputs "
            "returns a success response"
        ),
        inputs=_base_inputs(endpoint),
        assertions=[_status_assertion(endpoint, _SUCCESS_PREFIX)],
        requires_auth=_auth_enabled(endpoint),
        security=_security_for_test(endpoint),
    )


def _negative_tests(endpoint: EndpointCard) -> list[PlannedTest]:
    tests: list[PlannedTest] = []
    base = _base_inputs(endpoint)

    for parameter in endpoint.parameters:
        if parameter.schema.type is None:
            continue

        inputs = _copy_inputs(base)
        inputs.setdefault(parameter.location.value, {})[
            parameter.name
        ] = _invalid_value_for(parameter)

        tests.append(
            PlannedTest(
                test_id=_test_id(
                    endpoint, f"negative_{parameter.name}_type"
                ),
                endpoint_id=endpoint.endpoint_id,
                category=TestCategory.NEGATIVE,
                description=(
                    f"{endpoint.method.value} {endpoint.path} with an "
                    f"invalid type for {parameter.name!r} is rejected"
                ),
                inputs=inputs,
                assertions=[
                    _status_assertion(endpoint, _CLIENT_ERROR_PREFIX)
                ],
                requires_auth=_auth_enabled(endpoint),
                security=_security_for_test(endpoint),
            )
        )

    for parameter in endpoint.parameters:
        if not parameter.required:
            continue

        # Omitting a path parameter changes the route itself. There is no
        # request to the same endpoint that can meaningfully omit one path
        # segment while keeping the declared template intact.
        if parameter.location is ParameterLocation.PATH:
            continue

        inputs = _copy_inputs(base)
        location = inputs.get(parameter.location.value, {})
        location.pop(parameter.name, None)

        tests.append(
            PlannedTest(
                test_id=_test_id(
                    endpoint, f"negative_{parameter.name}_missing"
                ),
                endpoint_id=endpoint.endpoint_id,
                category=TestCategory.NEGATIVE,
                description=(
                    f"{endpoint.method.value} {endpoint.path} with the "
                    f"required parameter {parameter.name!r} omitted "
                    "is rejected"
                ),
                inputs={k: v for k, v in inputs.items() if v},
                assertions=[
                    _status_assertion(endpoint, _CLIENT_ERROR_PREFIX)
                ],
                requires_auth=_auth_enabled(endpoint),
                security=_security_for_test(endpoint),
            )
        )

    return tests


def _negative_auth_test(endpoint: EndpointCard) -> PlannedTest | None:
    """Call a secured endpoint without credentials and expect rejection."""

    if not _auth_enabled(endpoint):
        return None

    return PlannedTest(
        test_id=_test_id(endpoint, "negative_auth_missing"),
        endpoint_id=endpoint.endpoint_id,
        category=TestCategory.NEGATIVE,
        description=(
            f"{endpoint.method.value} {endpoint.path} without credentials "
            "is rejected"
        ),
        inputs=_base_inputs(endpoint),
        assertions=[
            StatusClassAssertion(
                status_class=4,
                detail=(
                    f"{endpoint.endpoint_id} requires authentication; "
                    "an anonymous request should be refused"
                ),
            )
        ],
        # This case deliberately sends no credentials.
        requires_auth=False,
        security=[],
    )


def _boundary_tests(endpoint: EndpointCard) -> list[PlannedTest]:
    tests: list[PlannedTest] = []
    base = _base_inputs(endpoint)

    for parameter in endpoint.parameters:
        for label, value in _boundary_values(parameter):
            inputs = _copy_inputs(base)
            inputs.setdefault(parameter.location.value, {})[
                parameter.name
            ] = value

            rejects = label in {"below_min", "above_max"}
            prefix = _CLIENT_ERROR_PREFIX if rejects else _SUCCESS_PREFIX

            tests.append(
                PlannedTest(
                    test_id=_test_id(
                        endpoint, f"boundary_{parameter.name}_{label}"
                    ),
                    endpoint_id=endpoint.endpoint_id,
                    category=TestCategory.BOUNDARY,
                    description=(
                        f"{endpoint.method.value} {endpoint.path} with "
                        f"{parameter.name}={value!r} ({label})"
                    ),
                    inputs=inputs,
                    assertions=[_status_assertion(endpoint, prefix)],
                    requires_auth=_auth_enabled(endpoint),
                    security=_security_for_test(endpoint),
                )
            )

    return tests


def _performance_test(
    endpoint: EndpointCard,
    context: TestContext,
    threshold_latency,
) -> PlannedTest:
    assertions = [_status_assertion(endpoint, _SUCCESS_PREFIX)]

    if threshold_latency is not None:
        assertions.append(
            LatencyAssertion(
                target_ms=threshold_latency.target_ms,
                percentile=threshold_latency.percentile,
                detail=f"p{threshold_latency.percentile:g} latency target",
            )
        )

    for resolved in context.endpoints:
        if resolved.endpoint.endpoint_id == endpoint.endpoint_id:
            error_rate = resolved.thresholds.max_error_rate_percent
            if error_rate is not None:
                assertions.append(
                    ErrorRateAssertion(
                        max_error_rate_percent=error_rate,
                        detail="maximum error rate percent",
                    )
                )
            break

    return PlannedTest(
        test_id=_test_id(endpoint, "performance"),
        endpoint_id=endpoint.endpoint_id,
        category=TestCategory.PERFORMANCE,
        description=(
            f"{endpoint.method.value} {endpoint.path} under the "
            f"{context.load_profile_name!r} load profile"
        ),
        inputs=_base_inputs(endpoint),
        assertions=assertions,
        requires_auth=_auth_enabled(endpoint),
        security=_security_for_test(endpoint),
    )


def _endpoint_is_testable(endpoint: EndpointCard) -> bool:
    """An endpoint can be called if every required parameter has a value."""

    for parameter in endpoint.parameters:
        if parameter.required and _value_for(parameter) is None:
            return False
    return True


def plan_from_contract(
    contract,
    context: TestContext,
) -> TestPlan:
    """Build a deterministic test plan from a contract and test context."""

    tests: list[PlannedTest] = []

    for endpoint in contract.endpoints:
        if not _endpoint_is_testable(endpoint):
            continue

        tests.append(_positive_test(endpoint))
        tests.extend(_negative_tests(endpoint))
        tests.extend(_boundary_tests(endpoint))

        auth_test = _negative_auth_test(endpoint)
        if auth_test is not None:
            tests.append(auth_test)

        latency = None
        for resolved in context.endpoints:
            if resolved.endpoint.endpoint_id == endpoint.endpoint_id:
                latency = resolved.thresholds.latency
                break

        tests.append(_performance_test(endpoint, context, latency))

    return TestPlan(
        plan_id=f"plan-{context.contract_ref[:12]}",
        contract_ref=context.contract_ref,
        tests=tests,
    )
