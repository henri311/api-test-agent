from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from api_test_agent.models import (
    APIContract,
    AuthConfig,
    AuthType,
    EndpointCard,
    LoadProfile,
    NFRProfile,
    TestContextFile,
    ThresholdSet,
    LatencyThreshold,
)


class ResolvedEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: EndpointCard
    thresholds: ThresholdSet
    threshold_source: str


class TestContext(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
    )

    contract_ref: str
    contract_title: str
    base_url: str
    auth: AuthConfig
    load_profile_name: str
    load_profile: LoadProfile
    endpoints: list[ResolvedEndpoint] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _auth_type_name(auth_type: AuthType) -> str:
    return auth_type.value


def _validate_auth(contract: APIContract, auth: AuthConfig, warnings: list[str],) -> None:
    schemes = contract.security_schemes

    if not schemes:
        if auth.type != AuthType.NONE:
            raise ValueError(
                "The API declares no authentication schemes, but the "
                f"test context requests {_auth_type_name(auth.type)!r}"
            )
        return

    scheme_names = [scheme.name for scheme in schemes]

    if auth.type == AuthType.NONE:
        names = ", ".join(repr(name) for name in scheme_names)
        raise ValueError(
            "The API declares authentication schemes but the test context "
            f"uses auth.type='none'; API schemes: {names}"
        )

    matching = [
        scheme
        for scheme in schemes
        if scheme.type == auth.type
    ]

    if not matching:
        declared = ", ".join(
            f"{scheme.name!r} ({scheme.type.value})"
            for scheme in schemes
        )
        raise ValueError(
            f"No API authentication scheme matches "
            f"{_auth_type_name(auth.type)!r}; declared schemes: {declared}"
        )

    configured = [
        scheme.name
        for scheme in matching
        if auth.credentials.get(scheme.name)
    ]

    if not configured:
        names = ", ".join(repr(scheme.name) for scheme in matching)
        raise ValueError(
            "No credentials supplied for any authentication scheme "
            f"matching {_auth_type_name(auth.type)!r}; expected one of: "
            f"{names}"
        )

    unconfigured = [
        scheme.name
        for scheme in matching
        if scheme.name not in configured
    ]

    if unconfigured:
        # The context still selects one auth type for the whole run. Keep
        # the warning explicit so a caller is not surprised by which
        # matching scheme is used.
        warnings.append(
            f"Credentials supplied for {configured} but not for "
            f"{unconfigured}; OpenAPI treats these schemes as "
            "alternatives, but this run context has one selected auth "
            "type and will use configured schemes only"
        )


def _hostname(value: str) -> str | None:
    return urlparse(value).hostname


def _is_allowed_host(
    base_url: str,
    allowed_hosts: Iterable[str],
) -> bool:
    hostname = _hostname(base_url)

    if hostname is None:
        return False

    normalised_hostname = hostname.rstrip(".").lower()
    normalised_allowed = {
        host.strip().rstrip(".").lower()
        for host in allowed_hosts
    }

    return normalised_hostname in normalised_allowed


def _peak_users(profile: LoadProfile) -> int | None:
    if profile.stages is not None:
        return max(stage.target_users for stage in profile.stages)

    return profile.users


def _warn_about_rate_limit(
    contract: APIContract,
    profile_name: str,
    profile: LoadProfile,
    warnings: list[str],
) -> None:
    nfr = contract.nfr

    if (
        nfr.rate_limit is None
        or nfr.rate_limit_window_seconds is None
    ):
        return

    documented_rate = (
        nfr.rate_limit / nfr.rate_limit_window_seconds
    )
    peak_users = _peak_users(profile)

    if peak_users is None:
        return

    if peak_users > documented_rate:
        warnings.append(
            f"Load profile {profile_name!r} has peak concurrency "
            f"{peak_users}, which exceeds the documented rate limit of "
            f"{documented_rate:g} requests per second under the "
            "one-request-per-user-per-second assumption"
        )


def _value_from_thresholds(
    thresholds: ThresholdSet,
    field: str,
) -> float | LatencyThreshold | None:
    return getattr(thresholds, field)


def _format_value(value: float | LatencyThreshold) -> str:
    """Render a numeric or compound threshold for a warning message."""
    if isinstance(value, LatencyThreshold):
        return (
            f"p{value.percentile:g} latency {value.target_ms:g}ms"
        )
    return f"{value:g}"


def _contract_threshold(nfr: NFRProfile, field: str) -> float | LatencyThreshold | None:
    if field == "latency":
        if nfr.latency_target_ms is None or nfr.latency_percentile is None:
            return None
        return LatencyThreshold(
            target_ms=nfr.latency_target_ms,
            percentile=nfr.latency_percentile,
        )

    if field == "max_error_rate_percent":
        return None  # availability is not an error-rate threshold

    raise ValueError(f"Unsupported threshold field: {field!r}")

