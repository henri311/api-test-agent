from __future__ import annotations

import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import SourceRef
from .endpoint import EndpointCard
from .enums import ParameterLocation
from .nfr import NFRProfile
from .security import AuthScheme


_PATH_PARAMETER = re.compile(r"\{([^{}]+)\}")


class APIContract(BaseModel):
    """Top-level API contract.

    Global non-functional requirements are stored in ``nfr``.
    Endpoint-specific non-functional requirements are stored in each
    endpoint's ``nfr`` field.

    Requirements are not automatically inherited from the global profile.
    Execution load is configured separately.
    """

    model_config = ConfigDict(extra="ignore")

    title: str
    version: str
    description: str | None = Field(default=None)
    base_url: str | None = Field(default=None)
    servers: list[str] = Field(default_factory=list)
    endpoints: list[EndpointCard] = Field(default_factory=list)
    security_schemes: list[AuthScheme] = Field(default_factory=list)

    nfr: NFRProfile = Field(
        default_factory=NFRProfile,
        description=(
            "API-wide non-functional requirements. "
            "Endpoint-specific requirements belong on "
            "EndpointCard.nfr. Execution load is configured separately. "
            "Global requirements are not automatically applied to "
            "individual endpoints."
        ),
    )

    source: SourceRef

    @model_validator(mode="after")
    def validate_endpoint_invariants(self) -> Self:
        seen: set[str] = set()
        scheme_names = {scheme.name for scheme in self.security_schemes}

        for endpoint in self.endpoints:
            if endpoint.endpoint_id in seen:
                raise ValueError(
                    f"Duplicate endpoint_id: {endpoint.endpoint_id!r}"
                )
            seen.add(endpoint.endpoint_id)

            template_names = set(_PATH_PARAMETER.findall(endpoint.path))
            declared_names = {
                parameter.name
                for parameter in endpoint.parameters
                if parameter.location == ParameterLocation.PATH
            }

            missing = template_names - declared_names
            if missing:
                names = ", ".join(sorted(missing))
                raise ValueError(
                    f"Endpoint {endpoint.endpoint_id!r} has undeclared "
                    f"path parameter(s): {names}"
                )

            for requirement in endpoint.security.requirements:
                unknown = {
                    scheme.name
                    for scheme in requirement.schemes
                    if scheme.name not in scheme_names
                }
                if unknown:
                    names = ", ".join(sorted(unknown))
                    raise ValueError(
                        f"Endpoint {endpoint.endpoint_id!r} references "
                        f"unknown security scheme(s): {names}"
                    )

        return self
