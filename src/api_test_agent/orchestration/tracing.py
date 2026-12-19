"""Append-only stage tracing.

Policy: a trace record is appended only when a node *finishes*, never when it
starts, and ``trace.jsonl`` is never rewritten or truncated.

A node killed mid-execution therefore leaves no record. LangGraph restores the
checkpoint that still points at that node, so resume re-runs it and appends
exactly one record. A node that raises records ``failed`` and re-raises; on
resume it runs again and appends a second record, which accurately shows both
attempts.

``RunState.trace`` is the source of truth. ``trace.jsonl`` is an export.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from time import perf_counter
from typing import Any, Callable, Literal, TypeVar

from .state import RunState, StageRecord, StageStatus


NodeFn = TypeVar("NodeFn", bound=Callable[..., Any])


def run_directory(run_id: str, root: str | Path = "runs") -> Path:
    """Return the directory holding a run's checkpoint and trace."""

    return Path(root) / run_id


def trace_path(run_id: str, root: str | Path = "runs") -> Path:
    return run_directory(run_id, root) / "trace.jsonl"


def checkpoint_path(run_id: str, root: str | Path = "runs") -> Path:
    return run_directory(run_id, root) / "checkpoint.sqlite"


def _now() -> datetime:
    return datetime.now(UTC)


def _append_jsonl(record: StageRecord, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("a", encoding="utf-8") as handle:
        handle.write(record.model_dump_json() + "\n")


def record_stage(
    state: RunState,
    stage: str,
    status: StageStatus,
    started_at: datetime,
    detail: str | None,
    trace_root: str | Path = "runs",
    model_calls: int = 0,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> StageRecord:
    """Append one finished-stage record to the state and its JSONL export."""

    # A stage already in completed_stages is a re-entry caused by a
    # corrective route. Record which decision brought the run back here.
    reentered = stage in state.completed_stages
    entered_via = state.routing_decision if reentered else None

    finished_at = _now()
    record = StageRecord(
        stage=stage,
        status=status,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=(finished_at - started_at).total_seconds() * 1000,
        detail=detail,
        entered_via=entered_via,
        model_calls=model_calls,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )

    state.trace.append(record)
    _append_jsonl(record, trace_path(state.run_id, trace_root))

    if status == "completed" and stage not in state.completed_stages:
        state.completed_stages.append(stage)

    if status == "skipped" and stage not in state.skipped_stages:
        state.skipped_stages.append(stage)

    return record


def traced(
    stage: str,
    trace_root: str | Path = "runs",
) -> Callable[[NodeFn], NodeFn]:
    """Decorate a node so it records a trace entry when it finishes.

    Success is recorded as ``completed``. A node returning
    ``StageOutcome(skip_reason=...)`` is recorded as ``skipped``. An exception
    is recorded as ``failed`` before being re-raised unchanged.
    """

    def decorator(func: NodeFn) -> NodeFn:
        if inspect.iscoroutinefunction(func):
            @wraps(func)
            async def async_wrapper(state: RunState) -> Any:
                started_at = _now()
                started = perf_counter()
                try:
                    result = await func(state)
                except Exception as exc:
                    record_stage(
                        state,
                        stage,
                        "failed",
                        started_at,
                        str(exc),
                        trace_root,
                    )
                    raise
                outcome = _outcome(result)
                record_stage(
                    state,
                    stage,
                    outcome.status,
                    started_at,
                    outcome.detail,
                    trace_root,
                    model_calls=outcome.model_calls,
                    input_tokens=outcome.input_tokens,
                    output_tokens=outcome.output_tokens,
                )
                return state if isinstance(result, StageOutcome) else result

            return async_wrapper  # type: ignore[return-value]

        @wraps(func)
        def wrapper(state: RunState) -> Any:
            started_at = _now()
            try:
                result = func(state)
            except Exception as exc:
                record_stage(
                    state,
                    stage,
                    "failed",
                    started_at,
                    str(exc),
                    trace_root,
                )
                raise
            outcome = _outcome(result)
            record_stage(
                state,
                stage,
                outcome.status,
                started_at,
                outcome.detail,
                trace_root,
                model_calls=outcome.model_calls,
                input_tokens=outcome.input_tokens,
                output_tokens=outcome.output_tokens,
            )
            return state if isinstance(result, StageOutcome) else result

        return wrapper  # type: ignore[return-value]

    return decorator


class StageOutcome:
    """Marker returned by a node that finished without doing real work."""

    __slots__ = (
        "detail",
        "status",
        "model_calls",
        "input_tokens",
        "output_tokens",
    )

    def __init__(
        self,
        status: StageStatus = "completed",
        detail: str | None = None,
        *,
        model_calls: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        self.status = status
        self.detail = detail
        self.model_calls = model_calls
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


def skipped(detail: str) -> StageOutcome:
    return StageOutcome(status="skipped", detail=detail)


def _outcome(result: Any) -> StageOutcome:
    if isinstance(result, StageOutcome):
        return result
    return StageOutcome()


__all__ = [
    "checkpoint_path",
    "record_stage",
    "run_directory",
    "skipped",
    "trace_path",
    "traced",
    "StageOutcome",
]
