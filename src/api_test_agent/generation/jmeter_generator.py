"""Render a test plan as a JMeter .jmx file.

Only performance cases are rendered. A flat load profile becomes one
ThreadGroup; a staged profile becomes one scheduled ThreadGroup per stage.
The generated XML uses JMeter's element/hashTree pairing so each sampler
is a real child of its ThreadGroup and its headers and assertions are
real child elements of the sampler.
"""

from __future__ import annotations

import json
from urllib.parse import quote, urlsplit
from xml.sax.saxutils import escape, quoteattr

from api_test_agent.context import TestContext
from api_test_agent.models import EndpointCard, LoadProfile, TestCategory
from api_test_agent.models.test_plan import (
    PlannedTest,
    StatusClassAssertion,
    StatusCodeAssertion,
    TestPlan,
)


class JMeterGenerationError(ValueError):
    """Raised when a plan cannot be represented without changing a request."""


def _parameter_text(value) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _stages(profile: LoadProfile) -> list[dict[str, int]]:
    """Return stages with users, duration, ramp, and cumulative delay."""

    if profile.stages:
        raw = [
            {
                "users": stage.target_users,
                "duration": stage.duration_seconds,
                "ramp": 1,
            }
            for stage in profile.stages
        ]
    else:
        raw = [
            {
                "users": profile.users or 1,
                "duration": profile.duration_seconds or 60,
                "ramp": profile.ramp_up_seconds or 1,
            }
        ]

    elapsed = 0
    for stage in raw:
        stage["delay"] = elapsed
        elapsed += stage["duration"]

    return raw


def _path_for(endpoint: EndpointCard, inputs: dict) -> str:
    path = endpoint.path
    for name, value in (inputs.get("path") or {}).items():
        encoded = quote(_parameter_text(value), safe="")
        path = path.replace("{" + name + "}", encoded)
    if "{" in path or "}" in path:
        raise JMeterGenerationError(
            f"Unresolved path parameter in {endpoint.path!r}"
        )
    return path


def _status_assertion(
    test: PlannedTest,
) -> StatusCodeAssertion | StatusClassAssertion | None:
    for assertion in test.assertions:
        if isinstance(
            assertion,
            (StatusCodeAssertion, StatusClassAssertion),
        ):
            return assertion
    return None


def _base_url_parts(context: TestContext) -> tuple[str, int | None, str]:
    parsed = urlsplit(str(context.base_url))
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    base_path = parsed.path.rstrip("/")
    return parsed.hostname or "", port, base_path


def _query_arguments(query: dict) -> list[tuple[str, str, bool]]:
    pairs: list[tuple[str, str, bool]] = []
    for name, value in query.items():
        runtime = False
        if isinstance(value, list):
            pairs.extend(
                (str(name), _parameter_text(item), runtime)
                for item in value
            )
        else:
            pairs.append((str(name), _parameter_text(value), runtime))
    return pairs


def _path_with_query(
    path: str,
    query: dict,
    extra_query: list[tuple[str, str, bool]] | None = None,
) -> str:
    pairs = _query_arguments(query)
    pairs.extend(extra_query or [])
    if not pairs:
        return path

    def encode_query_component(value: str, runtime: bool = False) -> str:
        # Literal values are encoded here. Runtime expressions are wrapped
        # in JMeter's own URL encoder so the resolved secret is encoded
        # after __P() is evaluated.
        if runtime:
            return "${__urlencode(" + value + ")}"
        return quote(value, safe="")

    query_string = "&".join(
        f"{encode_query_component(name, False)}="
        f"{encode_query_component(value, runtime)}"
        for name, value, runtime in pairs
    )
    return f"{path}?{query_string}"


def _header_xml(headers: list[tuple[str, str]]) -> str:
    elements = "\n".join(
        f"""              <elementProp name={quoteattr(name)} elementType="Header">
                <stringProp name="Header.name">{escape(name)}</stringProp>
                <stringProp name="Header.value">{escape(value)}</stringProp>
              </elementProp>"""
        for name, value in headers
    )
    return f"""          <HeaderManager guiclass="HeaderPanel" testclass="HeaderManager" testname="Headers" enabled="true">
            <collectionProp name="HeaderManager.headers">
{elements}
            </collectionProp>
          </HeaderManager>
          <hashTree/>
"""


