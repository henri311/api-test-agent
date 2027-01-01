from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from api_test_agent.context import build_test_context
from api_test_agent.execution import (
    ExecutionBatch,
    ExecutionGateway,
)
from api_test_agent.generation import (
    generate_jmx,
    generate_pytest,
    plan_from_contract,
)
from api_test_agent.metrics import (
    ServiceMetricsProvider,
    ServiceMetricsSampler,
    build_metrics_snapshot,
)
from api_test_agent.models import load_test_context
from api_test_agent.parsers import load_contract
from api_test_agent.planner import plan_from_agent
from api_test_agent.reporting import render_report

from .state import RunState
from .tracing import run_directory, skipped, traced


TraceRoot = str | Path


def _require_spec_path(state: RunState) -> str:
    if not state.spec_path:
        raise ValueError(
            "The run has no OpenAPI specification path; "
            "this stage requires a machine-readable specification"
        )

    return state.spec_path


def _require_contract(state: RunState):
    if state.contract is None:
        message = (
            "Cannot build test context: no API contract is available. "
            "The documentation extraction path is not implemented yet."
        )
        raise RuntimeError(message)

    return state.contract


def _require_test_context(state: RunState):
    if state.test_context is None:
        raise RuntimeError(
            "Cannot plan or generate tests: no test context is available"
        )

    return state.test_context


def _require_test_plan(state: RunState):
    if state.test_plan is None:
        raise RuntimeError(
            "Cannot generate tests: no test plan is available"
        )

    return state.test_plan


def _require_generated_artefacts(state: RunState) -> tuple[str, str]:
    if not state.generated_pytest or not state.generated_jmx:
        raise RuntimeError(
            "Cannot execute tests: generated pytest and JMeter artefacts "
            "are not available"
        )
    return state.generated_pytest, state.generated_jmx


def _write_artefacts(
    state: RunState,
    trace_root: TraceRoot,
    pytest_source: str,
    jmx_source: str,
) -> None:
    """Write generated artefacts and replace their previous run records."""

    directory = run_directory(state.run_id, trace_root)
    directory.mkdir(parents=True, exist_ok=True)

    pytest_path = directory / "generated_tests.py"
    jmx_path = directory / "generated_performance.jmx"
    pytest_path.write_text(pytest_source, encoding="utf-8")
    jmx_path.write_text(jmx_source, encoding="utf-8")

    state.generated_pytest = str(pytest_path)
    state.generated_jmx = str(jmx_path)

    generated = {
        "pytest": {"kind": "pytest", "path": str(pytest_path)},
        "jmeter": {"kind": "jmeter", "path": str(jmx_path)},
    }
    other = [
        artefact
        for artefact in state.artefacts
        if artefact.get("kind") not in {"pytest", "jmeter"}
    ]
    state.artefacts = [generated["pytest"], generated["jmeter"], *other]


