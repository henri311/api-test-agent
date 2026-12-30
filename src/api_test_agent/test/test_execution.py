from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from api_test_agent.execution import (
    DockerSandboxRunner,
    Engine,
    ExecutionBatch,
    ExecutionGateway,
    ExecutionResult,
    ExecutionStatus,
    SandboxConfig,
)


def _result(
    *,
    engine: Engine,
    status: ExecutionStatus = ExecutionStatus.COMPLETED,
    exit_code: int | None = 0,
) -> ExecutionResult:
    started = datetime.now(UTC)
    return ExecutionResult(
        run_id="r1",
        engine=engine,
        status=status,
        exit_code=exit_code,
        started_at=started,
        finished_at=started,
        duration_ms=1,
    )


class FakeRunner:
    def __init__(self, results: list[ExecutionResult]) -> None:
        self.results = list(results)
        self.calls: list[dict] = []

    def run(self, **kwargs) -> ExecutionResult:
        self.calls.append(kwargs)
        return self.results.pop(0)


def test_execution_result_passed_semantics() -> None:
    assert _result(engine=Engine.PYTEST).passed is True
    assert _result(
        engine=Engine.PYTEST,
        exit_code=1,
    ).passed is False
    assert _result(
        engine=Engine.PYTEST,
        status=ExecutionStatus.TIMED_OUT,
        exit_code=0,
    ).passed is False


def test_execution_batch_is_passed_only_when_all_results_pass() -> None:
    batch = ExecutionBatch(
        run_id="r1",
        results=[
            _result(engine=Engine.PYTEST),
            _result(engine=Engine.JMETER),
        ],
    )
    assert batch.passed is True

    failed = ExecutionBatch(
        run_id="r1",
        results=[
            _result(engine=Engine.PYTEST),
            _result(
                engine=Engine.JMETER,
                exit_code=1,
            ),
        ],
    )
    assert failed.passed is False


def test_gateway_routes_pytest_and_jmeter_to_runner(tmp_path: Path) -> None:
    pytest_file = tmp_path / "generated_tests.py"
    jmx_file = tmp_path / "generated_performance.jmx"
    pytest_file.write_text("def test_ok(): pass\n")
    jmx_file.write_text("<jmeterTestPlan/>")

    runner = FakeRunner(
        [
            _result(engine=Engine.PYTEST),
            _result(engine=Engine.JMETER),
        ]
    )
    gateway = ExecutionGateway(runner)

    first = gateway.run_pytest(
        run_id="r1",
        artefact_path=pytest_file,
        output_dir=tmp_path / "out",
        base_url="http://localhost:8080",
    )
    second = gateway.run_jmeter(
        run_id="r1",
        artefact_path=jmx_file,
        output_dir=tmp_path / "out",
        planned_duration_seconds=60,
        base_url="http://localhost:8080",
    )

    assert first.engine is Engine.PYTEST
    assert second.engine is Engine.JMETER
    assert [call["engine"] for call in runner.calls] == [
        Engine.PYTEST,
        Engine.JMETER,
    ]
    assert (tmp_path / "out").exists()
    assert runner.calls[1]["timeout_seconds"] == 120


def test_gateway_rejects_missing_artefact(tmp_path: Path) -> None:
    gateway = ExecutionGateway(FakeRunner([]))

    with pytest.raises(FileNotFoundError, match="does not exist"):
        gateway.run_pytest(
            run_id="r1",
            artefact_path=tmp_path / "missing.py",
            output_dir=tmp_path / "out",
        )


def test_gateway_rejects_timeout_above_limit(tmp_path: Path) -> None:
    artefact = tmp_path / "test.py"
    artefact.write_text("pass\n")
    gateway = ExecutionGateway(FakeRunner([]), max_timeout_seconds=10)

    with pytest.raises(ValueError, match="timeout_seconds"):
        gateway.run_pytest(
            run_id="r1",
            artefact_path=artefact,
            output_dir=tmp_path / "out",
            timeout_seconds=11,
        )


def test_gateway_derives_jmeter_timeout_from_profile_duration(
    tmp_path: Path,
) -> None:
    artefact = tmp_path / "generated_performance.jmx"
    artefact.write_text("<jmeterTestPlan/>")
    runner = FakeRunner([_result(engine=Engine.JMETER)])
    gateway = ExecutionGateway(
        runner,
        jmeter_grace_seconds=60,
    )

    gateway.run_jmeter(
        run_id="r1",
        artefact_path=artefact,
        output_dir=tmp_path / "out",
        planned_duration_seconds=1800,
    )

    assert runner.calls[0]["timeout_seconds"] == 1860


def test_docker_runner_builds_restricted_pytest_command(
    monkeypatch,
    tmp_path: Path,
) -> None:
    artefact = tmp_path / "generated_tests.py"
    artefact.write_text("def test_ok(): pass\n")
    completed = type(
        "Completed",
        (),
        {"returncode": 0, "stdout": "1 passed\n", "stderr": ""},
    )()
    captured: list[list[str]] = []

    monkeypatch.setattr(
        "shutil.which",
        lambda binary: "/usr/bin/docker",
    )

    def fake_run(command, **kwargs):
        captured.append(command)
        return completed

    monkeypatch.setattr("subprocess.run", fake_run)
    result = DockerSandboxRunner().run(
        run_id="r1",
        engine=Engine.PYTEST,
        artefact_path=artefact,
        output_dir=tmp_path / "out",
        timeout_seconds=10,
        base_url="http://localhost:8080",
    )

    command = captured[0]
    assert result.passed is True
    assert "--network" in command
    assert command[command.index("--network") + 1] == "none"
    assert "--memory" in command
    assert "--cpus" in command
    assert str(artefact.resolve()) in " ".join(command)
    assert "python" in command
    assert "pytest" in command
    assert "--junitxml=/output/pytest_results.xml" in command
    assert "BASE_URL=http://localhost:8080" in command
    assert command.index("--rm") < command.index(
        "api-test-agent-sandbox:latest"
    )
    assert result.result_path is not None
    assert result.result_path.endswith("pytest_results.xml")


def test_docker_runner_builds_jmeter_command(
    monkeypatch,
    tmp_path: Path,
) -> None:
    artefact = tmp_path / "generated_performance.jmx"
    artefact.write_text("<jmeterTestPlan/>")
    completed = type(
        "Completed",
        (),
        {"returncode": 0, "stdout": "", "stderr": ""},
    )()
    captured: list[list[str]] = []
    monkeypatch.setattr("shutil.which", lambda binary: "/usr/bin/docker")

    def fake_run(command, **kwargs):
        captured.append(command)
        return completed

    monkeypatch.setattr("subprocess.run", fake_run)
    result = DockerSandboxRunner().run(
        run_id="r1",
        engine=Engine.JMETER,
        artefact_path=artefact,
        output_dir=tmp_path / "out",
        timeout_seconds=10,
    )

    assert result.engine is Engine.JMETER
    assert "jmeter" in captured[0]
    assert "/output/jmeter_results.jtl" in captured[0]
    assert "/output/jmeter.log" in captured[0]
    assert captured[0].index("--rm") < captured[0].index(
        "api-test-agent-sandbox:latest"
    )
