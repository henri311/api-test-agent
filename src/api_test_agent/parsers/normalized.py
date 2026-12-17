from __future__ import annotations

from typing import Any

from api_test_agent.models import (
    APIContract,
    AuthScheme,
    AuthType,
    EndpointCard,
    EndpointSecurity,
    HTTPMethod,
    NFRProfile,
    Parameter,
    ParameterLocation,
    RequestBody,
    Response,
    SchemaSpec,
    SchemeRequirement,
    SecurityRequirement,
    SourceRef,
)


def _select_content(
    owner: dict[str, Any],
) -> tuple[str | None, dict[str, Any] | None]:
    """Select the parser's preferred media type without guessing."""
    content = owner.get("content", {})
    preferred = owner.get("preferred_content_type")

    if preferred is not None:
        if preferred not in content:
            raise ValueError(
                f"preferred_content_type {preferred!r} is absent from content"
            )
        return preferred, content[preferred]

    if not content:
        return None, None

    if len(content) == 1:
        content_type = next(iter(content))
        return content_type, content[content_type]

    raise ValueError(
        "Multiple content types are present without preferred_content_type; "
        "the contract has only one content_type field"
    )


def _extract_schema(
    media: dict[str, Any] | None,
) -> SchemaSpec | None:
    if media is None:
        return None

    schema_info = media.get("schema_info")
    if schema_info is None:
        return None

    raw_schema = schema_info.get("schema")
    if raw_schema is None:
        return None

    # Preserve an explicitly empty schema if it exists in the artifact.
    return SchemaSpec(raw=raw_schema)


def _parameters(grouped: dict[str, Any]) -> list[Parameter]:
    result: list[Parameter] = []

    for location in ParameterLocation:
        for item in grouped.get(location.value, []):
            supplied_location = item.get("in")
            if supplied_location is not None and supplied_location != location.value:
                raise ValueError(
                    f"Parameter {item.get('name')!r} is grouped under "
                    f"{location.value!r} but declares in={supplied_location!r}"
                )

            examples = item.get("examples", {})
            result.append(
                Parameter(
                    name=item["name"],
                    location=location,
                    required=item["required"],
                    schema=SchemaSpec(raw=item["schema"]),
                    example=examples.get("example"),
                    description=item.get("description"),
                )
            )

    return result


def _request_body(
    item: dict[str, Any] | None,
) -> RequestBody | None:
    if item is None:
        return None

    content_type, media = _select_content(item)

    return RequestBody(
        required=item["required"],
        content_type=content_type,
        schema=_extract_schema(media),
        examples={} if media is None else media.get("examples", {}),
    )


def _response(item: dict[str, Any]) -> Response:
    content_type, media = _select_content(item)

    return Response(
        status_code=item["status_code"],
        description=item.get("description"),
        content_type=content_type,
        schema=_extract_schema(media),
    )


def _security(item: dict[str, Any]) -> EndpointSecurity:
    requirements: list[SecurityRequirement] = []
    raw_requirements = item.get("requirements", [])
    if not isinstance(raw_requirements, list):
        raise ValueError("security requirements must be a list")

    for requirement in raw_requirements:
        if not isinstance(requirement, dict):
            continue

        group = requirement.get("schemes")

        # New normalized artifacts store one OpenAPI requirement object as
        # a group. Accept a legacy flat item as a one-scheme group for old
        # artifacts and existing callers.
        if group is None:
            if "scheme_name" in requirement:
                group = [requirement]
            elif isinstance(requirement.get("name"), str):
                group = [
                    {
                        "scheme_name": requirement["name"],
                        "scopes": requirement.get("scopes") or [],
                    }
                ]
            else:
                # Fallback for an OpenAPI-style mapping passed directly.
                group = [
                    {"scheme_name": name, "scopes": scopes or []}
                    for name, scopes in requirement.items()
                ]

        if not isinstance(group, list):
            raise ValueError("a security requirement group must be a list")

        schemes: list[SchemeRequirement] = []
        for scheme in group:
            if not isinstance(scheme, dict):
                continue

            scheme_name = scheme.get("scheme_name", scheme.get("name"))
            if not isinstance(scheme_name, str) or not scheme_name:
                continue

            schemes.append(
                SchemeRequirement(
                    name=scheme_name,
                    scopes=scheme.get("scopes") or [],
                )
            )

        if schemes:
            requirements.append(SecurityRequirement(schemes=schemes))

    required = item["auth_required"]
    if required and not requirements:
        raise ValueError(
            "auth_required=True needs at least one security requirement"
        )

    return EndpointSecurity(
        required=required,
        requirements=requirements,
    )


