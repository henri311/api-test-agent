from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from api_test_agent.orchestration import (
    RunState,
    build_graph,
    load_run,
    run_graph,
)
from api_test_agent.orchestration.tracing import (
    checkpoint_path,
    trace_path,
)


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
OPENAPI = PACKAGE_ROOT / "examples" / "hk_passenger_openapi.yaml"
CONTEXT = PACKAGE_ROOT / "examples" / "hk_passenger_test_context.yaml"


def _run_id() -> str:
    return f"test-{uuid4().hex[:8]}"


def _run(
    tmp_path: Path,
    *,
    spec_path: Path | str | None = OPENAPI,
    docs_paths: list[str] | None = None,
    run_id: str | None = None,
) -> tuple[RunState, str]:
    run = run_id or _run_id()
    state = run_graph(
        run,
        context_path=CONTEXT,
        spec_path=spec_path,
        docs_paths=docs_paths,
        run_root=tmp_path,
    )
    return state, run


class TestFullRun:
    def test_spec_path_completes_and_builds_a_context(
        self, tmp_path: Path
    ) -> None:
        state, _ = _run(tmp_path)

        assert state.contract is not None
        assert state.test_context is not None
        assert len(state.test_context.endpoints) == 4
        assert state.errors == []

    def test_placeholder_stages_are_skipped_not_completed(
        self, tmp_path: Path
    ) -> None:
        state, _ = _run(tmp_path)

        assert state.completed_stages == [
            "inspect_input",
            "parse_openapi",
            "build_context",
        ]
        assert state.skipped_stages == [
            "plan_tests",
            "generate_tests",
            "execute_tests",
            "collect_metrics",
            "diagnose",
            "build_report",
        ]

    def test_docs_branch_is_not_visited_on_the_spec_path(
        self, tmp_path: Path
    ) -> None:
        state, _ = _run(tmp_path)
        stages = [record.stage for record in state.trace]

        assert "extract_from_docs" not in stages

    def test_every_visited_stage_has_a_trace_record(
        self, tmp_path: Path
    ) -> None:
        state, _ = _run(tmp_path)
        stages = [record.stage for record in state.trace]

        assert stages[0] == "inspect_input"
        assert stages[-1] == "build_report"
        assert stages.index("parse_openapi") < stages.index("build_context")

    def test_trace_file_matches_state_trace(
        self, tmp_path: Path
    ) -> None:
        state, run = _run(tmp_path)
        lines = trace_path(run, tmp_path).read_text().splitlines()
        records = [json.loads(line) for line in lines]

        assert [r["stage"] for r in records] == [
            record.stage for record in state.trace
        ]

    def test_no_model_calls_or_tokens_are_recorded_yet(
        self, tmp_path: Path
    ) -> None:
        state, _ = _run(tmp_path)

        assert state.total_model_calls == 0
        assert state.total_tokens == 0
        assert state.total_duration_ms > 0


class TestInvalidAndDocsPaths:
    def test_no_input_terminates_cleanly_with_an_error(
        self, tmp_path: Path
    ) -> None:
        state, _ = _run(tmp_path, spec_path=None)

        assert state.spec_path is None
        assert state.contract is None
        assert state.test_context is None
        assert any("No input supplied" in error for error in state.errors)

    def test_no_input_stops_after_inspect_input(
        self, tmp_path: Path
    ) -> None:
        state, _ = _run(tmp_path, spec_path=None)
        assert [record.stage for record in state.trace] == ["inspect_input"]

    def test_docs_path_raises_because_extraction_is_not_implemented(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(
            RuntimeError,
            match="no API contract is available",
        ):
            _run(
                tmp_path,
                spec_path=None,
                docs_paths=["docs/api.md"],
            )

    def test_docs_path_failure_is_recorded_in_the_trace_file(
        self, tmp_path: Path
    ) -> None:
        run = _run_id()

        with pytest.raises(RuntimeError):
            _run(
                tmp_path,
                spec_path=None,
                docs_paths=["docs/api.md"],
                run_id=run,
            )

        lines = trace_path(run, tmp_path).read_text().splitlines()
        records = [json.loads(line) for line in lines]
        assert records[0]["stage"] == "inspect_input"
        assert records[1]["stage"] == "extract_from_docs"
        assert records[1]["status"] == "skipped"
        assert records[2]["stage"] == "build_context"
        assert records[2]["status"] == "failed"

    def test_missing_spec_file_raises_and_records_failure(
        self, tmp_path: Path
    ) -> None:
        run = _run_id()

        with pytest.raises(FileNotFoundError):
            _run(
                tmp_path,
                spec_path="/no/such/spec.yaml",
                run_id=run,
            )

        lines = trace_path(run, tmp_path).read_text().splitlines()
        statuses = [json.loads(line)["status"] for line in lines]
        assert statuses[-1] == "failed"


class TestCheckpointingAndResume:
    def test_checkpoint_file_is_written(
        self, tmp_path: Path
    ) -> None:
        _, run = _run(tmp_path)
        assert checkpoint_path(run, tmp_path).exists()

    def test_load_run_returns_the_checkpointed_state(
        self, tmp_path: Path
    ) -> None:
        state, run = _run(tmp_path)

        loaded = load_run(run, run_root=tmp_path)

        assert loaded.run_id == state.run_id
        assert loaded.contract is not None
        assert loaded.test_context is not None
        assert [r.stage for r in loaded.trace] == [
            r.stage for r in state.trace
        ]

    def test_load_run_unknown_id_raises(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(FileNotFoundError, match="No checkpoint found"):
            load_run("never-ran", run_root=tmp_path)

    def test_second_call_with_same_run_id_does_not_rerun_nodes(
        self, tmp_path: Path
    ) -> None:
        state, run = _run(tmp_path)
        trace_before = len(state.trace)
        lines_before = len(
            trace_path(run, tmp_path).read_text().splitlines()
        )

        again = run_graph(
            run,
            context_path=CONTEXT,
            spec_path=OPENAPI,
            run_root=tmp_path,
        )

        assert len(again.trace) == trace_before
        assert (
            len(trace_path(run, tmp_path).read_text().splitlines())
            == lines_before
        )

    def test_interrupted_run_resumes_at_the_interrupted_node(
        self, tmp_path: Path
    ) -> None:
        run = _run_id()

        # Interrupt before build_context by making the spec unreadable
        with pytest.raises(FileNotFoundError):
            _run(
                tmp_path,
                spec_path="/no/such/spec.yaml",
                run_id=run,
            )

        with SqliteSaver.from_conn_string(
            str(checkpoint_path(run, tmp_path))
        ) as saver:
            app = build_graph(saver, trace_root=tmp_path)
            config = {"configurable": {"thread_id": run}}
            snapshot = app.get_state(config)

        # The checkpoint points at the failed node, not the end.
        assert snapshot.next == ("parse_openapi",)

    def test_completed_run_has_no_pending_nodes(
        self, tmp_path: Path
    ) -> None:
        _, run = _run(tmp_path)

        with SqliteSaver.from_conn_string(
            str(checkpoint_path(run, tmp_path))
        ) as saver:
            app = build_graph(saver, trace_root=tmp_path)
            snapshot = app.get_state(
                {"configurable": {"thread_id": run}}
            )

        assert snapshot.next == ()
