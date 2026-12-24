from __future__ import annotations

import copy
from pathlib import Path

import pytest
from pydantic import HttpUrl, ValidationError

from api_test_agent.context import (
    TestContext as BuiltContext,
    build_test_context,
)
from api_test_agent.models import (
    APIContract,
    AuthConfig,
    AuthType,
    LatencyThreshold,
    LoadProfile,
    NFRProfile,
    RunSettings,
    SourceRef,
    TestContextFile as ContextFile,
    ThresholdSet,
    Thresholds,
    load_test_context,
)
from api_test_agent.parsers import load_contract


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
OPENAPI = PACKAGE_ROOT / "examples" / "hk_passenger_openapi.yaml"
PETSTORE = PACKAGE_ROOT / "examples" / "petstore_v3.yaml"
CONTEXT = PACKAGE_ROOT / "examples" / "hk_passenger_test_context.yaml"


@pytest.fixture(scope="module")
def contract() -> APIContract:
    return load_contract(OPENAPI)


@pytest.fixture(scope="module")
def authenticated_contract() -> APIContract:
    """Petstore declares OAuth2 and API-key schemes."""

    return load_contract(PETSTORE)


@pytest.fixture(scope="module")
def context_file() -> ContextFile:
    return load_test_context(CONTEXT)


@pytest.fixture(scope="module")
def built(contract: APIContract, context_file: ContextFile) -> BuiltContext:
    return build_test_context(contract, context_file)


def _context_with(
    context_file: ContextFile,
    *,
    profile: str | None = None,
    base_url: str | None = None,
    thresholds: Thresholds | None = None,
) -> ContextFile:
    """Return a modified copy of the context file."""

    clone = context_file.model_copy(deep=True)

    if profile is not None:
        clone.run.load_profile = profile
    if base_url is not None:
        clone.run.base_url = HttpUrl(base_url)
    if thresholds is not None:
        clone.thresholds = thresholds

    return clone


def _empty_thresholds() -> Thresholds:
    return Thresholds(
        defaults=ThresholdSet(),
        per_endpoint={},
        per_profile={},
    )


def _with_contract_nfr(
    contract: APIContract,
    **nfr: float,
) -> APIContract:
    clone = contract.model_copy(deep=True)
    clone.nfr = NFRProfile(**nfr)
    return clone


def _endpoint(contract: APIContract, endpoint_id: str):
    return next(
        endpoint
        for endpoint in contract.endpoints
        if endpoint.endpoint_id == endpoint_id
    )


# ---------------------------------------------------------------------------
# Happy path, using the committed example files
# ---------------------------------------------------------------------------


def test_every_contract_endpoint_is_resolved(built: BuiltContext) -> None:
    assert len(built.endpoints) == 4
    assert built.contract_title == "HK Passenger API"
    assert built.load_profile_name == "baseline"
    assert all(
        "base URL" in warning
        for warning in built.warnings
    )


def test_example_resolves_expected_thresholds(built: BuiltContext) -> None:
    by_id = {item.endpoint.endpoint_id: item for item in built.endpoints}

    for endpoint_id in (
        "getPassengerDataByDate",
        "getYearlyAggregateData",
        "getMonthlyAggregateData",
    ):
        item = by_id[endpoint_id]
        assert item.threshold_source == "run_default"
        assert item.thresholds.latency == LatencyThreshold(
            target_ms=500,
            percentile=95,
        )
        assert item.thresholds.max_error_rate_percent == 1

    post = by_id["addPassengerData"]
    assert post.threshold_source == "endpoint_override"
    assert post.thresholds.latency == LatencyThreshold(
        target_ms=800,
        percentile=95,
    )
    assert post.thresholds.max_error_rate_percent == 0


def test_contract_reference_uses_source_hash(built: BuiltContext) -> None:
    assert built.contract_ref != ""
    assert built.contract_ref != built.contract_title
    assert len(built.contract_ref) == 64


