from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LoadStage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        allow_inf_nan=False,
    )

    duration_seconds: int = Field(gt=0)
    target_users: int = Field(gt=0)


class LoadProfile(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        allow_inf_nan=False,
    )

    users: int | None = Field(default=None, gt=0)
    ramp_up_seconds: int | None = Field(default=None, ge=0)
    duration_seconds: int | None = Field(default=None, gt=0)
    stages: list[LoadStage] | None = Field(default=None, min_length=1)
    abort_on_error_rate_percent: float | None = Field(
        default=None,
        ge=0,
        le=100,
    )

    @model_validator(mode="after")
    def validate_profile(self) -> Self:
        flat_values = (
            self.users,
            self.ramp_up_seconds,
            self.duration_seconds,
        )

        has_flat_setting = any(
            value is not None for value in flat_values
        )
        has_staged_setting = self.stages is not None

        if not has_flat_setting and not has_staged_setting:
            raise ValueError(
                "A load profile must define at least one setting"
            )

        if has_staged_setting and has_flat_setting:
            raise ValueError(
                "A load profile cannot mix stages with flat settings "
                "(users, ramp_up_seconds, duration_seconds)"
            )
        if has_flat_setting and self.users is None:
            raise ValueError(
                "Flat load settings require 'users' to be defined"
            )
        return self