def _resolve_thresholds(endpoint: EndpointCard, context_file: TestContextFile, profile_name: str,
    contract: APIContract, warnings: list[str],) -> tuple[ThresholdSet, str]:
    endpoint_override = context_file.thresholds.per_endpoint.get(
        endpoint.endpoint_id
    )
    profile_override = context_file.thresholds.per_profile.get(
        profile_name
    )
    defaults = context_file.thresholds.defaults

    endpoint_nfr = endpoint.nfr
    contract_nfr = contract.nfr

    values: dict[str, object] = {}
    sources: list[str] = []

    for field in ("latency", "max_error_rate_percent"):
        selected_source: str | None = None
        selected_value: float | LatencyThreshold | None = None

        candidates = (
            ("endpoint_override", endpoint_override),
            ("profile_override", profile_override),
            ("run_default", defaults),
        )

        for source_name, candidate in candidates:
            if candidate is None:
                continue

            candidate_value = _value_from_thresholds(candidate, field)
            if candidate_value is not None:
                selected_source = source_name
                selected_value = candidate_value
                break

        if selected_source is None:
            endpoint_value = (
                None
                if endpoint_nfr is None
                else _contract_threshold(endpoint_nfr, field) #endpoint nfr overrides contract nfr
            )

            if endpoint_value is not None:
                selected_source = "contract_nfr"
                selected_value = endpoint_value
            else:
                contract_value = _contract_threshold(contract_nfr, field)
                if contract_value is not None:
                    selected_source = "contract_nfr"
                    selected_value = contract_value

        values[field] = selected_value

        if selected_source is not None:
            sources.append(selected_source)

    if "endpoint_override" in sources:
        threshold_source = "endpoint_override"
    elif "profile_override" in sources:
        threshold_source = "profile_override"
    elif "run_default" in sources:
        threshold_source = "run_default"
    else:
        threshold_source = "contract_nfr"

    resolved = ThresholdSet(**values)

    _warn_about_threshold_deviation(
        endpoint,
        resolved,
        contract,
        warnings,
    )

    return resolved, threshold_source
def _normalise_url(url: str) -> str:
    return url.rstrip("/")
def _effective_nfr(endpoint: EndpointCard, contract: APIContract,) -> NFRProfile:
    return endpoint.nfr if endpoint.nfr is not None else contract.nfr
def _warn_about_threshold_deviation(endpoint: EndpointCard, resolved: ThresholdSet, contract: APIContract,
    warnings: list[str],) -> None:
    contract_values = {
        field: _contract_threshold(_effective_nfr(endpoint, contract), field)
        for field in ("latency", "max_error_rate_percent")
    }

    differences: list[str] = []

    for field, resolved_value in (
        ("latency", resolved.latency),
        ("max_error_rate_percent", resolved.max_error_rate_percent),
    ):
        contract_value = contract_values[field]

        if (
            resolved_value is not None
            and contract_value is not None
            and resolved_value != contract_value
        ):
            differences.append(
                f"{field} is {_format_value(resolved_value)} in the run "
                f"versus {_format_value(contract_value)} in the contract"
            )

    if differences:
        warnings.append(
            f"Thresholds for endpoint {endpoint.endpoint_id!r} differ "
            f"from the contract NFR: {'; '.join(differences)}"
        )


def _warn_about_undocumented_endpoints(
    contract: APIContract,
    context_file: TestContextFile,
    warnings: list[str],
) -> None:
    endpoint_ids = {
        endpoint.endpoint_id
        for endpoint in contract.endpoints
    }

    for configured_id in context_file.thresholds.per_endpoint:
        if configured_id not in endpoint_ids:
            warnings.append(
                f"Threshold configuration names undocumented endpoint "
                f"{configured_id!r}"
            )


def build_test_context(
    contract: APIContract,
    context_file: TestContextFile,
    allowed_hosts: Iterable[str] = (
        "localhost",
        "127.0.0.1",
        "::1",
    ),
) -> TestContext:
    """Bind a user-authored context file to an API contract.

    ``allowed_hosts`` controls where staged profiles may run. It defaults
    to loopback hosts only.
    """
    warnings: list[str] = []
    _validate_auth(contract, context_file.auth, warnings)

    base_url = str(context_file.run.base_url)
    normalised = _normalise_url(base_url)
    contract_servers = set(_normalise_url(s) for s in contract.servers)


    if normalised not in contract_servers:
        warnings.append(
            f"Run base URL {base_url!r} is not listed among the "
            "servers in the API specification"
        )

    profile_name = context_file.run.load_profile
    profile = context_file.load_profiles[profile_name]

    if profile.stages is not None and not _is_allowed_host(
        base_url,
        allowed_hosts,
    ):
        raise ValueError(
            f"Staged load profile {profile_name!r} may only target an "
            f"allowed host; base URL {base_url!r} is not loopback or "
            "otherwise authorised"
        )

    _warn_about_rate_limit(
        contract,
        profile_name,
        profile,
        warnings,
    )

    _warn_about_undocumented_endpoints(
        contract,
        context_file,
        warnings,
    )

    resolved_endpoints: list[ResolvedEndpoint] = []

    for endpoint in contract.endpoints:
        thresholds, threshold_source = _resolve_thresholds(
            endpoint=endpoint,
            context_file=context_file,
            profile_name=profile_name,
            contract=contract,
            warnings=warnings,
        )

        resolved_endpoints.append(
            ResolvedEndpoint(
                endpoint=endpoint,
                thresholds=thresholds,
                threshold_source=threshold_source,
            )
        )

    contract_ref = contract.source.content_hash or contract.title

    return TestContext(
        contract_ref=contract_ref,
        contract_title=contract.title,
        base_url=base_url,
        auth=context_file.auth,
        load_profile_name=profile_name,
        load_profile=profile,
        endpoints=resolved_endpoints,
        warnings=warnings,
    )
