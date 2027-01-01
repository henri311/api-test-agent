from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from api_test_agent.metrics.models import (
    JmeterMetrics,
    MetricSummary,
    MetricsSnapshot,
    PytestMetrics,
    ServiceMetricsSummary,
)
if TYPE_CHECKING:
    from api_test_agent.orchestration.state import RunState


def _text(value: Any) -> str:
    if value is None or value == "":
        return "n/a"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _number(
    value: float | int | None,
    *,
    decimals: int = 2,
    suffix: str = "",
) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        rendered = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    else:
        rendered = str(value)
    return f"{rendered}{suffix}"


def _bytes(value: int | None) -> str:
    if value is None:
        return "n/a"

    units = (
        ("GiB", 1024**3),
        ("MiB", 1024**2),
        ("KiB", 1024),
    )
    for unit, divisor in units:
        if abs(value) >= divisor:
            return f"{value / divisor:.2f} {unit}"
    return f"{value} B"


def _datetime(value: datetime | None) -> str:
    return value.isoformat() if value is not None else "n/a"


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append(
            "| " + " | ".join(_text(item) for item in row) + " |"
        )
    return lines


def _metric_table(summary: MetricSummary) -> list[str]:
    return _table(
        [
            "Requests",
            "Failed",
            "Error rate",
            "Avg response",
            "p50",
            "p95",
            "p99",
            "Throughput",
        ],
        [
            [
                summary.requests,
                summary.failed,
                _number(summary.error_rate_percent, suffix="%"),
                _number(summary.avg_response_ms, suffix=" ms"),
                _number(summary.p50_response_ms, suffix=" ms"),
                _number(summary.p95_response_ms, suffix=" ms"),
                _number(summary.p99_response_ms, suffix=" ms"),
                _number(summary.throughput_rps, suffix=" req/s"),
            ]
        ],
    )


def _configured_percentiles(
    summary: MetricSummary,
) -> list[str]:
    if not summary.response_percentiles_ms:
        return ["- No percentile values available."]

    return _table(
        ["Percentile", "Response time"],
        [
            [
                f"p{item.percentile:g}",
                _number(item.response_ms, suffix=" ms"),
            ]
            for item in summary.response_percentiles_ms
        ],
    )


def _other_percentiles(summary: MetricSummary) -> str:
    standard = {50.0, 95.0, 99.0}
    values = [
        f"p{item.percentile:g}={_number(item.response_ms, suffix=' ms')}"
        for item in summary.response_percentiles_ms
        if item.percentile not in standard
    ]
    return ", ".join(values) if values else "n/a"


def _execution_section(state: RunState) -> list[str]:
    if state.execution is None:
        return [
            "No execution results were recorded. The execution stage may have "
            "been skipped or run without an execution gateway.",
        ]

    rows = [
        [
            result.engine.value,
            result.status.value,
            result.exit_code,
            _number(result.duration_ms, suffix=" ms"),
            result.result_path,
            result.error,
        ]
        for result in state.execution.results
    ]
    return _table(
        [
            "Engine",
            "Status",
            "Exit code",
            "Duration",
            "Result path",
            "Error",
        ],
        rows,
    )


def _pytest_section(metrics: PytestMetrics | None) -> list[str]:
    if metrics is None:
        return ["Pytest metrics are unavailable."]

    lines = [
        (
            f"Total: **{metrics.total_cases}**, passed: "
            f"**{metrics.passed_cases}**, failed: "
            f"**{metrics.failed_cases}**, errors: "
            f"**{metrics.error_cases}**, skipped: "
            f"**{metrics.skipped_cases}**."
        ),
        "",
        f"Duration: **{_number(metrics.duration_seconds, suffix=' s')}**",
        "",
    ]

    cases = metrics.cases
    if len(cases) > 50:
        cases = [
            case
            for case in cases
            if case.outcome in {"failed", "error"}
        ]
        if not cases:
            lines.append(
                "_All passed cases are available in the JUnit XML evidence._"
            )
            return lines
        lines.append(
            "_Only failed or error cases are listed because the suite is "
            "large._"
        )
        lines.append("")

    lines.extend(
        _table(
            ["Test ID", "Endpoint", "Outcome", "Duration", "Error"],
            [
                [
                    case.test_id,
                    case.endpoint_id,
                    case.outcome,
                    _number(case.duration_seconds, suffix=" s"),
                    case.error,
                ]
                for case in cases
            ],
        )
    )
    return lines


