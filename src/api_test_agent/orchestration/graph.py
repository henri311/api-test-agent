from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from api_test_agent.execution import ExecutionGateway
from api_test_agent.metrics import ServiceMetricsProvider

from .nodes import make_nodes
from .routing import route_diagnosis, route_input
from .state import RunState


def build_graph(
    checkpointer: BaseCheckpointSaver,
    trace_root: str | Path = "runs",
    execution_gateway: ExecutionGateway | None = None,
    metrics_provider: ServiceMetricsProvider | None = None,
    metrics_sample_interval_seconds: float = 1.0,
    allowed_hosts: Iterable[str] | None = None,
):
    """Compile the orchestration graph.

    Ten nodes; ``route_input`` and ``route_diagnosis`` are conditional-edge
    functions rather than nodes.
    """

    nodes = make_nodes(
        trace_root,
        execution_gateway=execution_gateway,
        metrics_provider=metrics_provider,
        metrics_sample_interval_seconds=metrics_sample_interval_seconds,
        allowed_hosts=allowed_hosts,
    )

    builder = StateGraph(RunState)

    for name, node in nodes.items():
        builder.add_node(name, node)

    builder.add_edge(START, "inspect_input")

    builder.add_conditional_edges(
        "inspect_input",
        route_input,
        {
            "spec": "parse_openapi",
            "docs": "extract_from_docs",
            "invalid": END,
        },
    )

    builder.add_edge("parse_openapi", "build_context")
    builder.add_edge("extract_from_docs", "build_context")
    builder.add_edge("build_context", "plan_tests")
    builder.add_edge("plan_tests", "generate_tests")
    builder.add_edge("generate_tests", "execute_tests")
    builder.add_edge("execute_tests", "collect_metrics")
    builder.add_edge("collect_metrics", "diagnose")

    builder.add_conditional_edges(
        "diagnose",
        route_diagnosis,
        {
            "retry": "execute_tests",
            "regenerate": "generate_tests",
            "replan": "plan_tests",
            "stop": "build_report",
        },
    )

    builder.add_edge("build_report", END)

    return builder.compile(checkpointer=checkpointer)