def make_nodes(
    trace_root: TraceRoot = "runs",
    execution_gateway: ExecutionGateway | None = None,
    metrics_provider: ServiceMetricsProvider | None = None,
    metrics_sample_interval_seconds: float = 1.0,
    allowed_hosts: Iterable[str] | None = None,
) -> dict[str, object]:
    """Build the ten node callables bound to a trace directory."""

    @traced("inspect_input", trace_root)
    def inspect_input(state: RunState) -> RunState:
        """Record what inputs exist; route_input decides what that means.

        This node deliberately does not fail when nothing is found. Finding
        nothing is a normal discovery outcome, and the router terminates the
        run cleanly on the ``invalid`` edge.
        """

        if not state.spec_path and not state.docs_paths:
            message = (
                "No input supplied: provide an OpenAPI specification "
                "or at least one documentation file"
            )
            if message not in state.errors:
                state.errors.append(message)

        return state

    @traced("parse_openapi", trace_root)
    def parse_openapi(state: RunState) -> RunState:
        state.contract = load_contract(_require_spec_path(state))
        return state

    @traced("extract_from_docs", trace_root)
    def extract_from_docs(state: RunState):
        return skipped(
            "Documentation extraction agents are implemented in Semester 2"
        )

    @traced("build_context", trace_root)
    def build_context(state: RunState) -> RunState:
        contract = _require_contract(state)
        context_file = load_test_context(state.context_path)
        if allowed_hosts is None:
            state.test_context = build_test_context(
                contract,
                context_file,
            )
        else:
            state.test_context = build_test_context(
                contract,
                context_file,
                allowed_hosts=allowed_hosts,
            )
        return state

    @traced("plan_tests", trace_root)
    def plan_tests(state: RunState) -> RunState:
        contract = _require_contract(state)
        test_context = _require_test_context(state)

        if state.planner_strategy == "llm":
            plan, usage, model = plan_from_agent(
                contract,
                test_context,
            )
            state.test_plan = plan
        else:
            state.test_plan = plan_from_contract(contract, test_context)
        return state

    @traced("generate_tests", trace_root)
    def generate_tests(state: RunState) -> RunState:
        contract = _require_contract(state)
        test_context = _require_test_context(state)
        test_plan = _require_test_plan(state)

        pytest_source = generate_pytest(
            test_plan,
            test_context,
            contract,
        )
        jmx_source = generate_jmx(
            test_plan,
            test_context,
            contract,
        )
        _write_artefacts(
            state,
            trace_root,
            pytest_source,
            jmx_source,
        )
        return state

    @traced("execute_tests", trace_root)
    def execute_tests(state: RunState) -> RunState:
        if execution_gateway is None:
            return skipped(
                "Docker sandbox execution is not configured; inject an "
                "ExecutionGateway to enable M8 execution"
            )

        pytest_path, jmx_path = _require_generated_artefacts(state)
        output_dir = run_directory(state.run_id, trace_root) / "execution"
        base_url = (
            state.test_context.base_url
            if state.test_context is not None
            else None
        )

        sampler = (
            ServiceMetricsSampler(
                metrics_provider,
                interval_seconds=metrics_sample_interval_seconds,
            )
            if metrics_provider is not None
            else None
        )
        if sampler is not None:
            sampler.start()

        try:
            results = [
                execution_gateway.run_pytest(
                    run_id=state.run_id,
                    artefact_path=pytest_path,
                    output_dir=output_dir,
                    base_url=base_url,
                )
            ]
            if state.test_plan is not None and any(
                test.category.value == "performance"
                for test in state.test_plan.tests
            ):
                profile = (
                    state.test_context.load_profile
                    if state.test_context is not None
                    else None
                )
                planned_duration_seconds = None
                if profile is not None:
                    if profile.stages:
                        planned_duration_seconds = sum(
                            stage.duration_seconds
                            for stage in profile.stages
                        )
                    elif profile.duration_seconds is not None:
                        planned_duration_seconds = profile.duration_seconds

                results.append(
                    execution_gateway.run_jmeter(
                        run_id=state.run_id,
                        artefact_path=jmx_path,
                        output_dir=output_dir,
                        planned_duration_seconds=planned_duration_seconds,
                        base_url=base_url,
                    )
                )
        finally:
            if sampler is not None:
                state.service_metric_samples = sampler.stop()

        state.execution = ExecutionBatch(
            run_id=state.run_id,
            results=results,
        )
        return state

    @traced("collect_metrics", trace_root)
    def collect_metrics(state: RunState) -> RunState:
        if state.execution is None:
            return skipped(
                "Metrics collection requires execution results"
            )

        state.metrics = build_metrics_snapshot(
            run_id=state.run_id,
            execution=state.execution,
            test_plan=state.test_plan,
            test_context=state.test_context,
            service_samples=state.service_metric_samples,
        )
        return state

    @traced("diagnose", trace_root)
    def diagnose(state: RunState):
        return skipped(
            "Rule-first diagnosis and the critic agent arrive in Semester 2"
        )

    @traced("build_report", trace_root)
    def build_report(state: RunState) -> RunState:
        if state.execution is None and state.metrics is None:
            return skipped(
                "No execution or metrics are available for a report"
            )

        directory = run_directory(state.run_id, trace_root)
        directory.mkdir(parents=True, exist_ok=True)
        report_path = directory / "report.md"
        report_path.write_text(
            render_report(state),
            encoding="utf-8",
        )
        state.report = str(report_path)

        other = [
            artefact
            for artefact in state.artefacts
            if artefact.get("kind") != "report"
        ]
        state.artefacts = [
            {"kind": "report", "path": str(report_path)},
            *other,
        ]
        return state

    return {
        "inspect_input": inspect_input,
        "parse_openapi": parse_openapi,
        "extract_from_docs": extract_from_docs,
        "build_context": build_context,
        "plan_tests": plan_tests,
        "generate_tests": generate_tests,
        "execute_tests": execute_tests,
        "collect_metrics": collect_metrics,
        "diagnose": diagnose,
        "build_report": build_report,
    }
