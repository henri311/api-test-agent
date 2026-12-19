from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .enums import AuthType, ParameterLocation


class AuthScheme(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    type: AuthType
    location: ParameterLocation | None = Field(default=None)
    parameter_name: str | None = Field(default=None)
    scheme: str | None = Field(default=None)
    scopes: list[str] = Field(default_factory=list)


class SchemeRequirement(BaseModel):
    """One security scheme used inside an OpenAPI requirement group."""

    model_config = ConfigDict(extra="ignore")

    name: str
    scopes: list[str] = Field(default_factory=list)


class SecurityRequirement(BaseModel):
    """One OpenAPI security requirement block.

    A block is an AND of its schemes. A list of blocks at the endpoint
    level is an OR because any one valid block authenticates the request.
    """

    model_config = ConfigDict(extra="ignore")

    schemes: list[SchemeRequirement] = Field(min_length=1)


class EndpointSecurity(BaseModel):
    model_config = ConfigDict(extra="ignore")

    required: bool
    requirements: list[SecurityRequirement] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_requirement_groups(self) -> EndpointSecurity:
        if self.required and not self.requirements:
            raise ValueError(
                "A required endpoint security block needs at least one "
                "requirement group"
            )

        if not self.required and self.requirements:
            raise ValueError(
                "An optional endpoint security block cannot contain "
                "requirement groups"
            )

        return self

    def supports_template_auth(self) -> bool:
        """Return whether the current template generators can execute auth.

        M6 deliberately supports one required scheme in one requirement
        group. OR alternatives and multi-scheme AND groups are retained in
        the model for later planning and generation stages.
        """

        if not self.required:
            return True

        if len(self.requirements) != 1:
            return False

        return len(self.requirements[0].schemes) == 1

    supports_m6_auth = supports_template_auth

    def supports_llm_auth(self) -> bool:
        """Return whether the planner can represent every auth alternative."""

        if not self.required:
            return True

        return bool(self.requirements) and all(
            requirement.schemes
            for requirement in self.requirements
        )