def _jmeter_section(metrics: JmeterMetrics) -> list[str]:
    lines = [
        f"Source: `{_text(metrics.source_path)}`",
        "",
        f"Samples: **{metrics.sample_count}**",
        "",
        "### Overall",
        "",
        *_metric_table(metrics.summary),
        "",
        "### Response-time percentiles",
        "",
        *_configured_percentiles(metrics.summary),
        "",
    ]

    if metrics.endpoints:
        lines.extend(
            [
                "### By endpoint",
                "",
                *_table(
                    [
                        "Endpoint",
                        "Requests",
                        "Failed",
                        "Error rate",
                        "Avg response",
                        "p50",
                        "p95",
                        "p99",
                        "Throughput",
                        "Other percentiles",
                    ],
                    [
                        [
                            endpoint.endpoint_id,
                            endpoint.requests,
                            endpoint.failed,
                            _number(
                                endpoint.error_rate_percent,
                                suffix="%",
                            ),
                            _number(
                                endpoint.avg_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                endpoint.p50_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                endpoint.p95_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                endpoint.p99_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                endpoint.throughput_rps,
                                suffix=" req/s",
                            ),
                            _other_percentiles(endpoint),
                        ]
                        for endpoint in metrics.endpoints
                    ],
                ),
                "",
            ]
        )

    if metrics.stages:
        lines.extend(
            [
                "### By stage",
                "",
                *_table(
                    [
                        "Stage",
                        "Requests",
                        "Failed",
                        "Error rate",
                        "Avg response",
                        "p50",
                        "p95",
                        "p99",
                        "Throughput",
                        "Other percentiles",
                    ],
                    [
                        [
                            stage.stage,
                            stage.requests,
                            stage.failed,
                            _number(
                                stage.error_rate_percent,
                                suffix="%",
                            ),
                            _number(
                                stage.avg_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                stage.p50_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                stage.p95_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                stage.p99_response_ms,
                                suffix=" ms",
                            ),
                            _number(
                                stage.throughput_rps,
                                suffix=" req/s",
                            ),
                            _other_percentiles(stage),
                        ]
                        for stage in metrics.stages
                    ],
                ),
                "",
            ]
        )

    return lines


def _service_section(
    metrics: ServiceMetricsSummary | None,
) -> list[str]:
    if metrics is None:
        return ["Service resource metrics are unavailable."]

    return _table(
        [
            "Available",
            "Source",
            "Samples",
            "CPU avg",
            "CPU peak",
            "Memory avg",
            "Memory peak",
            "Network RX delta",
            "Network TX delta",
        ],
        [
            [
                "yes" if metrics.available else "no",
                metrics.source,
                metrics.sample_count,
                _number(metrics.cpu_percent_avg, suffix="%"),
                _number(metrics.cpu_percent_max, suffix="%"),
                _bytes(metrics.memory_bytes_avg),
                _bytes(metrics.memory_bytes_max),
                _bytes(metrics.network_rx_bytes_delta),
                _bytes(metrics.network_tx_bytes_delta),
            ]
        ],
    )


