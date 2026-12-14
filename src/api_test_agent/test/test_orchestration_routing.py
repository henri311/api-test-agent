from __future__ import annotations

import pytest

from api_test_agent.orchestration.routing import (
    route_diagnosis,
    route_input,
)
from api_test_agent.orchestration.state import RunState


def _state(**overrides: object) -> RunState:
    data: dict[str, object] = {
        "run_id": "r1",
        "context_path": "ctx.yaml",
    }
    data.update(overrides)
    return RunState(**data)


class TestRouteInput:
    def test_spec_path_routes_to_spec(self) -> None:
        assert route_input(_state(spec_path="api.yaml")) == "spec"

    def test_docs_paths_route_to_docs(self) -> None:
        state = _state(docs_paths=["api.md"])
        assert route_input(state) == "docs"

    def test_spec_takes_precedence_when_both_are_present(self) -> None:
        state = _state(spec_path="api.yaml", docs_paths=["api.md"])
        assert route_input(state) == "spec"

    def test_no_input_routes_to_invalid(self) -> None:
        assert route_input(_state()) == "invalid"

    def test_empty_docs_list_routes_to_invalid(self) -> None:
        assert route_input(_state(docs_paths=[])) == "invalid"


class TestRouteDiagnosis:
    def test_missing_decision_stops(self) -> None:
        assert route_diagnosis(_state()) == "stop"

    def test_explicit_stop_stops(self) -> None:
        assert route_diagnosis(_state(routing_decision="stop")) == "stop"

    @pytest.mark.parametrize(
        "decision",
        ["retry", "regenerate", "replan"],
    )
    def test_corrective_decision_is_returned(
        self,
        decision: str,
    ) -> None:
        state = _state(routing_decision=decision)
        assert route_diagnosis(state) == decision

    @pytest.mark.parametrize(
        "decision",
        ["retry", "regenerate", "replan"],
    )
    def test_corrective_decision_is_counted_and_cleared(
        self,
        decision: str,
    ) -> None:
        state = _state(routing_decision=decision)

        route_diagnosis(state)

        assert state.route_counts[decision] == 1
        assert state.iteration_count == 1
        assert state.routing_decision is None

    def test_iteration_budget_stops_further_corrective_routes(self) -> None:
        state = _state(
            routing_decision="retry",
            iteration_count=6,
            max_iterations=6,
        )
        assert route_diagnosis(state) == "stop"

    def test_route_budget_stops_further_routes_for_that_route(self) -> None:
        state = _state(
            routing_decision="replan",
            max_per_route=2,
            route_counts={"replan": 2},
        )
        assert route_diagnosis(state) == "stop"

    def test_route_budget_does_not_block_a_different_route(self) -> None:
        state = _state(
            routing_decision="retry",
            max_per_route=2,
            route_counts={"replan": 2},
        )
        assert route_diagnosis(state) == "retry"

    def test_stop_does_not_consume_budget(self) -> None:
        state = _state(routing_decision="stop")
        route_diagnosis(state)
        assert state.iteration_count == 0
        assert state.route_counts == {}
