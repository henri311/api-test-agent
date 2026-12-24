from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Engine(StrEnum):
    PYTEST = "pytest"
    JMETER = "jmeter"


class ExecutionStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class ExecutionResult(BaseModel):
    """Result of one bounded sandbox command."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    engine: Engine
    status: ExecutionStatus
    exit_code: int | None = None
    started_at: datetime
    finished_at: datetime
    duration_ms: float = Field(ge=0)
    stdout_path: str | None = None
    stderr_path: str | None = None
    result_path: str | None = None
    error: str | None = None

    @property
    def passed(self) -> bool:
        return (
            self.status is ExecutionStatus.COMPLETED
            and self.exit_code == 0
        )


class ExecutionBatch(BaseModel):
    """All sandbox runs performed for one orchestration run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    results: list[ExecutionResult] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.results) and all(
            result.passed for result in self.results
        )