def _warnings_and_errors(state: RunState) -> list[str]:
    lines: list[str] = []

    if state.errors:
        lines.append("### State errors")
        lines.append("")
        lines.extend(f"- {error}" for error in state.errors)
        lines.append("")

    if state.metrics is not None and state.metrics.errors:
        lines.append("### Metrics errors")
        lines.append("")
        lines.extend(
            f"- {error}" for error in state.metrics.errors
        )
        lines.append("")

    warnings = (
        state.test_context.warnings
        if state.test_context is not None
        else []
    )
    if warnings:
        lines.append("### Context warnings")
        lines.append("")
        lines.extend(f"- {warning}" for warning in warnings)
        lines.append("")

    if not lines:
        lines.append("No warnings or errors were recorded.")
        lines.append("")

    return lines


def render_report(state: RunState) -> str:
    """Render a deterministic Markdown report from the current run state."""

    context = state.test_context
    contract = state.contract
    metrics = state.metrics
    plan = state.test_plan

    lines = [
        "# API Testing Report",
        "",
        f"**Run ID:** `{_text(state.run_id)}`",
        "",
    ]

    if context is not None:
        lines.extend(
            [
                f"**Target:** `{_text(context.base_url)}`",
                "",
                f"**Load profile:** `{_text(context.load_profile_name)}`",
                "",
            ]
        )

    lines.extend(
        [
            f"**Planner:** `{_text(state.planner_strategy)}`",
            "",
        ]
    )

    lines.extend(
        [
            "## Contract and Test Plan",
            "",
        ]
    )
    if contract is not None:
        lines.extend(
            [
                f"- API: **{_text(contract.title)}** "
                f"(version {_text(contract.version)})",
                f"- Endpoints: **{len(contract.endpoints)}**",
                f"- Security schemes: "
                f"**{len(contract.security_schemes)}**",
            ]
        )
    else:
        lines.append("- Contract: n/a")

    if plan is not None:
        lines.append(f"- Planned cases: **{len(plan.tests)}**")
        lines.append("")
        lines.extend(
            _table(
                ["Category", "Cases"],
                [
                    [
                        category.value,
                        count,
                    ]
                    for category, count in plan.by_category_counts().items()
                ],
            )
        )
    else:
        lines.append("- Test plan: n/a")
    lines.append("")

    lines.extend(
        [
            "## Execution",
            "",
            *_execution_section(state),
            "",
            "## Pytest Results",
            "",
            *_pytest_section(
                metrics.pytest_metrics if metrics is not None else None
            ),
            "",
            "## Performance Results",
            "",
        ]
    )

    if metrics is None or not metrics.jmeter_metrics:
        lines.append("JMeter metrics are unavailable.")
        lines.append("")
    else:
        for index, jmeter in enumerate(metrics.jmeter_metrics, start=1):
            if len(metrics.jmeter_metrics) > 1:
                lines.extend(
                    [
                        f"### JMeter Result {index}",
                        "",
                    ]
                )
            lines.extend(_jmeter_section(jmeter))

    lines.extend(
        [
            "## Service Resource Metrics",
            "",
            *_service_section(
                metrics.service_metrics if metrics is not None else None
            ),
            "",
            "## Warnings and Errors",
            "",
            *_warnings_and_errors(state),
            "## Diagnosis",
            "",
        ]
    )

    if state.diagnosis is None:
        lines.append("Diagnosis is not available. M15 has not run.")
    else:
        lines.append(
            "Diagnosis data is present and should be rendered by the "
            "diagnosis-aware report extension."
        )

    lines.extend(
        [
            "",
            "## Evidence",
            "",
            f"- Generated pytest: `{_text(state.generated_pytest)}`",
            f"- Generated JMeter: `{_text(state.generated_jmx)}`",
        ]
    )
    if metrics is not None:
        if metrics.pytest_metrics is not None:
            lines.append(
                f"- Pytest result: "
                f"`{_text(metrics.pytest_metrics.source_path)}`"
            )
        for jmeter in metrics.jmeter_metrics:
            lines.append(
                f"- JMeter result: `{_text(jmeter.source_path)}`"
            )

    lines.append("")
    return "\n".join(lines)
