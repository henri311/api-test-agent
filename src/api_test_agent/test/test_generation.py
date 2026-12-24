from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from api_test_agent.context import build_test_context
from api_test_agent.generation import (
    generate_jmx,
    generate_pytest,
    plan_from_contract,
)
from api_test_agent.generation.jmeter_generator import (
    JMeterGenerationError,
    _path_for,
    _path_with_query,
)
from api_test_agent.generation.pytest_generator import (
    _path_for as _pytest_path_for,
)
from api_test_agent.models import (
    AuthConfig,
    AuthScheme,
    AuthType,
    EndpointSecurity,
    LoadProfile,
    PlannedTest,
    RunSettings,
    SchemeRequirement,
    SecurityRequirement,
    TestCategory,
    TestContextFile,
    TestPlan,
    ThresholdSet,
    Thresholds,
    load_test_context,
)
from api_test_agent.parsers import load_contract


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = PACKAGE_ROOT / "examples"


@pytest.fixture(scope="module")
def contract():
    return load_contract(EXAMPLES / "hk_passenger_openapi.yaml")


@pytest.fixture(scope="module")
def context(contract):
    return build_test_context(
        contract,
        load_test_context(EXAMPLES / "hk_passenger_test_context.yaml"),
    )


@pytest.fixture(scope="module")
def plan(contract, context):
    return plan_from_contract(contract, context)


def _endpoint(contract, endpoint_id):
    return next(
        endpoint
        for endpoint in contract.endpoints
        if endpoint.endpoint_id == endpoint_id
    )


def test_planner_creates_all_categories(plan) -> None:
    categories = {test.category for test in plan.tests}

    assert {
        TestCategory.FUNCTIONAL,
        TestCategory.NEGATIVE,
        TestCategory.BOUNDARY,
        TestCategory.PERFORMANCE,
    } <= categories


def test_planner_positive_case_uses_path_and_body_examples(
    plan,
) -> None:
    positive = next(
        test
        for test in plan.tests
        if test.endpoint_id == "addPassengerData"
        and test.test_id.endswith("_positive")
    )

    assert positive.requires_auth is False
    assert positive.security == []
    assert positive.inputs["body"]
    assert positive.assertions[0].kind == "status_code"


def test_public_plan_has_no_negative_auth_case(plan) -> None:
    missing = [
        test
        for test in plan.tests
        if test.test_id.endswith("_negative_auth_missing")
    ]

    assert missing == []


def test_planner_omits_missing_path_parameter_cases(plan) -> None:
    path_missing = [
        test
        for test in plan.tests
        if test.endpoint_id == "getPassengerDataByDate"
        and test.test_id.endswith("_missing")
    ]

    assert path_missing == []


def test_planner_marks_single_scheme_auth_cases() -> None:
    contract = load_contract(EXAMPLES / "petstore_v3.yaml")
    context_file = TestContextFile(
        run=RunSettings(
            name="test",
            environment="local",
            base_url="http://localhost:8080",
            load_profile="baseline",
        ),
        auth=AuthConfig(
            type=AuthType.OAUTH2,
            credentials={"petstore_auth": "token"},
        ),
        load_profiles={
            "baseline": LoadProfile(
                users=1,
                duration_seconds=5,
            )
        },
        thresholds=Thresholds(defaults=ThresholdSet()),
    )
    resolved = build_test_context(contract, context_file)
    result = plan_from_contract(contract, resolved)

    secured = [
        test
        for test in result.tests
        if test.endpoint_id == "updatePet"
        and test.category is TestCategory.PERFORMANCE
    ]
    assert secured
    assert secured[0].requires_auth is True
    assert secured[0].selected_scheme == "petstore_auth"


def test_planner_does_not_execute_or_auth_in_m6() -> None:
    contract = load_contract(EXAMPLES / "hk_passenger_openapi.yaml")
    contract = contract.model_copy(deep=True)
    contract.security_schemes = [
        AuthScheme(
            name="apiKey",
            type=AuthType.API_KEY,
            parameter_name="X-API-Key",
        ),
        AuthScheme(name="bearer", type=AuthType.HTTP_BEARER),
    ]
    contract.endpoints[0].security = EndpointSecurity(
        required=True,
        requirements=[
            SecurityRequirement(
                schemes=[SchemeRequirement(name="apiKey")]
            ),
            SecurityRequirement(
                schemes=[SchemeRequirement(name="bearer")]
            ),
        ],
    )

    context_file = load_test_context(
        EXAMPLES / "hk_passenger_test_context.yaml"
    )
    context_file.auth = AuthConfig(
        type=AuthType.API_KEY,
        credentials={"apiKey": "secret"},
    )
    context_file.run.load_profile = "baseline"

    positive = next(
        test
        for test in plan_from_contract(
            contract,
            build_test_context(contract, context_file),
        ).tests
        if test.test_id == "getPassengerDataByDate_positive"
    )

    assert positive.security == []
    assert positive.requires_auth is False


