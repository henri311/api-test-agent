from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from api_test_agent.execution import (
    Engine,
    ExecutionGateway,
    ExecutionResult,
    ExecutionStatus,
)
from api_test_agent.generation import plan_from_contract
from api_test_agent.orchestration.nodes import make_nodes
from api_test_agent.orchestration.state import RunState


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
OPENAPI = PACKAGE_ROOT / "examples" / "hk_passenger_openapi.yaml"
CONTEXT = PACKAGE_ROOT / "examples" / "hk_passenger_test_context.yaml"


@pytest.fixture()
def nodes(tmp_path: Path):
    return make_nodes(trace_root=tmp_path)


@pytest.fixture()
def state() -> RunState:
    return RunState(
        run_id="run-1",
        context_path=str(CONTEXT),
        spec_path=str(OPENAPI),
    )


class TestNodeRegistry:
    def test_all_ten_nodes_are_registered(self, nodes) -> None:
        assert set(nodes) == {
            "inspect_input",
            "parse_openapi",
            "extract_from_docs",
            "build_context",
            "plan_tests",
            "generate_tests",
            "execute_tests",
            "collect_metrics",
            "diagnose",
            "build_report",
        }

    def test_every_node_is_callable(self, nodes) -> None:
        assert all(callable(node) for node in nodes.values())


class TestInspectInput:
    def test_records_no_error_when_spec_path_is_present(
        self, nodes, state
    ) -> None:
        nodes["inspect_input"](state)
        assert state.errors == []

    def test_records_no_error_when_docs_are_present(
        self, nodes, state
    ) -> None:
        state.spec_path = None
        state.docs_paths = ["docs/api.md"]
        nodes["inspect_input"](state)
        assert state.errors == []

    def test_records_an_error_when_no_input_is_supplied(
        self, nodes, state
    ) -> None:
        state.spec_path = None
        state.docs_paths = []

        nodes["inspect_input"](state)

        assert len(state.errors) == 1
        assert "No input supplied" in state.errors[0]
        # Finding nothing is not a failure: the router terminates the run.
        assert state.trace[-1].status == "completed"

    def test_does_not_duplicate_the_no_input_error(
        self, nodes, state
    ) -> None:
        state.spec_path = None

        nodes["inspect_input"](state)
        nodes["inspect_input"](state)

        assert len(state.errors) == 1


class TestParseOpenapi:
    def test_builds_a_contract(self, nodes, state) -> None:
        nodes["parse_openapi"](state)

        assert state.contract is not None
        assert len(state.contract.endpoints) == 4
        assert state.completed_stages == ["parse_openapi"]

    def test_missing_spec_path_is_recorded_as_failed(
        self, nodes, state
    ) -> None:
        state.spec_path = None

        with pytest.raises(ValueError, match="no OpenAPI specification path"):
            nodes["parse_openapi"](state)

        assert state.trace[-1].status == "failed"

    def test_missing_spec_file_is_recorded_as_failed(
        self, nodes, state
    ) -> None:
        state.spec_path = "/definitely/not/a/spec.yaml"

        with pytest.raises(FileNotFoundError):
            nodes["parse_openapi"](state)

        assert state.trace[-1].status == "failed"


class TestBuildContext:
    def test_builds_the_test_context(self, nodes, state) -> None:
        nodes["parse_openapi"](state)
        nodes["build_context"](state)

        assert state.test_context is not None
        assert len(state.test_context.endpoints) == 4
        assert all(
            "base URL" in warning
            for warning in state.test_context.warnings
        )
        assert state.completed_stages == ["parse_openapi", "build_context"]

    def test_missing_contract_is_recorded_as_failed(
        self, nodes, state
    ) -> None:
        with pytest.raises(RuntimeError, match="no API contract is available"):
            nodes["build_context"](state)

        assert state.trace[-1].status == "failed"
        assert state.test_context is None

    def test_build_context_accepts_runtime_allowed_hosts(
        self,
        tmp_path: Path,
    ) -> None:
        data = yaml.safe_load(CONTEXT.read_text(encoding="utf-8"))
        data["run"]["load_profile"] = "stress"
        data["run"]["base_url"] = "http://node-dev:8080"
        context_path = tmp_path / "stress_context.yaml"
        context_path.write_text(
            yaml.safe_dump(data, sort_keys=False),
            encoding="utf-8",
        )

        state = RunState(
            run_id="run-stress",
            context_path=str(context_path),
            spec_path=str(OPENAPI),
        )
        nodes = make_nodes(
            trace_root=tmp_path,
            allowed_hosts=("node-dev",),
        )

        nodes["parse_openapi"](state)
        nodes["build_context"](state)

        assert state.test_context is not None
        assert state.test_context.load_profile_name == "stress"
        assert len(state.test_context.load_profile.stages) == 4


