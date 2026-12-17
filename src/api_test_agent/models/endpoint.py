from __future__ import annotations

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .nfr import NFRProfile
from .common import SchemaSpec, SourceRef
from .enums import HTTPMethod, ParameterLocation
from .security import EndpointSecurity


class Parameter(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    name: str
    location: ParameterLocation
    required: bool
    schema_: SchemaSpec = Field(alias="schema")
    example: Any | None = Field(default=None)
    description: str | None = Field(default=None)

    @property
    def schema(self) -> SchemaSpec:
        return self.schema_


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    required: bool
    content_type: str | None = Field(default=None)
    schema_: SchemaSpec | None = Field(default=None, alias="schema")
    examples: dict[str, Any] = Field(default_factory=dict)

    @property
    def schema(self) -> SchemaSpec | None:
        return self.schema_


class Response(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    status_code: str
    description: str | None = Field(default=None)
    content_type: str | None = Field(default=None)
    schema_: SchemaSpec | None = Field(default=None, alias="schema")

    @property
    def schema(self) -> SchemaSpec | None:
        return self.schema_

class EndpointCard(BaseModel):
    model_config = ConfigDict(extra="ignore")

    endpoint_id: str
    method: HTTPMethod
    path: str
    summary: str | None = Field(default=None)
    description: str | None = Field(default=None)
    operation_id: str | None = Field(default=None)
    deprecated: bool = False
    parameters: list[Parameter] = Field(default_factory=list)
    request_body: RequestBody | None = Field(default=None)
    responses: list[Response] = Field(default_factory=list)
    security: EndpointSecurity

    nfr: NFRProfile | None = Field(
        default=None,
        description=(
            "Non-functional requirements explicitly documented "
            "for this endpoint."
        ),
    )

    tags: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    source_refs: list[SourceRef] = Field(default_factory=list)
