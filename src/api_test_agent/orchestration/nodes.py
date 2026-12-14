from __future__ import annotations

from pathlib import Path

from api_test_agent.context import build_test_context
from api_test_agent.models import load_test_context
from api_test_agent.parsers import load_contract

from .state import RunState
from .tracing import skipped, traced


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


def make_nodes(
    trace_root: TraceRoot = "runs",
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
        state.test_context = build_test_context(contract, context_file)
        return state

    @traced("plan_tests", trace_root)
    def plan_tests(state: RunState):
        return skipped("Test planning agent arrives in M7")

    @traced("generate_tests", trace_root)
    def generate_tests(state: RunState):
        return skipped(
            "Template-based generation arrives in M6; agentic generation "
            "in Semester 2"
        )

    @traced("execute_tests", trace_root)
    def execute_tests(state: RunState):
        return skipped("Sandboxed execution arrives in M8")

    @traced("collect_metrics", trace_root)
    def collect_metrics(state: RunState):
        return skipped("Metrics collection arrives in M9")

    @traced("diagnose", trace_root)
    def diagnose(state: RunState):
        return skipped(
            "Rule-first diagnosis and the critic agent arrive in Semester 2"
        )

    @traced("build_report", trace_root)
    def build_report(state: RunState):
        return skipped("Report generation arrives in M10")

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
