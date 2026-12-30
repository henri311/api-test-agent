from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from xml.etree.ElementTree import ParseError

from api_test_agent.context import TestContext
from api_test_agent.execution.models import (
    Engine,
    ExecutionBatch,
    ExecutionResult,
)
from api_test_agent.models import LatencyAssertion, TestPlan

from .models import (
    EndpointMetrics,
    JmeterMetrics,
    JmeterSample,
    MetricSummary,
    MetricsSnapshot,
    PercentileMetric,
    PytestMetrics,
    ServiceMetricsSummary,
    ServiceSample,
    StageMetrics,
)
from .parsers import parse_jmeter_jtl, parse_pytest_junit_xml


DEFAULT_PERCENTILES = frozenset({50.0, 95.0, 99.0})


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None

    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]

    position = (len(ordered) - 1) * percentile / 100
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return (
        ordered[lower]
        + (ordered[upper] - ordered[lower]) * fraction
    )


def _summary(
    samples: list[JmeterSample],
    *,
    fallback_duration_seconds: float | None = None,
    percentiles: Iterable[float] | None = None,
) -> MetricSummary:
    if not samples:
        return MetricSummary()

    start = min(sample.timestamp for sample in samples)
    end = max(sample.timestamp for sample in samples)
    window_seconds = (end - start).total_seconds()
    if window_seconds <= 0 and fallback_duration_seconds is not None:
        window_seconds = fallback_duration_seconds

    elapsed_values = [sample.elapsed_ms for sample in samples]
    latency_values = [
        sample.latency_ms
        for sample in samples
        if sample.latency_ms is not None
    ]
    connect_values = [
        sample.connect_time_ms
        for sample in samples
        if sample.connect_time_ms is not None
    ]
    failed = sum(not sample.success for sample in samples)
    requested_percentiles = sorted(
        DEFAULT_PERCENTILES
        | {float(value) for value in (percentiles or [])}
    )
    percentile_values = [
        PercentileMetric(
            percentile=percentile,
            response_ms=value,
        )
        for percentile in requested_percentiles
        if (
            value := _percentile(
                elapsed_values,
                percentile,
            )
        ) is not None
    ]

    return MetricSummary(
        window_start=start,
        window_end=end,
        requests=len(samples),
        successful=len(samples) - failed,
        failed=failed,
        error_rate_percent=(
            failed / len(samples) * 100
            if samples
            else 0
        ),
        avg_response_ms=mean(elapsed_values) if elapsed_values else None,
        p50_response_ms=_percentile(elapsed_values, 50),
        p95_response_ms=_percentile(elapsed_values, 95),
        p99_response_ms=_percentile(elapsed_values, 99),
        response_percentiles_ms=percentile_values,
        avg_latency_ms=mean(latency_values) if latency_values else None,
        avg_connect_time_ms=(
            mean(connect_values) if connect_values else None
        ),
        throughput_rps=(
            len(samples) / window_seconds
            if window_seconds > 0
            else None
        ),
    )


def _enrich_jmeter_samples(
    samples: list[JmeterSample],
    endpoint_by_test_id: dict[str, str],
) -> list[JmeterSample]:
    enriched: list[JmeterSample] = []
    separator = " \u00b7 "

    for sample in samples:
        stage = None
        test_id = sample.label
        if separator in sample.label:
            stage_name, candidate = sample.label.rsplit(separator, 1)
            if stage_name.startswith("stage-"):
                stage = stage_name
                test_id = candidate

        enriched.append(
            sample.model_copy(
                update={
                    "stage": stage,
                    "test_id": test_id or None,
                    "endpoint_id": endpoint_by_test_id.get(test_id),
                }
            )
        )

    return enriched


def _jmeter_metrics(
    source_path: Path,
    samples: list[JmeterSample],
    endpoint_by_test_id: dict[str, str],
    *,
    fallback_duration_seconds: float | None = None,
    endpoint_percentiles: dict[str, set[float]] | None = None,
) -> JmeterMetrics:
    enriched = _enrich_jmeter_samples(samples, endpoint_by_test_id)
    overall = _summary(
        enriched,
        fallback_duration_seconds=fallback_duration_seconds,
        percentiles=(
            set().union(*endpoint_percentiles.values())
            if endpoint_percentiles
            else None
        ),
    )

    by_endpoint: dict[str, list[JmeterSample]] = {}
    by_stage: dict[str, list[JmeterSample]] = {}
    for sample in enriched:
        if sample.endpoint_id is not None:
            by_endpoint.setdefault(sample.endpoint_id, []).append(sample)
        if sample.stage is not None:
            by_stage.setdefault(sample.stage, []).append(sample)

    endpoints = [
        EndpointMetrics(
            endpoint_id=endpoint_id,
            **_summary(
                group,
                percentiles=endpoint_percentiles.get(endpoint_id)
                if endpoint_percentiles
                else None,
            ).model_dump(),
        )
        for endpoint_id, group in sorted(by_endpoint.items())
    ]
    stages = [
        StageMetrics(
            stage=stage,
            **_summary(
                group,
                percentiles=(
                    set().union(*endpoint_percentiles.values())
                    if endpoint_percentiles
                    else None
                ),
            ).model_dump(),
        )
        for stage, group in sorted(by_stage.items())
    ]

    return JmeterMetrics(
        source_path=str(source_path),
        summary=overall,
        endpoints=endpoints,
        stages=stages,
        sample_count=len(enriched),
    )


