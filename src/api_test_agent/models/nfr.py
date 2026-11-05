from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class NFRProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rate_limit: int | None = Field(
        default=None,
        gt=0,
    )
    rate_limit_window_seconds: float | None = Field(
        default=None,
        gt=0,
    )
    latency_target_ms: float | None = Field(
        default=None,
        gt=0,
    )
    latency_percentile: float | None = Field(
        default=None,
        gt=0,
        le=100,
    )
    throughput_target: float | None = Field(
        default=None,
        gt=0,
    )
    availability_target: float | None = Field(
        default=None,
        ge=0,
        le=100,
    )

    @model_validator(mode="after")
    def validate_latency_target(self) -> Self:
        has_latency_target = self.latency_target_ms is not None
        has_latency_percentile = self.latency_percentile is not None

        if has_latency_target != has_latency_percentile:
            raise ValueError(
                "latency_target_ms and latency_percentile "
                "must be provided together"
            )

        return self