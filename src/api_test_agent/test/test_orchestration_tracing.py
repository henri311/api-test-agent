from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from api_test_agent.orchestration.state import RunState
from api_test_agent.orchestration.tracing import (
    checkpoint_path,
    record_stage,
    run_directory,
    skipped,
    trace_path,
    traced,
)


def _state(run_id: str = "run-1") -> RunState:
    return RunState(run_id=run_id, context_path="ctx.yaml")


class TestPathHelpers:
    def test_paths_share_a_run_directory(self) -> None:
        assert run_directory("r1") == Path("runs/r1")
        assert trace_path("r1") == Path("runs/r1/trace.jsonl")
        assert checkpoint_path("r1") == Path("runs/r1/checkpoint.sqlite")

    def test_custom_root_is_used(self, tmp_path: Path) -> None:
        assert run_directory("r1", tmp_path) == tmp_path / "r1"


class TestRecordStage:
    def test_completed_record_is_added_to_state_and_file(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state()
        started = datetime.now(UTC)

        record = record_stage(
            state,
            "parse_openapi",
            "completed",
            started,
            None,
            trace_root=tmp_path,
        )

        assert state.trace == [record]
        assert state.completed_stages == ["parse_openapi"]
        assert record.duration_ms >= 0

        lines = trace_path(state.run_id, tmp_path).read_text().splitlines()
        assert len(lines) == 1
        assert json.loads(lines[0])["stage"] == "parse_openapi"

    def test_skipped_record_goes_to_skipped_stages(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state()
        record_stage(
            state,
            "plan_tests",
            "skipped",
            datetime.now(UTC),
            "not implemented",
            trace_root=tmp_path,
        )

        assert state.skipped_stages == ["plan_tests"]
        assert state.completed_stages == []

    def test_repeated_stage_is_logged_but_not_duplicated_in_summary(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state()

        for _ in range(3):
            record_stage(
                state,
                "generate_tests",
                "completed",
                datetime.now(UTC),
                None,
                trace_root=tmp_path,
            )

        assert len(state.trace) == 3
        assert state.completed_stages == ["generate_tests"]

    def test_reentry_records_the_routing_decision(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state()

        record_stage(
            state, "generate_tests", "completed",
            datetime.now(UTC), None, trace_root=tmp_path,
        )
        state.routing_decision = "regenerate"
        record_stage(
            state, "generate_tests", "completed",
            datetime.now(UTC), None, trace_root=tmp_path,
        )

        assert state.trace[0].entered_via is None
        assert state.trace[1].entered_via == "regenerate"

    def test_first_run_does_not_record_entered_via(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state()
        state.routing_decision = "regenerate"

        record = record_stage(
            state, "plan_tests", "completed",
            datetime.now(UTC), None, trace_root=tmp_path,
        )

        # A first completion is not a re-entry, even if a decision is set.
        assert record.entered_via is None

    def test_trace_file_appends_across_records(
        self,
        tmp_path: Path,
    ) -> None:
        state = _state()

        for stage in ("inspect_input", "parse_openapi"):
            record_stage(
                state, stage, "completed",
                datetime.now(UTC), None, trace_root=tmp_path,
            )

        lines = trace_path(state.run_id, tmp_path).read_text().splitlines()
        assert [json.loads(line)["stage"] for line in lines] == [
            "inspect_input",
            "parse_openapi",
        ]


class TestTracedDecorator:
    def test_returned_state_is_recorded_as_completed(
        self,
        tmp_path: Path,
    ) -> None:
        @traced("parse_openapi", tmp_path)
        def node(state: RunState) -> RunState:
            return state

        state = _state()
        result = node(state)

        assert result is state
        assert state.trace[0].status == "completed"
        assert state.completed_stages == ["parse_openapi"]

    def test_skipped_outcome_is_recorded_as_skipped(
        self,
        tmp_path: Path,
    ) -> None:
        @traced("plan_tests", tmp_path)
        def node(state: RunState):
            return skipped("arrives in M7")

        state = _state()
        node(state)

        record = state.trace[0]
        assert record.status == "skipped"
        assert record.detail == "arrives in M7"
        assert state.skipped_stages == ["plan_tests"]

    def test_exception_is_recorded_as_failed_and_re_raised(
        self,
        tmp_path: Path,
    ) -> None:
        @traced("build_context", tmp_path)
        def node(state: RunState) -> RunState:
            raise RuntimeError("no contract available")

        state = _state()

        with pytest.raises(RuntimeError, match="no contract available"):
            node(state)

        record = state.trace[0]
        assert record.status == "failed"
        assert record.detail == "no contract available"
        assert state.completed_stages == []

    def test_decorator_preserves_function_name(
        self,
        tmp_path: Path,
    ) -> None:
        @traced("inspect_input", tmp_path)
        def inspect_input(state: RunState) -> RunState:
            return state

        assert inspect_input.__name__ == "inspect_input"
