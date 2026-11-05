from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .enums import AuthType, ParameterLocation


class AuthScheme(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    type: AuthType
    location: ParameterLocation | None = Field(default=None)
    parameter_name: str | None = Field(default=None)
    scheme: str | None = Field(default=None)
    scopes: list[str] = Field(default_factory=list)


class SecurityRequirement(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    scopes: list[str] = Field(default_factory=list)


class EndpointSecurity(BaseModel):
    model_config = ConfigDict(extra="ignore")

    required: bool
    requirements: list[SecurityRequirement] = Field(default_factory=list)