def _auth_header(
    test: PlannedTest,
    context: TestContext,
    contract,
) -> tuple[str, str] | None:
    if not test.requires_auth:
        return None

    scheme_name = test.selected_scheme
    scheme = None
    if scheme_name is not None:
        scheme = next(
            (
                item
                for item in contract.security_schemes
                if item.name == scheme_name
            ),
            None,
        )

    if scheme is None:
        header_name = (
            "X-API-Key"
            if context.auth.type.value == "api_key"
            else "Authorization"
        )
        return header_name, _auth_property_name(test)

    if scheme.type.value == "api_key":
        location = scheme.location.value if scheme.location else "header"
        name = scheme.parameter_name or scheme_name or "X-API-Key"
        if location == "query":
            return ("__query__", f"{name}={_auth_property_name(test)}")
        if location == "cookie":
            return ("Cookie", f"{name}={_auth_property_name(test)}")
        if location != "header":
            raise JMeterGenerationError(
                f"JMeter generation does not support API-key location "
                f"{location!r} for scheme {scheme_name!r}"
            )
        return name, _auth_property_name(test)

    if scheme.type.value == "http_basic":
        return "Authorization", _auth_property_name(test)

    # Bearer, OAuth2, and OIDC credentials are supplied as a complete
    # Authorization value at runtime.
    return "Authorization", _auth_property_name(test)


def _auth_property_name(test: PlannedTest) -> str:
    scheme = test.selected_scheme
    suffix = f"[{scheme}]" if scheme else ""
    return f"${{__P(api.credential{suffix},)}}"


def _status_assertion_xml(assertion) -> str:
    if assertion is None:
        return ""

    if isinstance(assertion, StatusCodeAssertion):
        expected = str(assertion.expected)
        test_type = 8  # Equals
        comparison = "Equals"
    else:
        expected = f"^{assertion.status_class}[0-9]{{2}}$"
        test_type = 1  # Matches
        comparison = "Matches"

    return f"""          <ResponseAssertion guiclass="AssertionGui" testclass="ResponseAssertion" testname="Status: {escape(comparison)}" enabled="true">
            <collectionProp name="Asserion.test_strings">
              <stringProp name="0">{escape(expected)}</stringProp>
            </collectionProp>
            <stringProp name="Assertion.test_field">Assertion.response_code</stringProp>
            <boolProp name="Assertion.assume_success">true</boolProp>
            <intProp name="Assertion.test_type">{test_type}</intProp>
          </ResponseAssertion>
          <hashTree/>
"""


def _body_xml(body: dict) -> str:
    payload = escape(json.dumps(body))
    return f"""          <boolProp name="HTTPSampler.postBodyRaw">true</boolProp>
          <elementProp name="HTTPsampler.Arguments" elementType="Arguments">
            <collectionProp name="Arguments.arguments">
              <elementProp name="" elementType="HTTPArgument">
                <boolProp name="HTTPArgument.always_encode">false</boolProp>
                <stringProp name="Argument.value">{payload}</stringProp>
              </elementProp>
            </collectionProp>
          </elementProp>
"""


def _sampler_xml(
    test: PlannedTest,
    endpoint: EndpointCard,
    context: TestContext,
    contract,
    stage_name: str,
) -> str:
    host, port, base_path = _base_url_parts(context)
    raw_path = base_path + "/" + _path_for(endpoint, test.inputs).lstrip("/")
    path = raw_path
    status = _status_assertion(test)

    query = test.inputs.get("query") or {}
    extra_query: list[tuple[str, str, bool]] = []
    headers: list[tuple[str, str]] = []
    for name, value in (test.inputs.get("header") or {}).items():
        headers.append((str(name), _parameter_text(value)))

    cookie_header = "; ".join(
        f"{name}={quote(_parameter_text(value), safe='')}"
        for name, value in (test.inputs.get("cookie") or {}).items()
    )
    if cookie_header:
        headers.append(("Cookie", cookie_header))

    body = test.inputs.get("body")
    if body is not None:
        has_content_type = any(
            name.lower() == "content-type"
            for name, _ in headers
        )
        if not has_content_type:
            headers.append(("Content-Type", "application/json"))

    auth = _auth_header(test, context, contract)
    if auth is not None:
        auth_name, auth_value = auth
        if auth_name == "__query__":
            key, value = auth_value.split("=", 1)
            extra_query.append((key, value, True))
        else:
            if auth_name == "Cookie" and cookie_header:
                auth_value = f"{cookie_header}; {auth_value}"
                headers = [
                    (name, value)
                    for name, value in headers
                    if name != "Cookie"
                ]
            elif auth_name.lower() == "authorization":
                if any(name.lower() == "authorization" for name, _ in headers):
                    raise JMeterGenerationError(
                        f"Test {test.test_id!r} has a conflicting "
                        "Authorization header and authentication scheme"
                    )
            headers.append((auth_name, auth_value))

    path = _path_with_query(raw_path, query, extra_query)
    header_elements = _header_xml(headers) if headers else ""

    body_element = _body_xml(body) if body is not None else ""
    child_elements = "\n".join(
        part
        for part in (
            header_elements.rstrip("\n"),
            _status_assertion_xml(status).rstrip("\n"),
        )
        if part
    )

    return f"""        <HTTPSamplerProxy guiclass="HttpTestSampleGui" testclass="HTTPSamplerProxy" testname={quoteattr(stage_name + " · " + test.test_id)} enabled="true">
          <stringProp name="HTTPSampler.domain">{escape(host)}</stringProp>
          <stringProp name="HTTPSampler.port">{port}</stringProp>
          <stringProp name="HTTPSampler.protocol">{escape(urlsplit(str(context.base_url)).scheme)}</stringProp>
          <stringProp name="HTTPSampler.path">{escape(path)}</stringProp>
          <stringProp name="HTTPSampler.method">{endpoint.method.value}</stringProp>
          <boolProp name="HTTPSampler.follow_redirects">true</boolProp>
          <boolProp name="HTTPSampler.use_keepalive">true</boolProp>
          <stringProp name="HTTPSampler.response_timeout">30000</stringProp>
{body_element}        </HTTPSamplerProxy>
        <hashTree>
{child_elements}
        </hashTree>
"""


