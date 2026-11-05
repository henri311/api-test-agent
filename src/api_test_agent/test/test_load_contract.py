from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from api_test_agent.models import APIContract, HTTPMethod, ParameterLocation
from api_test_agent.parsers import load_contract


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
OPENAPI = PACKAGE_ROOT / "examples" / "hk_passenger_openapi.yaml"


@pytest.fixture(scope="module")
def contract() -> APIContract:
    return load_contract(OPENAPI)


def test_openapi_yaml_loads(contract: APIContract) -> None:
    assert contract.title == "HK Passenger API"
    assert contract.version == "1.0.0"
    assert contract.base_url == "http://localhost:8080"
    assert contract.servers == ["http://localhost:8080"]
    assert len(contract.endpoints) == 4


def test_endpoint_cards_for_both_methods(contract: APIContract) -> None:
    by_id = {endpoint.endpoint_id: endpoint for endpoint in contract.endpoints}

    get = by_id["getPassengerDataByDate"]
    assert get.method is HTTPMethod.GET
    assert get.request_body is None
    assert {
        parameter.name
        for parameter in get.parameters
        if parameter.location is ParameterLocation.PATH
    } == {"year", "month", "date"}

    post = by_id["addPassengerData"]
    assert post.method is HTTPMethod.POST
    assert post.request_body is not None
    assert post.request_body.required is True
    assert post.request_body.schema is not None
    assert post.request_body.schema.type == "object"


def test_no_security_in_example(contract: APIContract) -> None:
    """The example API declares no authentication."""

    assert contract.security_schemes == []
    assert all(
        not endpoint.security.required for endpoint in contract.endpoints
    )


def test_no_nfr_values_are_invented(contract: APIContract) -> None:
    """Thresholds live in test_context.yaml, not in the API contract."""

    assert contract.nfr.model_dump() == {
        "rate_limit": None,
        "rate_limit_window_seconds": None,
        "latency_target_ms": None,
        "latency_percentile": None,
        "throughput_target": None,
        "availability_target": None,
    }
    assert all(endpoint.nfr is None for endpoint in contract.endpoints)


def test_json_openapi_document_loads(
    tmp_path: Path,
    contract: APIContract,
) -> None:
    """A .json file holding an OpenAPI document is parsed as a spec."""

    data = yaml.safe_load(OPENAPI.read_text(encoding="utf-8"))
    json_path = tmp_path / "openapi.json"
    json_path.write_text(json.dumps(data), encoding="utf-8")

    loaded = load_contract(json_path)

    assert loaded.title == contract.title
    assert len(loaded.endpoints) == len(contract.endpoints)


def test_unknown_document_shape_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "unknown.json"
    path.write_text(json.dumps({"foo": "bar"}), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown.json"):
        load_contract(path)


def test_non_openapi_json_is_rejected(tmp_path: Path) -> None:
    """An info block alone is not enough; paths must also be present."""

    path = tmp_path / "not-openapi.json"
    path.write_text(
        json.dumps({"info": {"title": "Not an API", "version": "1.0"}}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="not-openapi.json"):
        load_contract(path)


def test_unsupported_extension_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "openapi.txt"
    path.write_text("openapi: 3.0.0\npaths: {}", encoding="utf-8")

    with pytest.raises(ValueError, match=r"\.txt"):
        load_contract(path)


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_contract(tmp_path / "does-not-exist.yaml")
