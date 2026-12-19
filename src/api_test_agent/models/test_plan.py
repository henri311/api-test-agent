from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .security import SecurityRequirement


class TestCategory(StrEnum):
    """How a planned test exercises the API."""

    __test__ = False

    FUNCTIONAL = "functional"
    NEGATIVE = "negative"
    BOUNDARY = "boundary"
    PERFORMANCE = "performance"


class StatusCodeAssertion(BaseModel):
    """The response must carry one exact status code."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["status_code"] = "status_code"
    expected: int = Field(ge=100, le=599)
    detail: str | None = None


class StatusClassAssertion(BaseModel):
    """The response must fall in a status class, such as any 4xx."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["status_class"] = "status_class"
    status_class: int = Field(ge=1, le=5)
    detail: str | None = None

    @property
    def low(self) -> int:
        return self.status_class * 100

    @property
    def high(self) -> int:
        return self.low + 99


class SchemaAssertion(BaseModel):
    """The response body must conform to the endpoint's response schema."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["schema"] = "schema"
    detail: str | None = None


class LatencyAssertion(BaseModel):
    """A percentile of response times must stay under a target."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["latency"] = "latency"
    target_ms: float = Field(gt=0)
    percentile: float = Field(gt=0, le=100)
    detail: str | None = None


class ErrorRateAssertion(BaseModel):
    """A share of failed requests must stay under a maximum."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["error_rate"] = "error_rate"
    max_error_rate_percent: float = Field(ge=0, le=100)
    detail: str | None = None


Assertion = Annotated[
    Union[
        StatusCodeAssertion,
        StatusClassAssertion,
        SchemaAssertion,
        LatencyAssertion,
        ErrorRateAssertion,
    ],
    Field(discriminator="kind"),
]


class PlannedTest(BaseModel):
    """One tool-neutral test case.

    The plan names the operation and the values to send; it never mentions
    pytest or JMeter. That is what lets the same plan be rendered into
    either framework, and what makes the template-versus-agent comparison
    meaningful.
    """

    model_config = ConfigDict(extra="forbid")

    __test__ = False

    test_id: str
    endpoint_id: str
    category: TestCategory
    description: str

    # Values to send, keyed by parameter location ("path", "query",
    # "header", "cookie") plus "body" for a request payload.
    inputs: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Two-level request inputs. The outer keys must be parameter "
            "locations: 'path', 'query', 'header', or 'cookie', plus "
            "'body' for a JSON request payload. Each value is an object "
            "mapping parameter names to their values. Never place "
            "parameter names directly at the outer level."
        ),
    )

    assertions: list[Assertion] = Field(default_factory=list)

    # True when this case expects valid credentials. The plan records
    # scheme names and groups, never credential values.
    requires_auth: bool = False

    # The security requirement selected for this case. A single entry is
    # one OpenAPI-shaped group: schemes inside it are required together
    # (AND). Multiple entries are alternatives (OR). Empty means public.
    security: list[SecurityRequirement] = Field(default_factory=list)

    @property
    def selected_security(self) -> SecurityRequirement | None:
        """Return the sole requirement group, when there is exactly one."""

        if not self.security:
            return None
        if len(self.security) != 1:
            return None
        return self.security[0]

    @property
    def selected_scheme(self) -> str | None:
        """Return the sole scheme name, when one is unambiguous."""

        requirement = self.selected_security
        if requirement is None or len(requirement.schemes) != 1:
            return None
        return requirement.schemes[0].name

    @model_validator(mode="after")
    def validate_auth_shape(self) -> PlannedTest:
        if self.requires_auth and not self.security:
            raise ValueError(
                "requires_auth=True needs one selected security requirement "
                "containing at least one scheme"
            )

        if not self.requires_auth and self.security:
            raise ValueError(
                "A test that does not require authentication must not "
                "carry selected security requirements"
            )

        return self

    # Parameter dependencies between calls. Empty in M6; the semantic
    # property dependency graph is out of scope.
    dependencies: list[str] = Field(default_factory=list)


class TestPlan(BaseModel):
    """The collection of cases generated for one contract."""

    model_config = ConfigDict(extra="forbid")

    __test__ = False

    plan_id: str
    contract_ref: str
    tests: list[PlannedTest] = Field(default_factory=list)

    def tests_for(self, endpoint_id: str) -> list[PlannedTest]:
        return [
            test
            for test in self.tests
            if test.endpoint_id == endpoint_id
        ]

    def by_category(self, category: TestCategory) -> list[PlannedTest]:
        return [test for test in self.tests if test.category is category]

    def by_category_counts(self) -> dict[TestCategory, int]:
        return {
            category: len(self.by_category(category))
            for category in TestCategory
        }