def summarize_service_samples(
    samples: list[ServiceSample],
) -> ServiceMetricsSummary:
    """Aggregate host-side Docker or process samples."""

    usable = [sample for sample in samples if sample.available]
    errors = [
        sample.error
        for sample in samples
        if sample.error is not None
    ]

    if not usable:
        return ServiceMetricsSummary(
            available=False,
            sample_count=len(samples),
            errors=errors,
        )

    cpu_values = [
        sample.cpu_percent
        for sample in usable
        if sample.cpu_percent is not None
    ]
    memory_values = [
        sample.memory_bytes
        for sample in usable
        if sample.memory_bytes is not None
    ]
    limit_values = [
        sample.memory_limit_bytes
        for sample in usable
        if sample.memory_limit_bytes is not None
    ]
    pids_values = [
        sample.pids
        for sample in usable
        if sample.pids is not None
    ]

    network_rx = [
        sample.network_rx_bytes
        for sample in usable
        if sample.network_rx_bytes is not None
    ]
    network_tx = [
        sample.network_tx_bytes
        for sample in usable
        if sample.network_tx_bytes is not None
    ]

    return ServiceMetricsSummary(
        available=True,
        source=usable[-1].source,
        sample_count=len(samples),
        window_start=usable[0].timestamp,
        window_end=usable[-1].timestamp,
        cpu_percent_avg=mean(cpu_values) if cpu_values else None,
        cpu_percent_max=max(cpu_values) if cpu_values else None,
        memory_bytes_avg=(
            mean(memory_values) if memory_values else None
        ),
        memory_bytes_max=max(memory_values) if memory_values else None,
        memory_limit_bytes=max(limit_values) if limit_values else None,
        network_rx_bytes_delta=(
            network_rx[-1] - network_rx[0]
            if len(network_rx) > 1
            else None
        ),
        network_tx_bytes_delta=(
            network_tx[-1] - network_tx[0]
            if len(network_tx) > 1
            else None
        ),
        pids_max=max(pids_values) if pids_values else None,
        errors=errors,
    )


def build_metrics_snapshot(
    *,
    run_id: str,
    execution: ExecutionBatch,
    test_plan: TestPlan | None = None,
    test_context: TestContext | None = None,
    service_samples: list[ServiceSample] | None = None,
) -> MetricsSnapshot:
    """Normalize all available M9 evidence into one snapshot."""

    endpoint_by_test_id = {
        test.test_id: test.endpoint_id
        for test in (test_plan.tests if test_plan is not None else [])
    }
    endpoint_percentiles = _required_percentiles(
        test_plan,
        test_context,
    )
    errors: list[str] = []
    pytest_metrics: PytestMetrics | None = None
    jmeter_metrics: list[JmeterMetrics] = []

    for result in execution.results:
        path = Path(result.result_path) if result.result_path else None

        if result.engine is Engine.PYTEST:
            if path is None or not path.is_file():
                errors.append(
                    f"Missing pytest result file for run {run_id!r}"
                )
                continue
            try:
                parsed = parse_pytest_junit_xml(
                    path,
                    endpoint_by_test_id=endpoint_by_test_id,
                )
            except (OSError, ValueError, ParseError) as exc:
                errors.append(f"Invalid pytest result XML: {exc}")
                continue
            if pytest_metrics is None:
                pytest_metrics = parsed
            else:
                pytest_metrics = _merge_pytest_metrics(
                    pytest_metrics,
                    parsed,
                )

        elif result.engine is Engine.JMETER:
            if path is None or not path.is_file():
                errors.append(
                    f"Missing JMeter result file for run {run_id!r}"
                )
                continue
            try:
                samples = parse_jmeter_jtl(path)
                jmeter_metrics.append(
                    _jmeter_metrics(
                        path,
                        samples,
                        endpoint_by_test_id,
                        fallback_duration_seconds=(
                            result.duration_ms / 1000
                        ),
                        endpoint_percentiles=endpoint_percentiles,
                    )
                )
            except (OSError, ValueError, KeyError) as exc:
                errors.append(f"Invalid JMeter JTL result: {exc}")

    service_metrics = None
    if service_samples:
        service_metrics = summarize_service_samples(service_samples)

    return MetricsSnapshot(
        run_id=run_id,
        complete=not errors,
        collected_at=datetime.now(UTC),
        pytest_metrics=pytest_metrics,
        jmeter_metrics=jmeter_metrics,
        service_metrics=service_metrics,
        errors=errors,
    )


def _required_percentiles(
    test_plan: TestPlan | None,
    test_context: TestContext | None,
) -> dict[str, set[float]]:
    """Collect configured latency percentiles by endpoint."""

    by_endpoint: dict[str, set[float]] = {}

    if test_context is not None:
        for resolved in test_context.endpoints:
            latency = resolved.thresholds.latency
            if latency is None:
                continue
            by_endpoint.setdefault(
                resolved.endpoint.endpoint_id,
                set(),
            ).add(float(latency.percentile))

    if test_plan is not None:
        for test in test_plan.tests:
            for assertion in test.assertions:
                if not isinstance(assertion, LatencyAssertion):
                    continue
                by_endpoint.setdefault(
                    test.endpoint_id,
                    set(),
                ).add(float(assertion.percentile))

    return by_endpoint


def _merge_pytest_metrics(
    first: PytestMetrics,
    second: PytestMetrics,
) -> PytestMetrics:
    cases = [*first.cases, *second.cases]
    return PytestMetrics(
        source_path=first.source_path,
        total_cases=len(cases),
        passed_cases=(
            first.passed_cases + second.passed_cases
        ),
        failed_cases=(
            first.failed_cases + second.failed_cases
        ),
        error_cases=first.error_cases + second.error_cases,
        skipped_cases=(
            first.skipped_cases + second.skipped_cases
        ),
        duration_seconds=(
            first.duration_seconds + second.duration_seconds
        ),
        cases=cases,
    )
