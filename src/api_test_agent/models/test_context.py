from __future__ import annotations

from pathlib import Path
from typing import Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    model_validator,
    SecretStr,
)

from .enums import AuthType
from .load_profile import LoadProfile

class LatencyThreshold(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    target_ms: float = Field(gt=0)
    percentile: float = Field(gt=0, le=100)

class ThresholdSet(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        allow_inf_nan=False,
    )

    latency: LatencyThreshold | None = None
    max_error_rate_percent: float | None = Field(
        default=None,
        ge=0,
        le=100,
    )


class Thresholds(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
    )

    defaults: ThresholdSet
    per_endpoint: dict[str, ThresholdSet] = Field(default_factory=dict)
    per_profile: dict[str, ThresholdSet] = Field(default_factory=dict)


class RunSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
    )

    name: str
    environment: str
    base_url: HttpUrl
    load_profile: str


class AuthConfig(BaseModel):
    """Authentication values supplied to execution.

    ``credentials`` contains values, not authentication schema definitions.
    These values are injected at execution time and must never be included
    in model prompts.
    """

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
    )

    type: AuthType
    credentials: dict[str,  SecretStr] = Field(
        default_factory=dict,
        repr=False,
    )

    @model_validator(mode="after")
    def validate_credentials_for_auth_type(self) -> Self:
        if self.type == AuthType.NONE and self.credentials:
            raise ValueError(
                "Credentials must be empty when auth.type is 'none'"
            )
        return self


class TestContextFile(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        # This is a domain model, not a pytest test class.
        __test__=False,
    )

    run: RunSettings
    auth: AuthConfig
    load_profiles: dict[str, LoadProfile]
    thresholds: Thresholds

    @model_validator(mode="after")
    def validate_selected_profile(self) -> Self:
        requested = self.run.load_profile

        if requested not in self.load_profiles:
            available = ", ".join(
                repr(name) for name in sorted(self.load_profiles)
            ) or "(none)"

            raise ValueError(
                f"Requested load profile {requested!r} is not defined; "
                f"available profiles: {available}"
            )

        return self


def load_test_context(path: str | Path) -> TestContextFile:
    """Read a YAML test-context file and validate its contents."""

    path = Path(path)
    raw_text = path.read_text(encoding="utf-8")

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {str(path)!r}") from exc

    return TestContextFile.model_validate(data)