def test_builder_does_not_mutate_inputs(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    contract_before = contract.model_dump()
    context_before = context_file.model_dump()

    build_test_context(contract, context_file)

    assert contract.model_dump() == contract_before
    assert context_file.model_dump() == context_before


# ---------------------------------------------------------------------------
# Threshold precedence
# ---------------------------------------------------------------------------


def test_profile_override_beats_run_default(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    thresholds = Thresholds(
        defaults=ThresholdSet(
            latency=LatencyThreshold(target_ms=500, percentile=95),
            max_error_rate_percent=1,
        ),
        per_profile={
            "baseline": ThresholdSet(max_error_rate_percent=5),
        },
    )

    result = build_test_context(
        contract,
        _context_with(context_file, thresholds=thresholds),
    )

    by_id = {item.endpoint.endpoint_id: item for item in result.endpoints}
    get = by_id["getPassengerDataByDate"]

    # Latency falls through to the run default.
    assert get.thresholds.latency == LatencyThreshold(
        target_ms=500,
        percentile=95,
    )
    # Error rate comes from the profile override.
    assert get.thresholds.max_error_rate_percent == 5
    assert get.threshold_source == "profile_override"


def test_endpoint_override_beats_profile_override(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    thresholds = Thresholds(
        defaults=ThresholdSet(max_error_rate_percent=1),
        per_endpoint={
            "getPassengerDataByDate": ThresholdSet(
                max_error_rate_percent=3,
            )
        },
        per_profile={
            "baseline": ThresholdSet(max_error_rate_percent=5),
        },
    )

    result = build_test_context(
        contract,
        _context_with(context_file, thresholds=thresholds),
    )

    by_id = {item.endpoint.endpoint_id: item for item in result.endpoints}

    assert (
        by_id["getPassengerDataByDate"].thresholds.max_error_rate_percent
        == 3
    )
    assert (
        by_id["getYearlyAggregateData"].thresholds.max_error_rate_percent
        == 5
    )


def test_contract_nfr_is_used_only_when_yaml_is_silent(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    with_nfr = _with_contract_nfr(
        contract,
        latency_target_ms=300,
        latency_percentile=95,
    )

    silent = build_test_context(
        with_nfr,
        _context_with(context_file, thresholds=_empty_thresholds()),
    )
    explicit = build_test_context(with_nfr, context_file)

    silent_get = next(
        item
        for item in silent.endpoints
        if item.endpoint.endpoint_id == "getPassengerDataByDate"
    )
    explicit_get = next(
        item
        for item in explicit.endpoints
        if item.endpoint.endpoint_id == "getPassengerDataByDate"
    )

    assert silent_get.thresholds.latency == LatencyThreshold(
        target_ms=300,
        percentile=95,
    )
    assert silent_get.threshold_source == "contract_nfr"

    # The YAML default wins over the contract NFR.
    assert explicit_get.thresholds.latency == LatencyThreshold(
        target_ms=500,
        percentile=95,
    )
    assert explicit_get.threshold_source == "run_default"


def test_yaml_threshold_deviation_from_nfr_is_warned(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    with_nfr = _with_contract_nfr(
        contract,
        latency_target_ms=300,
        latency_percentile=95,
    )

    result = build_test_context(with_nfr, context_file)

    assert any(
        "differ from the contract NFR" in warning
        and "p95 latency 500ms" in warning
        and "p95 latency 300ms" in warning
        for warning in result.warnings
    )


def test_endpoint_nfr_is_preferred_for_deviation_warning(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    clone = contract.model_copy(deep=True)
    clone.nfr = NFRProfile(
        latency_target_ms=300,
        latency_percentile=95,
    )
    _endpoint(clone, "addPassengerData").nfr = NFRProfile(
        latency_target_ms=800,
        latency_percentile=95,
    )

    # The run uses 900ms, matching neither the endpoint nor the contract NFR.
    thresholds = Thresholds(
        defaults=ThresholdSet(
            latency=LatencyThreshold(target_ms=900, percentile=95),
        ),
        per_endpoint={},
        per_profile={},
    )

    result = build_test_context(
        clone,
        _context_with(context_file, thresholds=thresholds),
    )

    post_warning = next(
        warning
        for warning in result.warnings
        if "'addPassengerData'" in warning
    )

    # Compared against the endpoint's 800ms, not the contract's 300ms.
    assert "p95 latency 800ms" in post_warning
    assert "p95 latency 300ms" not in post_warning


def test_non_p95_contract_nfr_is_carried_through(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    with_nfr = _with_contract_nfr(
        contract,
        latency_target_ms=400,
        latency_percentile=99,
    )

    result = build_test_context(
        with_nfr,
        _context_with(context_file, thresholds=_empty_thresholds()),
    )

    latency = result.endpoints[0].thresholds.latency
    assert latency is not None
    assert latency.percentile == 99
    assert latency.target_ms == 400


def test_availability_does_not_become_an_error_rate(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    with_nfr = _with_contract_nfr(contract, availability_target=99.9)

    result = build_test_context(
        with_nfr,
        _context_with(context_file, thresholds=_empty_thresholds()),
    )

    assert all(
        item.thresholds.max_error_rate_percent is None
        for item in result.endpoints
    )


def test_undocumented_endpoint_in_thresholds_warns(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    clone = context_file.model_copy(deep=True)
    clone.thresholds.per_endpoint["notAnEndpoint"] = ThresholdSet(
        max_error_rate_percent=2,
    )

    result = build_test_context(contract, clone)

    assert any(
        "notAnEndpoint" in warning for warning in result.warnings
    )


# ---------------------------------------------------------------------------
# Base URL handling
# ---------------------------------------------------------------------------


def test_matching_base_url_does_not_warn(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    """HttpUrl adds a trailing slash; comparison must ignore it."""

    result = build_test_context(
        contract,
        _context_with(context_file, base_url="http://localhost:8080"),
    )

    assert not any(
        "base URL" in warning for warning in result.warnings
    )


def test_unlisted_base_url_warns(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    result = build_test_context(
        contract,
        _context_with(context_file, base_url="http://localhost:9999"),
    )

    assert any(
        "localhost:9999" in warning for warning in result.warnings
    )


def test_trailing_slash_variants_are_equivalent(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    with_slash = build_test_context(
        contract,
        _context_with(context_file, base_url="http://localhost:8080/"),
    )
    without_slash = build_test_context(
        contract,
        _context_with(context_file, base_url="http://localhost:8080"),
    )

    assert not any("base URL" in w for w in with_slash.warnings)
    assert not any("base URL" in w for w in without_slash.warnings)


# ---------------------------------------------------------------------------
# Staged-profile safety
# ---------------------------------------------------------------------------


def test_staged_profile_on_localhost_is_allowed(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    result = build_test_context(
        contract,
        _context_with(
            context_file,
            profile="stress",
            base_url="http://localhost:8080",
        ),
    )

    assert result.load_profile_name == "stress"
    assert isinstance(result.load_profile, LoadProfile)
    assert result.load_profile.stages is not None


def test_staged_profile_on_remote_host_is_rejected(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    with pytest.raises(ValueError, match="may only target an allowed host"):
        build_test_context(
            contract,
            _context_with(
                context_file,
                profile="stress",
                base_url="https://api.example.com",
            ),
        )


def test_staged_profile_on_allowlisted_host_is_allowed(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    result = build_test_context(
        contract,
        _context_with(
            context_file,
            profile="stress",
            base_url="https://api.example.com",
        ),
        allowed_hosts=("api.example.com",),
    )

    assert result.load_profile_name == "stress"


def test_staged_profile_port_does_not_defeat_loopback_check(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    result = build_test_context(
        contract,
        _context_with(
            context_file,
            profile="stress",
            base_url="http://127.0.0.1:18080",
        ),
    )

    assert result.load_profile_name == "stress"


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


def test_credentials_are_carried_into_the_context(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    result = build_test_context(contract, context_file)

    assert result.auth.type is AuthType.NONE
    assert result.auth.credentials == {}


def test_auth_requested_without_declared_schemes_is_rejected(
    contract: APIContract,
    context_file: ContextFile,
) -> None:
    clone = context_file.model_copy(deep=True)
    clone.auth = AuthConfig(
        type=AuthType.API_KEY,
        credentials={"api_key": "value"},
    )

    with pytest.raises(ValueError, match="declares no authentication"):
        build_test_context(contract, clone)


def test_auth_none_is_rejected_for_authenticated_api(
    authenticated_contract: APIContract,
    context_file: ContextFile,
) -> None:
    with pytest.raises(ValueError, match="auth.type='none'"):
        build_test_context(authenticated_contract, context_file)


def test_matching_credentials_are_accepted_for_declared_scheme(
    authenticated_contract: APIContract,
    context_file: ContextFile,
) -> None:
    clone = context_file.model_copy(deep=True)
    clone.auth = AuthConfig(
        type=AuthType.OAUTH2,
        credentials={"petstore_auth": "token"},
    )

    result = build_test_context(authenticated_contract, clone)

    assert result.auth.type is AuthType.OAUTH2


def test_oauth_credentials_missing_are_rejected(
    authenticated_contract: APIContract,
    context_file: ContextFile,
) -> None:
    clone = context_file.model_copy(deep=True)
    clone.auth = AuthConfig(type=AuthType.OAUTH2, credentials={})

    with pytest.raises(ValueError, match="No credentials supplied"):
        build_test_context(authenticated_contract, clone)


def test_credentials_are_not_leaked_in_the_context_dump(
    authenticated_contract: APIContract,
    context_file: ContextFile,
) -> None:
    clone = context_file.model_copy(deep=True)
    clone.auth = AuthConfig(
        type=AuthType.API_KEY,
        credentials={"api_key": "sk-secret-value"},
    )

    result = build_test_context(authenticated_contract, clone)

    assert "sk-secret-value" not in result.model_dump_json()
    assert "sk-secret-value" not in repr(result)
