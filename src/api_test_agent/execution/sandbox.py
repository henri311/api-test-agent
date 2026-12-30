from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .models import Engine, ExecutionResult, ExecutionStatus


@dataclass(frozen=True)
class SandboxConfig:
    image: str = "api-test-agent-sandbox:latest"
    network: str = "none"
    cpus: str = "1"
    memory: str = "512m"
    pids_limit: int = 128
    base_url: str = "http://host.docker.internal:8080"


class DockerSandboxRunner:
    """Run pytest or JMeter in a restricted Docker container."""

    def __init__(
        self,
        config: SandboxConfig | None = None,
        *,
        docker_binary: str = "docker",
    ) -> None:
        self.config = config or SandboxConfig()
        self.docker_binary = docker_binary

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
        started_at = datetime.now(UTC)
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        artefact = Path(artefact_path)

        if shutil.which(self.docker_binary) is None:
            return self._result(
                run_id=run_id,
                engine=engine,
                status=ExecutionStatus.FAILED,
                started_at=started_at,
                exit_code=None,
                error=f"Docker binary not found: {self.docker_binary}",
            )

        if engine is Engine.PYTEST:
            command = self._pytest_command(artefact)
            result_path = output_path / "pytest_results.xml"
        elif engine is Engine.JMETER:
            command = self._jmeter_command(artefact)
            result_path = output_path / "jmeter_results.jtl"
        else:
            raise ValueError(f"Unsupported execution engine: {engine!r}")

        # Insert the sandbox policy and bind mounts before the image name.
        # The engine command itself is fixed here.
        command[2:2] = [
            "--rm",
            "--network",
            self.config.network,
            "--cpus",
            self.config.cpus,
            "--memory",
            self.config.memory,
            "--pids-limit",
            str(self.config.pids_limit),
            "-e",
            f"BASE_URL={base_url or self.config.base_url}",
            "-v",
            f"{artefact.resolve()}:/workspace/{artefact.name}:ro",
            "-v",
            f"{output_path.resolve()}:/output:rw",
            "--workdir",
            "/workspace",
        ]

        stdout_path = output_path / f"{engine.value}.stdout.txt"
        stderr_path = output_path / f"{engine.value}.stderr.txt"
        error: str | None = None
        status = ExecutionStatus.COMPLETED
        exit_code: int | None = None

        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            exit_code = completed.returncode
            stdout_path.write_text(completed.stdout, encoding="utf-8")
            stderr_path.write_text(completed.stderr, encoding="utf-8")
            if exit_code not in {0, 1}:
                status = ExecutionStatus.FAILED
                error = f"{engine.value} exited with code {exit_code}"
        except subprocess.TimeoutExpired as exc:
            status = ExecutionStatus.TIMED_OUT
            error = f"{engine.value} timed out after {timeout_seconds}s"
            if exc.stdout:
                stdout_path.write_text(
                    exc.stdout if isinstance(exc.stdout, str)
                    else exc.stdout.decode("utf-8", errors="replace"),
                    encoding="utf-8",
                )
            if exc.stderr:
                stderr_path.write_text(
                    exc.stderr if isinstance(exc.stderr, str)
                    else exc.stderr.decode("utf-8", errors="replace"),
                    encoding="utf-8",
                )
        except OSError as exc:
            status = ExecutionStatus.FAILED
            error = f"Unable to start Docker sandbox: {exc}"

        return self._result(
            run_id=run_id,
            engine=engine,
            status=status,
            started_at=started_at,
            exit_code=exit_code,
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            result_path=str(result_path),
            error=error,
        )

    def _pytest_command(
        self,
        artefact: Path,
    ) -> list[str]:
        return [
            self.docker_binary,
            "run",
            self.config.image,
            "python",
            "-m",
            "pytest",
            "-q",
            "--junitxml=/output/pytest_results.xml",
            f"/workspace/{artefact.name}",
        ]

    def _jmeter_command(
        self,
        artefact: Path,
    ) -> list[str]:
        return [
            self.docker_binary,
            "run",
            self.config.image,
            "jmeter",
            "-n",
            "-t",
            f"/workspace/{artefact.name}",
            "-l",
            "/output/jmeter_results.jtl",
            "-j",
            "/output/jmeter.log",
        ]

    @staticmethod
    def _result(
        *,
        run_id: str,
        engine: Engine,
        status: ExecutionStatus,
        started_at: datetime,
        exit_code: int | None,
        stdout_path: str | None = None,
        stderr_path: str | None = None,
        result_path: str | None = None,
        error: str | None = None,
    ) -> ExecutionResult:
        finished_at = datetime.now(UTC)
        return ExecutionResult(
            run_id=run_id,
            engine=engine,
            status=status,
            exit_code=exit_code,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=(finished_at - started_at).total_seconds() * 1000,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            result_path=result_path,
            error=error,
        )
