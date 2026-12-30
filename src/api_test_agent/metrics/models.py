from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ServiceSample(BaseModel):
    """One point-in-time sample of the target API service."""

    model_config = ConfigDict(extra="forbid")

    timestamp: datetime
    source: str
    available: bool = True
    cpu_percent: float | None = Field(default=None, ge=0)
    memory_bytes: int | None = Field(default=None, ge=0)
    memory_limit_bytes: int | None = Field(default=None, ge=0)
    network_rx_bytes: int | None = Field(default=None, ge=0)
    network_tx_bytes: int | None = Field(default=None, ge=0)
    pids: int | None = Field(default=None, ge=0)
    error: str | None = None


class ServiceMetricsSummary(BaseModel):
    """Aggregated resource metrics for the target API service."""

    model_config = ConfigDict(extra="forbid")

    available: bool
    source: str | None = None
    sample_count: int = Field(default=0, ge=0)
    window_start: datetime | None = None
    window_end: datetime | None = None
    cpu_percent_avg: float | None = None
    cpu_percent_max: float | None = None
    memory_bytes_avg: float | None = None
    memory_bytes_max: int | None = None
    memory_limit_bytes: int | None = None
    network_rx_bytes_delta: int | None = None
    network_tx_bytes_delta: int | None = None
    pids_max: int | None = None
    errors: list[str] = Field(default_factory=list)


PytestOutcome = Literal["passed", "failed", "error", "skipped"]


class PytestCaseMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_id: str
    endpoint_id: str | None = None
    outcome: PytestOutcome
    duration_seconds: float = Field(ge=0)
    error: str | None = None


class PytestMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str
    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    failed_cases: int = Field(ge=0)
    error_cases: int = Field(ge=0)
    skipped_cases: int = Field(ge=0)
    duration_seconds: float = Field(ge=0)
    cases: list[PytestCaseMetric] = Field(default_factory=list)


class JmeterSample(BaseModel):
    """One normalized JMeter request sample."""

    model_config = ConfigDict(extra="forbid")

    timestamp: datetime
    label: str
    elapsed_ms: float = Field(ge=0)
    latency_ms: float | None = Field(default=None, ge=0)
    connect_time_ms: float | None = Field(default=None, ge=0)
    success: bool
    response_code: str | None = None
    bytes_sent: int | None = Field(default=None, ge=0)
    bytes_received: int | None = Field(default=None, ge=0)
    stage: str | None = None
    test_id: str | None = None
    endpoint_id: str | None = None


class PercentileMetric(BaseModel):
    """One observed response-time percentile."""

    model_config = ConfigDict(extra="forbid")

    percentile: float = Field(gt=0, le=100)
    response_ms: float = Field(ge=0)


class MetricSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window_start: datetime | None = None
    window_end: datetime | None = None
    requests: int = Field(default=0, ge=0)
    successful: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    error_rate_percent: float = Field(default=0, ge=0, le=100)
    avg_response_ms: float | None = None
    p50_response_ms: float | None = None
    p95_response_ms: float | None = None
    p99_response_ms: float | None = None
    response_percentiles_ms: list[PercentileMetric] = Field(
        default_factory=list
    )
    avg_latency_ms: float | None = None
    avg_connect_time_ms: float | None = None
    throughput_rps: float | None = None


class EndpointMetrics(MetricSummary):
    endpoint_id: str


class StageMetrics(MetricSummary):
    stage: str


class JmeterMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str
    summary: MetricSummary
    endpoints: list[EndpointMetrics] = Field(default_factory=list)
    stages: list[StageMetrics] = Field(default_factory=list)
    sample_count: int = Field(ge=0)


class MetricsSnapshot(BaseModel):
    """Normalized M9 metrics for one orchestration run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    complete: bool = True
    collected_at: datetime
    pytest_metrics: PytestMetrics | None = None
    jmeter_metrics: list[JmeterMetrics] = Field(default_factory=list)
    service_metrics: ServiceMetricsSummary | None = None
    errors: list[str] = Field(default_factory=list)