def test_pytest_contains_json_body_and_status_assertion(
    contract,
    context,
    plan,
) -> None:
    generated = generate_pytest(plan, context, contract)

    assert "def test_addPassengerData_positive():" in generated
    assert "json={" in generated
    assert "assert response.status_code == 200" in generated
    assert "API_TEST_CREDENTIALS" not in generated


def test_pytest_path_generation_rejects_unresolved_parameters(
    contract,
) -> None:
    endpoint = _endpoint(contract, "getPassengerDataByDate")

    with pytest.raises(ValueError, match="Unresolved path parameter"):
        _pytest_path_for(
            endpoint,
            {"path": {"year": 2024, "month": 12}},
        )


def test_pytest_keeps_credentials_out_of_generated_source(
    contract,
    context,
    plan,
) -> None:
    generated = generate_pytest(plan, context, contract)

    assert "your-secret" not in generated
    assert "api.credential" not in generated


def test_jmeter_flat_profile_has_single_thread_group(contract, context, plan) -> None:
    xml = generate_jmx(plan, context, contract)
    root = ET.fromstring(xml)

    assert xml.count("<ThreadGroup ") == 1
    assert xml.count("<HTTPSamplerProxy ") == 4
    assert xml.count("<ResponseAssertion ") == 4
    assert root.tag == "jmeterTestPlan"


def test_jmeter_staged_profile_has_scheduled_delays() -> None:
    contract = load_contract(EXAMPLES / "hk_passenger_openapi.yaml")
    context_file = TestContextFile(
        run=RunSettings(
            name="staged",
            environment="local",
            base_url="http://localhost:8080",
            load_profile="staged",
        ),
        auth=AuthConfig(type=AuthType.NONE),
        load_profiles={
            "staged": LoadProfile(
                stages=[
                    {"duration_seconds": 5, "target_users": 1},
                    {"duration_seconds": 10, "target_users": 3},
                ]
            )
        },
        thresholds=Thresholds(defaults=ThresholdSet()),
    )
    context = build_test_context(contract, context_file)
    plan = plan_from_contract(contract, context)
    xml = generate_jmx(plan, context, contract)

    assert xml.count("<ThreadGroup ") == 2
    assert '<stringProp name="ThreadGroup.delay">0</stringProp>' in xml
    assert '<stringProp name="ThreadGroup.delay">5</stringProp>' in xml
    assert '<stringProp name="ThreadGroup.duration">5</stringProp>' in xml
    assert '<stringProp name="ThreadGroup.duration">10</stringProp>' in xml


def test_jmeter_preserves_base_path_scheme_and_port(contract, context, plan) -> None:
    context = context.model_copy(deep=True)
    context.base_url = "https://localhost:8443/api/v3"
    xml = generate_jmx(plan, context, contract)

    assert "<stringProp name=\"HTTPSampler.domain\">localhost</stringProp>" in xml
    assert "<stringProp name=\"HTTPSampler.port\">8443</stringProp>" in xml
    assert "<stringProp name=\"HTTPSampler.protocol\">https</stringProp>" in xml
    assert "<stringProp name=\"HTTPSampler.path\">/api/v3/HKPassenger/" in xml


def test_jmeter_path_values_are_encoded_and_unresolved_path_is_rejected(
    contract,
) -> None:
    endpoint = _endpoint(contract, "getPassengerDataByDate")
    path = _path_for(
        endpoint,
        {"path": {"year": "2024/1", "month": "12", "date": "30"}},
    )

    assert "2024%2F1" in path

    endpoint = endpoint.model_copy(deep=True)
    endpoint.path = "/items/{id}"
    endpoint.parameters = []
    with pytest.raises(JMeterGenerationError, match="Unresolved path"):
        _path_for(endpoint, {})


def test_jmeter_query_runtime_expression_is_wrapped_for_url_encoding() -> None:
    value = _path_with_query(
        "/items",
        {},
        [("token", "${__P(api.credential[apiKey],)}", True)],
    )

    assert value == "/items?token=${__urlencode(${__P(api.credential[apiKey],)})}"


