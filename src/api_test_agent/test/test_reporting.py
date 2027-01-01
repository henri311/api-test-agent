from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from api_test_agent.context import TestContext
from api_test_agent.execution import (
    Engine,
    ExecutionBatch,
    ExecutionResult,
    ExecutionStatus,
)
from api_test_agent.metrics import (
    EndpointMetrics,
    JmeterMetrics,
    MetricSummary,
    MetricsSnapshot,
    PercentileMetric,
    PytestMetrics,
    ServiceMetricsSummary,
    StageMetrics,
)
from api_test_agent.models import (
    AuthConfig,
    AuthType,
    LoadProfile,
)
from api_test_agent.orchestration.nodes import make_nodes
from api_test_agent.orchestration.state import RunState
from api_test_agent.reporting import render_report


def _state_with_metrics() -> RunState:
    now = datetime.now(UTC)
    summary = MetricSummary(
        requests=10,
        successful=10,
        failed=0,
        error_rate_percent=0,
        avg_response_ms=25,
        p50_response_ms=20,
        p95_response_ms=45,
        p99_response_ms=60,
        response_percentiles_ms=[
            PercentileMetric(percentile=50, response_ms=20),
            PercentileMetric(percentile=90, response_ms=40),
            PercentileMetric(percentile=95, response_ms=45),
            PercentileMetric(percentile=99, response_ms=60),
        ],
        throughput_rps=10,
    )
    pytest_metrics = PytestMetrics(
        source_path="runs/r1/execution/pytest_results.xml",
        total_cases=1,
        passed_cases=1,
        failed_cases=0,
        error_cases=0,
        skipped_cases=0,
        duration_seconds=0.1,
    )
    jmeter = JmeterMetrics(
        source_path="runs/r1/execution/jmeter_results.jtl",
        summary=summary,
        endpoints=[
            EndpointMetrics(
                endpoint_id="get_passenger_data",
                **summary.model_dump(),
            )
        ],
        stages=[
            StageMetrics(
                stage="stage-1",
                **summary.model_dump(),
            )
        ],
        sample_count=10,
    )
    service = ServiceMetricsSummary(
        available=True,
        source="process:1234",
        sample_count=2,
        cpu_percent_avg=10,
        cpu_percent_max=20,
        memory_bytes_avg=1000,
        memory_bytes_max=2000,
    )
    metrics = MetricsSnapshot(
        run_id="r1",
        complete=True,
        collected_at=now,
        pytest_metrics=pytest_metrics,
        jmeter_metrics=[jmeter],
        service_metrics=service,
        errors=[],
    )
    execution = ExecutionBatch(
        run_id="r1",
        results=[
            ExecutionResult(
                run_id="r1",
                engine=Engine.PYTEST,
                status=ExecutionStatus.COMPLETED,
                exit_code=0,
                started_at=now,
                finished_at=now,
                duration_ms=100,
                result_path="runs/r1/execution/pytest_results.xml",
            ),
            ExecutionResult(
                run_id="r1",
                engine=Engine.JMETER,
                status=ExecutionStatus.COMPLETED,
                exit_code=0,
                started_at=now,
                finished_at=now,
                duration_ms=1000,
                result_path="runs/r1/execution/jmeter_results.jtl",
            ),
        ],
    )
    context = TestContext(
        contract_ref="contract-1",
        contract_title="Example API",
        base_url="http://host.docker.internal:8080",
        auth=AuthConfig(
            type=AuthType.API_KEY,
            credentials={"apiKey": "super-secret-value"},
        ),
        load_profile_name="baseline",
        load_profile=LoadProfile(
            users=1,
            duration_seconds=1,
        ),
    )
    return RunState(
        run_id="r1",
        context_path="ctx.yaml",
        test_context=context,
        execution=execution,
        metrics=metrics,
        planner_strategy="template",
        completed_stages=["execute_tests", "collect_metrics"],
    )


def test_render_report_contains_summary_and_metrics() -> None:
    report = render_report(_state_with_metrics())

    assert "# API Testing Report" in report
    assert "## Execution" in report
    assert "## Pytest Results" in report
    assert "## Performance Results" in report
    assert "## Service Resource Metrics" in report
    assert "process:1234" in report
    assert "p90" in report
    assert "Other percentiles" in report
    assert "## Workflow" not in report
    assert "Configuration" not in report


def test_render_report_does_not_expose_credentials() -> None:
    report = render_report(_state_with_metrics())

    assert "super-secret-value" not in report


def test_build_report_node_writes_markdown_file(tmp_path: Path) -> None:
    state = _state_with_metrics()
    nodes = make_nodes(trace_root=tmp_path)

    nodes["build_report"](state)

    assert state.report is not None
    assert Path(state.report).exists()
    assert Path(state.report).name == "report.md"
    assert any(
        artefact["kind"] == "report"
        for artefact in state.artefacts
    )
    assert state.trace[-1].stage == "build_report"
    assert state.trace[-1].status == "completed"


def test_build_report_node_skips_without_execution_or_metrics(
    tmp_path: Path,
) -> None:
    state = RunState(
        run_id="r-no-data",
        context_path="ctx.yaml",
    )
    nodes = make_nodes(trace_root=tmp_path)

    nodes["build_report"](state)

    assert state.report is None
    assert state.trace[-1].status == "skipped"
