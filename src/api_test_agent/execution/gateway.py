from __future__ import annotations

from pathlib import Path
from typing import Protocol

from .models import Engine, ExecutionResult


class SandboxRunner(Protocol):
    """Narrow execution boundary used by the orchestration graph."""

    def run(
        self,
        *,
        run_id: str,
        engine: Engine,
        artefact_path: str | Path,
        output_dir: str | Path,
        timeout_seconds: int,
        base_url: str | None = None,
    ) -> ExecutionResult:
        ...


class ExecutionGateway:
    """High-level, policy-checked gateway around a sandbox runner."""

    def __init__(
        self,
        runner: SandboxRunner,
        *,
        max_timeout_seconds: int = 8 * 60 * 60,
        pytest_timeout_seconds: int = 120,
        jmeter_grace_seconds: int = 60,
        max_jmeter_timeout_seconds: int | None = None,
    ) -> None:
        if max_timeout_seconds < 1:
            raise ValueError("max_timeout_seconds must be positive")
        if pytest_timeout_seconds < 1:
            raise ValueError("pytest_timeout_seconds must be positive")
        if jmeter_grace_seconds < 0:
            raise ValueError("jmeter_grace_seconds must be non-negative")

        self.runner = runner
        self.max_timeout_seconds = max_timeout_seconds
        self.pytest_timeout_seconds = pytest_timeout_seconds
        self.jmeter_grace_seconds = jmeter_grace_seconds
        self.max_jmeter_timeout_seconds = (
            max_jmeter_timeout_seconds or max_timeout_seconds
        )

    def _validate(
        self,
        *,
        artefact_path: Path,
        output_dir: Path,
        timeout_seconds: int,
    ) -> None:
        if timeout_seconds < 1 or timeout_seconds > self.max_timeout_seconds:
            raise ValueError(
                "timeout_seconds must be between 1 and "
                f"{self.max_timeout_seconds}"
            )

        if not artefact_path.is_file():
            raise FileNotFoundError(
                f"Generated artefact does not exist: {artefact_path}"
            )

        output_dir.mkdir(parents=True, exist_ok=True)

    def run_pytest(
        self,
        *,
        run_id: str,
        artefact_path: str | Path,
        output_dir: str | Path,
        timeout_seconds: int = 120,
        base_url: str | None = None,
    ) -> ExecutionResult:
        path = Path(artefact_path)
        output = Path(output_dir)
        self._validate(
            artefact_path=path,
            output_dir=output,
            timeout_seconds=timeout_seconds,
        )
        return self.runner.run(
            run_id=run_id,
            engine=Engine.PYTEST,
            artefact_path=path,
            output_dir=output,
            timeout_seconds=timeout_seconds,
            base_url=base_url,
        )

    def run_jmeter(
        self,
        *,
        run_id: str,
        artefact_path: str | Path,
        output_dir: str | Path,
        timeout_seconds: int | None = None,
        planned_duration_seconds: int | None = None,
        base_url: str | None = None,
    ) -> ExecutionResult:
        path = Path(artefact_path)
        output = Path(output_dir)
        if timeout_seconds is None:
            if planned_duration_seconds is None:
                raise ValueError(
                    "JMeter needs timeout_seconds or "
                    "planned_duration_seconds"
                )
            timeout_seconds = min(
                planned_duration_seconds + self.jmeter_grace_seconds,
                self.max_jmeter_timeout_seconds,
            )

        self._validate(
            artefact_path=path,
            output_dir=output,
            timeout_seconds=timeout_seconds,
        )
        return self.runner.run(
            run_id=run_id,
            engine=Engine.JMETER,
            artefact_path=path,
            output_dir=output,
            timeout_seconds=timeout_seconds,
            base_url=base_url,
        )