def test_jmeter_body_is_only_inside_the_sampler(
    contract,
    context,
    plan,
) -> None:
    xml = generate_jmx(plan, context, contract)
    root = ET.fromstring(xml)
    body_nodes = [
        element
        for element in root.iter()
        if element.tag == "boolProp"
        and element.attrib.get("name") == "HTTPSampler.postBodyRaw"
    ]

    assert len(body_nodes) == 1
    sampler = next(
        element
        for element in root.iter()
        if element.tag == "HTTPSamplerProxy"
        and "addPassengerData" in element.attrib.get("testname", "")
    )
    assert any(
        child.attrib.get("name") == "HTTPSampler.postBodyRaw"
        for child in sampler
    )


def test_jmeter_auth_query_cookie_and_header_inputs() -> None:
    contract = load_contract(EXAMPLES / "petstore_v3.yaml")
    context_file = load_test_context(
        EXAMPLES / "hk_passenger_test_context.yaml"
    )
    context_file.run.base_url = "http://localhost:8080"
    context_file.auth = AuthConfig(
        type=AuthType.API_KEY,
        credentials={"api_key": "secret"},
    )
    context_file.load_profiles = {
        "baseline": LoadProfile(users=1, duration_seconds=1)
    }
    context_file.run.load_profile = "baseline"
    context = build_test_context(contract, context_file)
    endpoint = _endpoint(contract, "findPetsByStatus")
    test = PlannedTest(
        test_id="combine_inputs",
        endpoint_id=endpoint.endpoint_id,
        category=TestCategory.PERFORMANCE,
        description="test",
        inputs={
            "query": {"status": ["available", "pending"]},
            "header": {"X-Trace": "abc"},
            "cookie": {"session": "abc"},
        },
    )
    xml = generate_jmx(
        TestPlan(
            plan_id="plan",
            contract_ref=context.contract_ref,
            tests=[test],
        ),
        context,
        contract,
    )
    root = ET.fromstring(xml)

    assert "status=available&amp;status=pending" in xml
    assert "X-Trace" in xml
    assert "session=abc" in xml
    assert root.find(".//HeaderManager") is not None


def test_jmeter_query_api_key_uses_runtime_urlencode() -> None:
    contract = load_contract(EXAMPLES / "hk_passenger_openapi.yaml")
    contract = contract.model_copy(deep=True)
    contract.security_schemes = [
        AuthScheme(
            name="queryKey",
            type=AuthType.API_KEY,
            location="query",
            parameter_name="api_key",
        )
    ]
    contract.endpoints[0].security = EndpointSecurity(
        required=True,
        requirements=[
            SecurityRequirement(
                schemes=[SchemeRequirement(name="queryKey")]
            )
        ],
    )
    context_file = load_test_context(EXAMPLES / "hk_passenger_test_context.yaml")
    context_file.auth = AuthConfig(
        type=AuthType.API_KEY,
        credentials={"queryKey": "secret"},
    )
    context_file.run.load_profile = "baseline"
    context = build_test_context(contract, context_file)
    plan = plan_from_contract(contract, context)
    xml = generate_jmx(plan, context, contract)

    assert (
        "api_key=${__urlencode(${__P(api.credential[queryKey],)})}"
        in xml
    )


def test_jmeter_explicit_content_type_is_not_duplicated() -> None:
    contract = load_contract(EXAMPLES / "hk_passenger_openapi.yaml")
    context = build_test_context(
        contract,
        load_test_context(EXAMPLES / "hk_passenger_test_context.yaml"),
    )
    plan = plan_from_contract(contract, context)
    post = next(
        test
        for test in plan.tests
        if test.endpoint_id == "addPassengerData"
        and test.category is TestCategory.PERFORMANCE
    )
    post.inputs["header"] = {"Content-Type": "application/problem+json"}
    xml = generate_jmx(
        TestPlan(
            plan_id="plan",
            contract_ref=context.contract_ref,
            tests=[post],
        ),
        context,
        contract,
    )

    assert xml.count('Header.name">Content-Type') == 1
    assert "application/problem+json" in xml


def test_jmeter_missing_performance_tests_is_an_error(contract, context) -> None:
    plan = TestPlan(
        plan_id="empty",
        contract_ref=context.contract_ref,
        tests=[],
    )

    with pytest.raises(JMeterGenerationError, match="No performance"):
        generate_jmx(plan, context, contract)


def test_jmeter_unknown_endpoint_is_an_error(contract, context) -> None:
    bad_test = PlannedTest(
        test_id="bad",
        endpoint_id="doesNotExist",
        category=TestCategory.PERFORMANCE,
        description="bad",
    )
    bad_plan = TestPlan(
        plan_id="bad",
        contract_ref=context.contract_ref,
        tests=[bad_test],
    )

    with pytest.raises(JMeterGenerationError, match="unknown endpoint"):
        generate_jmx(bad_plan, context, contract)