def _auth_scheme(name: str, item: dict[str, Any]) -> AuthScheme:
    """Accept model-style types or standard OpenAPI security schemes."""
    raw_type = item["type"]
    scheme = item.get("scheme")

    if raw_type == "http":
        if not isinstance(scheme, str):
            raise ValueError(f"HTTP auth scheme {name!r} has no scheme")

        http_types = {
            "basic": AuthType.HTTP_BASIC,
            "bearer": AuthType.HTTP_BEARER,
        }
        try:
            auth_type = http_types[scheme.lower()]
        except KeyError as exc:
            raise ValueError(
                f"Unsupported HTTP authentication scheme: {scheme!r}"
            ) from exc
    elif raw_type == "apiKey":
        auth_type = AuthType.API_KEY
    elif raw_type == "openIdConnect":
        auth_type = AuthType.OPENID_CONNECT
    else:
        auth_type = AuthType(raw_type)

    scopes = item.get("scopes")
    if scopes is None:
        scope_names: dict[str, None] = {}
        for flow in item.get("flows", {}).values():
            for scope in flow.get("scopes", {}):
                scope_names[scope] = None
        scopes = list(scope_names)

    return AuthScheme(
        name=name,
        type=auth_type,
        location=item.get("location", item.get("in")),
        parameter_name=item.get(
            "parameter_name",
            item.get("name") if auth_type == AuthType.API_KEY else None,
        ),
        scheme=scheme,
        scopes=scopes,
    )


def _endpoint(
    item: dict[str, Any],
    source: SourceRef,
) -> EndpointCard:
    method = HTTPMethod(item["method"])
    path = item["path"]
    operation_id = item.get("operation_id")

    # Preserve the existing adapter's identifier behavior.
    endpoint_id = operation_id or (
        f"{method.value}_{path}".replace("{", "").replace("}", "")
    )

    return EndpointCard(
        endpoint_id=endpoint_id,
        method=method,
        path=path,
        summary=item.get("summary"),
        description=item.get("description"),
        operation_id=operation_id,
        deprecated=item.get("deprecated", False),
        parameters=_parameters(item.get("parameters", {})),
        request_body=_request_body(item.get("request_body")),
        responses=[
            _response(response)
            for response in item.get("responses", [])
        ],
        security=_security(item["security"]),
        tags=item.get("tags", []),
        confidence=None,
        source_refs=[source.model_copy()],
    )


def from_normalized_dict(
    data: dict,
    source: SourceRef | None = None,
) -> APIContract:
    """Convert the existing normalized artifact format to a contract.

    An explicit source overrides the artifact's source block. Otherwise,
    provenance is taken from the artifact, not its current file location.

    Pydantic validates the resulting models and contract invariants.
    SchemaSpec's optional strict schema checks are not invoked here,
    matching the original adapter.
    """
    if not isinstance(data, dict):
        raise ValueError(
            "Expected a normalized artifact object, "
            f"got {type(data).__name__}"
        )

    if source is None:
        source_data = data["source"]
        source = SourceRef(
            document=source_data["path"],
            content_hash=source_data.get("content_hash"),
        )

    api = data["api"]

    return APIContract(
        title=api["title"],
        version=api["version"],
        description=api.get("description"),
        base_url=api.get("base_url"),
        servers=[server["url"] for server in api.get("servers", [])],
        endpoints=[
            _endpoint(endpoint, source)
            for endpoint in data["endpoints"]
        ],
        security_schemes=[
            _auth_scheme(name, scheme)
            for name, scheme in data.get("security_schemes", {}).items()
        ],
        # The existing parser artifact contains no explicit NFR values.
        nfr=NFRProfile(),
        source=source,
    )
