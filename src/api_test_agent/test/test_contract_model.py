from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from api_test_agent.models import (
    APIContract,
    EndpointCard,
    EndpointSecurity,
    HTTPMethod,
    NFRProfile,
    ParameterLocation,
    SchemaSpec,
    SchemeRequirement,
    SecurityRequirement,
)
from api_test_agent.parsers import from_normalized_dict, load_contract
from api_test_agent.parsers.openapi import (
    load_spec,
    normalize_openapi_spec,
)


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
OPENAPI = PACKAGE_ROOT / "examples" / "hk_passenger_openapi.yaml"


@pytest.fixture(scope="module")
def contract() -> APIContract:
    return load_contract(OPENAPI)


def _get_endpoint(
    contract: APIContract,
    endpoint_id: str,
) -> EndpointCard:
    return next(
        endpoint
        for endpoint in contract.endpoints
        if endpoint.endpoint_id == endpoint_id
    )


def _normalized() -> dict[str, Any]:
    """Normalize the example spec in memory, as the pipeline does."""
    raw_text = OPENAPI.read_text(encoding="utf-8")
    return normalize_openapi_spec(
        spec=load_spec(OPENAPI),
        source_path=str(OPENAPI),
        raw_text=raw_text,
    )


def test_contract_has_four_endpoints(contract: APIContract) -> None:
    assert len(contract.endpoints) == 4
    assert contract.title == "HK Passenger API"
    assert contract.base_url == "http://localhost:8080"
    assert contract.servers == ["http://localhost:8080"]
    assert contract.security_schemes == []


def test_passenger_get_parameters_and_responses(
    contract: APIContract,
) -> None:
    endpoint = _get_endpoint(contract, "getPassengerDataByDate")

    assert endpoint.method is HTTPMethod.GET

    path_parameters = [
        parameter
        for parameter in endpoint.parameters
        if parameter.location is ParameterLocation.PATH
    ]

    assert len(path_parameters) == 3
    assert {parameter.name for parameter in path_parameters} == {
        "year",
        "month",
        "date",
    }
    assert all(
        parameter.schema.type == "integer"
        for parameter in path_parameters
    )

    assert len(endpoint.responses) == 3
    assert {response.status_code for response in endpoint.responses} == {
        "200",
        "400",
        "500",
    }

    year = next(
        parameter
        for parameter in path_parameters
        if parameter.name == "year"
    )
    assert year.example == 2024
    assert year.schema.raw["minimum"] == 2021
    assert year.schema.raw["maximum"] == 2025


def test_request_bodies(contract: APIContract) -> None:
    post = _get_endpoint(contract, "addPassengerData")

    assert post.method is HTTPMethod.POST
    assert post.request_body is not None
    assert post.request_body.required is True
    assert post.request_body.content_type == "application/json"
    assert post.request_body.schema is not None
    assert post.request_body.schema.type == "object"

    assert all(
        endpoint.request_body is None
        for endpoint in contract.endpoints
        if endpoint.method is HTTPMethod.GET
    )


def test_success_response_has_array_schema(
    contract: APIContract,
) -> None:
    endpoint = _get_endpoint(contract, "getPassengerDataByDate")
    response = next(
        response
        for response in endpoint.responses
        if response.status_code == "200"
    )

    assert response.content_type == "application/json"
    assert response.schema is not None
    assert response.schema.type == "array"
    assert isinstance(response.schema.items, dict)
    assert response.schema.items["type"] == "object"


def test_empty_response_content_remains_absent(
    contract: APIContract,
) -> None:
    endpoint = _get_endpoint(contract, "getPassengerDataByDate")

    for response in endpoint.responses:
        if response.status_code in {"400", "500"}:
            assert response.content_type is None
            assert response.schema is None


def test_round_trip(contract: APIContract) -> None:
    restored = APIContract.model_validate(contract.model_dump())
    assert restored == contract

    alias_restored = APIContract.model_validate(
        contract.model_dump(by_alias=True)
    )
    assert alias_restored == contract

    json_restored = APIContract.model_validate_json(
        contract.model_dump_json(by_alias=True)
    )
    assert json_restored == contract


def test_duplicate_endpoint_ids_are_rejected(
    contract: APIContract,
) -> None:
    data = contract.model_dump()
    data["endpoints"].append(copy.deepcopy(data["endpoints"][0]))

    with pytest.raises(ValidationError, match="Duplicate endpoint_id"):
        APIContract.model_validate(data)


def test_undeclared_path_parameter_is_rejected(
    contract: APIContract,
) -> None:
    data = contract.model_dump()
    data["endpoints"][0]["path"] = "/records/{id}"
    data["endpoints"][0]["parameters"] = []

    with pytest.raises(
        ValidationError,
        match=r"undeclared path parameter\(s\): id",
    ):
        APIContract.model_validate(data)


def test_query_parameter_does_not_satisfy_path_template(
    contract: APIContract,
) -> None:
    data = contract.model_dump(by_alias=True)
    data["endpoints"][0]["path"] = "/records/{id}"
    data["endpoints"][0]["parameters"] = [
        {
            "name": "id",
            "location": "query",
            "required": True,
            "schema": {"raw": {"type": "integer"}},
        }
    ]

    with pytest.raises(
        ValidationError,
        match=r"undeclared path parameter\(s\): id",
    ):
        APIContract.model_validate(data)