def _thread_group_xml(
    stage_name: str,
    stage: dict[str, int],
    samplers: str,
) -> str:
    return f"""      <ThreadGroup guiclass="ThreadGroupGui" testclass="ThreadGroup" testname={quoteattr(f"{stage_name} ({stage['users']} users)")} enabled="true">
        <stringProp name="ThreadGroup.on_sample_error">continue</stringProp>
        <elementProp name="ThreadGroup.main_controller" elementType="LoopController">
          <boolProp name="LoopController.continue_forever">false</boolProp>
          <stringProp name="LoopController.loops">-1</stringProp>
        </elementProp>
        <stringProp name="ThreadGroup.num_threads">{stage['users']}</stringProp>
        <stringProp name="ThreadGroup.ramp_time">{stage['ramp']}</stringProp>
        <boolProp name="ThreadGroup.scheduler">true</boolProp>
        <stringProp name="ThreadGroup.delay">{stage['delay']}</stringProp>
        <stringProp name="ThreadGroup.duration">{stage['duration']}</stringProp>
      </ThreadGroup>
      <hashTree>
{samplers}      </hashTree>
"""


def generate_jmx(
    plan: TestPlan,
    context: TestContext,
    contract,
    *,
    start_epoch_ms: int | None = None,
) -> str:
    """Render the plan's performance cases as a JMeter .jmx string."""

    del start_epoch_ms  # Stages now use relative delays and remain reusable.

    endpoints = {
        endpoint.endpoint_id: endpoint
        for endpoint in contract.endpoints
    }

    perf_tests = [
        test for test in plan.tests
        if test.category is TestCategory.PERFORMANCE
    ]
    if not perf_tests:
        raise JMeterGenerationError(
            "No performance tests were planned for JMeter"
        )

    missing = sorted(
        {
            test.endpoint_id
            for test in perf_tests
            if test.endpoint_id not in endpoints
        }
    )
    if missing:
        raise JMeterGenerationError(
            "Performance tests reference unknown endpoint(s): "
            + ", ".join(missing)
        )

    stages = _stages(context.load_profile)
    groups: list[str] = []

    for index, stage in enumerate(stages, start=1):
        stage_name = f"stage-{index}"
        samplers = "\n".join(
            _sampler_xml(
                test,
                endpoints[test.endpoint_id],
                context,
                contract,
                stage_name,
            )
            for test in perf_tests
        )
        groups.append(
            _thread_group_xml(stage_name, stage, samplers)
        )

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<jmeterTestPlan version="1.2" properties="5.0" jmeter="5.6.3">
  <hashTree>
    <TestPlan guiclass="TestPlanGui" testclass="TestPlan" testname={quoteattr(context.load_profile_name)} enabled="true">
      <boolProp name="TestPlan.serialize_threadgroups">false</boolProp>
    </TestPlan>
    <hashTree>
{chr(10).join(groups)}    </hashTree>
  </hashTree>
</jmeterTestPlan>
"""
