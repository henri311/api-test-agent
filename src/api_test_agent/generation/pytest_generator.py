"""Render a tool-neutral test plan as a pytest module.

The generated module is plain Python. It builds an absolute URL from
the run's base URL, substitutes path and query inputs, and asserts the
status claim from the plan.

Credentials are never written into the generated file. A case with
``requires_auth=True`` reads its credentials from an environment
variable named by the generator; the variable name is declared in the
module, the value is not.
"""

from __future__ import annotations

from typing import Any

from api_test_agent.context import TestContext
from api_test_agent.models import AuthScheme, AuthType, EndpointCard
from api_test_agent.models.test_plan import (
    PlannedTest,
    StatusClassAssertion,
    StatusCodeAssertion,
    TestCategory,
    TestPlan,
)


_AUTH_ENV_VAR = "API_TEST_CREDENTIALS"


def _status_check(
    assertion: StatusCodeAssertion | StatusClassAssertion,
) -> str:
    if isinstance(assertion, StatusCodeAssertion):
        return f"assert response.status_code == {assertion.expected}"

    return (
        f"assert {assertion.low} <= response.status_code "
        f"<= {assertion.high}"
    )


def _path_for(endpoint: EndpointCard, inputs: dict[str, Any]) -> str:
    path = endpoint.path

    for name, value in (inputs.get("path") or {}).items():
        path = path.replace("{" + name + "}", str(value))

    if "{" in path or "}" in path:
        raise ValueError(
            f"Unresolved path parameter in {endpoint.path!r}; "
            "all declared path parameters need values"
        )

    return path


def _test_function(
    test: PlannedTest,
    endpoint: EndpointCard,
    scheme_name: str | None = None,
) -> str:
    query_inputs = test.inputs.get("query", {})
    header_inputs = test.inputs.get("header", {})
    body = test.inputs.get("body")
    path = _path_for(endpoint, test.inputs)

    headers_expression = repr(header_inputs)
    if test.requires_auth:
        auth_call = (
            f'auth_headers("{scheme_name}")'
            if scheme_name is not None
            else "auth_headers()"
        )
        if header_inputs:
            headers_expression = (
                f"{{**{auth_call}, **{header_inputs!r}}}"
            )
        else:
            headers_expression = auth_call

    lines = [
        f"def test_{test.test_id}():",
        f'    """{test.description}"""',
        "    response = requests.request(",
        f'        "{endpoint.method.value}",',
        f'        f"{{BASE_URL}}/{path.lstrip("/")}",',
        f"        params={query_inputs!r},",
        f"        headers={headers_expression},",
    ]

    if body is not None:
        lines.append(f"        json={body!r},")

    lines.append("    )")

    for assertion in test.assertions:
        if isinstance(assertion, StatusCodeAssertion):
            lines.append(f"    {_status_check(assertion)}")
        elif isinstance(assertion, StatusClassAssertion):
            lines.append(f"    {_status_check(assertion)}")

    return "\n".join(lines)


def _auth_header_helper(
    context: TestContext,
    contract,
    scheme_names: list[str],
) -> str:
    """Emit a helper that reads credentials from the environment at run time.

    The generated file names the variable, never the value.
    """

    credential_keys = sorted(context.auth.credentials)
    for name in scheme_names:
        if name not in credential_keys:
            credential_keys.append(name)

    branches: list[str] = []
    for name in scheme_names:
        scheme = next(
            (
                item
                for item in contract.security_schemes
                if item.name == name
            ),
            None,
        )
        auth_type = scheme.type if scheme is not None else context.auth.type
        header_name = _api_key_header_name(scheme, name)
        branches.append(
            f'''    if scheme_name == "{name}":
        key = credentials[scheme_name]
        if "{auth_type.value}" == "api_key":
            return {{"{header_name}": key}}
        if "{auth_type.value}" in {{"http_bearer", "oauth2", "openid_connect"}}:
            return {{"Authorization": f"Bearer {{key}}"}}
        if "{auth_type.value}" == "http_basic":
            token = base64.b64encode(key.encode()).decode()
            return {{"Authorization": f"Basic {{token}}"}}
        return {{}}'''
        )

    rendered_branches = "\n".join(branches)
    default_name = scheme_names[0] if scheme_names else context.auth.type.value

    return f'''def auth_headers(scheme_name: str = "{default_name}") -> dict[str, str]:
    """Return the headers required by this API's authentication scheme."""

    raw = os.environ.get("{_AUTH_ENV_VAR}")
    if not raw:
        raise RuntimeError(
            "Credentials are required for this run. Set the "
            "{_AUTH_ENV_VAR} environment variable to a JSON object "
            "mapping scheme names to credential values."
        )

    credentials = json.loads(raw)
    required = {credential_keys!r}
    missing = [key for key in required if not credentials.get(key)]
    if missing:
        raise RuntimeError(
            f"Missing credential values for: {{missing}}"
        )

{rendered_branches}
    return {{}}
'''


def _api_key_header_name(
    scheme: AuthScheme | None,
    fallback: str,
) -> str:
    if scheme is None:
        return fallback

    return scheme.parameter_name or fallback


def generate_pytest(
    plan: TestPlan,
    context: TestContext,
    contract,
) -> str:
    """Render the plan as a pytest module string."""

    endpoints = {
        endpoint.endpoint_id: endpoint
        for endpoint in contract.endpoints
    }

    auth_tests = {
        test.endpoint_id: test
        for test in plan.tests
        if test.requires_auth
    }
    needs_auth = bool(auth_tests)

    parts = [
        '"""Generated by api_test_agent from a tool-neutral test plan."""',
        "",
        "from __future__ import annotations",
        "",
        "import base64",
        "import json",
        "import os",
        "",
        "import requests",
        "",
        f'BASE_URL = "{context.base_url.rstrip("/")}"',
        "",
    ]

    if needs_auth:
        scheme_names = [
            scheme_name
            for test in auth_tests.values()
            if (scheme_name := test.selected_scheme) is not None
        ]
        if not scheme_names:
            scheme_names = ["auth"]
        parts.append(
            _auth_header_helper(
                context,
                contract,
                sorted(set(scheme_names)),
            )
        )
        parts.append("")

    for test in plan.tests:
        if test.category is TestCategory.PERFORMANCE:
            continue

        endpoint = endpoints.get(test.endpoint_id)
        if endpoint is None:
            continue

        scheme_name = test.selected_scheme
        parts.append(_test_function(test, endpoint, scheme_name))
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"