def test_missing_nfr_values_stay_none(contract: APIContract) -> None:
    assert contract.nfr.model_dump() == {
        "rate_limit": None,
        "rate_limit_window_seconds": None,
        "latency_target_ms": None,
        "latency_percentile": None,
        "throughput_target": None,
        "availability_target": None,
    }

    partial = NFRProfile(latency_target_ms=250.0, latency_percentile=95.0)
    assert partial.latency_target_ms == 250.0
    assert partial.latency_percentile == 95.0
    assert all(
        value is None
        for name, value in partial.model_dump().items()
        if name not in {"latency_target_ms", "latency_percentile"}
    )


def test_source_and_confidence_are_not_invented(
    contract: APIContract,
) -> None:
    assert contract.source.document.endswith("hk_passenger_openapi.yaml")
    expected = hashlib.sha256(
        OPENAPI.read_text(encoding="utf-8").encode("utf-8")
    ).hexdigest()
    assert contract.source.content_hash == expected
    assert contract.source.section is None

    for endpoint in contract.endpoints:
        assert endpoint.confidence is None
        assert endpoint.source_refs == [contract.source]


def test_endpoint_id_falls_back_to_method_and_path() -> None:
    data = _normalized()
    first = data["endpoints"][0]
    first["operation_id"] = None
    first["endpoint_id"] = "ignored-parser-id"

    adapted = from_normalized_dict(data)

    assert adapted.endpoints[0].endpoint_id == (
        "GET_/HKPassenger/v1/data/year/month/date"
    )
    assert adapted.endpoints[0].operation_id is None


def test_unknown_model_fields_are_ignored(
    contract: APIContract,
) -> None:
    data = contract.model_dump(by_alias=True)
    data["x-contract-extension"] = {"enabled": True}
    data["endpoints"][0]["x-endpoint-extension"] = "ignored"
    data["endpoints"][0]["parameters"][0]["x-parameter-extension"] = 42

    assert APIContract.model_validate(data) == contract


def test_schema_preserves_open_ended_keywords() -> None:
    raw: dict[str, Any] = {
        "type": ["object", "null"],
        "properties": {
            "id": {"type": "integer"},
            "metadata": {
                "type": "object",
                "additionalProperties": True,
            },
        },
        "required": ["id"],
        "allOf": [{"$ref": "#/$defs/base"}],
        "$defs": {"base": {"type": "object"}},
        "x-source-note": "preserve this",
    }
    schema = SchemaSpec(raw=raw)

    assert schema.raw == raw
    assert schema.type == ["object", "null"]
    assert schema.properties["id"] == {"type": "integer"}
    assert schema.required == ["id"]
    assert schema.items is None
    assert SchemaSpec.model_validate(schema.model_dump()).raw == raw


def test_explicit_empty_schema_is_not_discarded() -> None:
    data = _normalized()
    media = data["endpoints"][0]["responses"][0]["content"]["application/json"]
    media["schema_info"]["schema"] = {}

    adapted = from_normalized_dict(data)
    response = adapted.endpoints[0].responses[0]

    assert response.schema is not None
    assert response.schema.raw == {}


def test_schema_level_request_example_is_preserved(
    contract: APIContract,
) -> None:
    endpoint = _get_endpoint(contract, "addPassengerData")
    body = endpoint.request_body

    assert body is not None
    assert body.schema is not None
    assert "4/1/2025" in body.schema.raw["example"]
    assert body.examples == {}


def test_ambiguous_content_selection_is_rejected() -> None:
    data = _normalized()
    response = data["endpoints"][0]["responses"][0]
    response["preferred_content_type"] = None
    response["content"]["application/xml"] = {
        "schema_info": {"schema": {"type": "string"}}
    }

    with pytest.raises(
        ValueError,
        match="Multiple content types",
    ):
        from_normalized_dict(data)


def test_openapi_security_groups_preserve_or_and(contract: APIContract) -> None:
    data = contract.model_dump()
    data["security_schemes"] = [
        {
            "name": "apiKey",
            "type": "api_key",
            "location": "header",
            "parameter_name": "X-API-Key",
        },
        {
            "name": "bearer",
            "type": "http_bearer",
        },
    ]
    data["endpoints"][0]["security"] = {
        "required": True,
        "requirements": [
            {
                "schemes": [
                    {"name": "apiKey", "scopes": []},
                    {"name": "bearer", "scopes": ["read"]},
                ]
            }
        ],
    }

    parsed = APIContract.model_validate(data)
    security = parsed.endpoints[0].security

    assert security.required is True
    assert len(security.requirements) == 1
    assert [scheme.name for scheme in security.requirements[0].schemes] == [
        "apiKey",
        "bearer",
    ]


def test_required_endpoint_security_requires_a_requirement_group() -> None:
    with pytest.raises(ValidationError, match="needs at least one"):
        EndpointSecurity(required=True, requirements=[])


def test_optional_endpoint_security_rejects_requirement_groups() -> None:
    with pytest.raises(ValidationError, match="cannot contain"):
        EndpointSecurity(
            required=False,
            requirements=[
                SecurityRequirement(
                    schemes=[SchemeRequirement(name="apiKey")]
                )
            ],
        )


def test_unknown_security_scheme_reference_is_rejected(
    contract: APIContract,
) -> None:
    data = contract.model_dump()
    data["endpoints"][0]["security"] = {
        "required": True,
        "requirements": [
            {
                "schemes": [
                    {"name": "missingScheme", "scopes": []},
                ]
            }
        ],
    }

    with pytest.raises(ValidationError, match="unknown security scheme"):
        APIContract.model_validate(data)
