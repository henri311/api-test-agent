from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from api_test_agent.execution import ExecutionGateway
from api_test_agent.metrics import ServiceMetricsProvider

from .graph import build_graph
from .state import RunState
from .tracing import checkpoint_path, run_directory


def _config(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}}


def run_graph(
    run_id: str,
    *,
    context_path: str | Path,
    spec_path: str | Path | None = None,
    docs_paths: list[str] | None = None,
    run_root: str | Path = "runs",
    planner: str = "template",
    execution_gateway: ExecutionGateway | None = None,
    metrics_provider: ServiceMetricsProvider | None = None,
    metrics_sample_interval_seconds: float = 1.0,
    allowed_hosts: Iterable[str] | None = None,
) -> RunState:
    """Start a run, or resume an existing one with the same ``run_id``.

    A new run is invoked with freshly built input state. An existing run is
    resumed with ``None``, so LangGraph continues from its last checkpoint
    instead of re-executing completed nodes.
    """

    if planner not in {"template", "llm"}:
        raise ValueError(
            f"Unknown planner strategy {planner!r}; "
            "use 'template' or 'llm'"
        )

    directory = run_directory(run_id, run_root)
    directory.mkdir(parents=True, exist_ok=True)

    with SqliteSaver.from_conn_string(
        str(checkpoint_path(run_id, run_root))
    ) as saver:
        app = build_graph(
            saver,
            trace_root=run_root,
            execution_gateway=execution_gateway,
            metrics_provider=metrics_provider,
            metrics_sample_interval_seconds=(
                metrics_sample_interval_seconds
            ),
            allowed_hosts=allowed_hosts,
        )
        config = _config(run_id)

        existing = app.get_state(config)
        has_checkpoint = bool(existing.values)

        if has_checkpoint:
            result = app.invoke(None, config)
        else:
            initial = RunState(
                run_id=run_id,
                context_path=str(context_path),
                spec_path=None if spec_path is None else str(spec_path),
                docs_paths=list(docs_paths or []),
                planner_strategy=planner,
            )
            result = app.invoke(initial, config)

    return RunState.model_validate(result)


def load_run(
    run_id: str,
    run_root: str | Path = "runs",
) -> RunState:
    """Return the latest checkpointed state for a run."""

    path = checkpoint_path(run_id, run_root)

    if not path.exists():
        raise FileNotFoundError(
            f"No checkpoint found for run {run_id!r} at {str(path)!r}"
        )

    with SqliteSaver.from_conn_string(str(path)) as saver:
        app = build_graph(saver, trace_root=run_root)
        snapshot = app.get_state(_config(run_id))

    if not snapshot.values:
        raise FileNotFoundError(
            f"Checkpoint for run {run_id!r} contains no state"
        )

    return RunState.model_validate(snapshot.values)