class TestPlanningAndGeneration:
    def test_plan_tests_creates_a_typed_plan(
        self, nodes, state
    ) -> None:
        nodes["parse_openapi"](state)
        nodes["build_context"](state)
        nodes["plan_tests"](state)

        assert state.test_plan is not None
        assert state.test_plan == plan_from_contract(
            state.contract,
            state.test_context,
        )
        assert "plan_tests" in state.completed_stages

    def test_plan_tests_requires_test_context(self, nodes, state) -> None:
        nodes["parse_openapi"](state)

        with pytest.raises(RuntimeError, match="no test context"):
            nodes["plan_tests"](state)

    def test_generate_tests_writes_both_artefacts(
        self, nodes, state
    ) -> None:
        nodes["parse_openapi"](state)
        nodes["build_context"](state)
        nodes["plan_tests"](state)
        nodes["generate_tests"](state)

        assert state.generated_pytest is not None
        assert state.generated_jmx is not None
        assert Path(state.generated_pytest).exists()
        assert Path(state.generated_jmx).exists()
        assert {item["kind"] for item in state.artefacts} == {
            "pytest",
            "jmeter",
        }
        assert "generate_tests" in state.completed_stages

    def test_generate_tests_requires_a_plan(self, nodes, state) -> None:
        nodes["parse_openapi"](state)
        nodes["build_context"](state)

        with pytest.raises(RuntimeError, match="no test plan"):
            nodes["generate_tests"](state)


class TestExecution:
    def test_execute_tests_uses_injected_gateway(
        self,
        tmp_path: Path,
    ) -> None:
        class FakeRunner:
            def __init__(self):
                self.calls = []

            def run(self, **kwargs):
                self.calls.append(kwargs)
                now = kwargs.get("started_at")
                return ExecutionResult(
                    run_id="run-1",
                    engine=kwargs["engine"],
                    status=ExecutionStatus.COMPLETED,
                    exit_code=0,
                    started_at=now or __import__("datetime").datetime.now(
                        __import__("datetime").UTC
                    ),
                    finished_at=now or __import__("datetime").datetime.now(
                        __import__("datetime").UTC
                    ),
                    duration_ms=1,
                )

        runner = FakeRunner()
        nodes = make_nodes(
            trace_root=tmp_path,
            execution_gateway=ExecutionGateway(runner),
        )
        state = RunState(
            run_id="run-1",
            context_path=str(CONTEXT),
            spec_path=str(OPENAPI),
        )
        nodes["parse_openapi"](state)
        nodes["build_context"](state)
        nodes["plan_tests"](state)
        nodes["generate_tests"](state)
        nodes["execute_tests"](state)

        assert state.execution is not None
        assert len(state.execution.results) == 2
        assert {call["engine"] for call in runner.calls} == {
            Engine.PYTEST,
            Engine.JMETER,
        }

    def test_execute_tests_skips_without_gateway(self, nodes, state) -> None:
        nodes["execute_tests"](state)
        assert state.trace[-1].status == "skipped"
        assert state.execution is None


class TestPlaceholders:
    @pytest.mark.parametrize(
        "stage",
        [
            "extract_from_docs",
            "collect_metrics",
            "diagnose",
            "build_report",
        ],
    )
    def test_placeholder_is_recorded_as_skipped(
        self, nodes, state, stage: str
    ) -> None:
        nodes[stage](state)

        record = state.trace[-1]
        assert record.stage == stage
        assert record.status == "skipped"
        assert record.detail
        assert stage in state.skipped_stages
        assert stage not in state.completed_stages

    @pytest.mark.parametrize(
        "stage",
        ["extract_from_docs"],
    )
    def test_placeholder_does_not_change_the_contract(
        self, nodes, state, stage: str
    ) -> None:
        nodes["parse_openapi"](state)
        before = state.contract.model_dump()

        nodes[stage](state)

        assert state.contract.model_dump() == before

    def test_diagnose_does_not_choose_a_route(self, nodes, state) -> None:
        nodes["diagnose"](state)
        assert state.routing_decision is None
