from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from api_test_agent.context import TestContext
from api_test_agent.execution import ExecutionBatch
from api_test_agent.metrics import MetricsSnapshot, ServiceSample
from api_test_agent.models import APIContract, TestPlan


StageStatus = Literal["completed", "skipped", "failed"]
RoutingDecision = Literal["retry", "regenerate", "replan", "stop"]


class StageRecord(BaseModel):
    """One finished stage execution."""

    model_config = ConfigDict(extra="forbid")

    stage: str
    status: StageStatus
    started_at: datetime
    finished_at: datetime
    duration_ms: float
    detail: str | None = None

    # Set when this stage was re-entered by a corrective route, naming
    # the routing decision that sent the run back here. ``None`` means
    # the stage was reached by normal forward progress.
    entered_via: RoutingDecision | None = None

    # Cost accounting. Deterministic and placeholder stages leave these at
    # zero; agent nodes populate them once implemented (M7 onward).
    model_calls: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class RunState(BaseModel):
    """State threaded through every orchestration node.

    Fields for later milestones are intentionally loose. Their models arrive
    in M6, M8, and Semester 2; typing them now would prejudge those designs.
    """

    model_config = ConfigDict(extra="forbid")

    # identity
    run_id: str

    # inputs
    spec_path: str | None = None
    docs_paths: list[str] = Field(default_factory=list)
    context_path: str

    # populated progressively
    contract: APIContract | None = None
    test_context: TestContext | None = None
    test_plan: TestPlan | None = None
    planner_strategy: str = "template"
    generated_pytest: str | None = None
    generated_jmx: str | None = None
    artefacts: list[dict] = Field(default_factory=list)
    execution: ExecutionBatch | None = None
    service_metric_samples: list[ServiceSample] = Field(default_factory=list)
    metrics: MetricsSnapshot | None = None
    diagnosis: dict | None = None
    report: str | None = None

    # control
    routing_decision: RoutingDecision | None = None
    completed_stages: list[str] = Field(default_factory=list)
    skipped_stages: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    trace: list[StageRecord] = Field(default_factory=list)

    # bounded corrective loops
    iteration_count: int = 0
    route_counts: dict[str, int] = Field(default_factory=dict)
    max_iterations: int = 6
    max_per_route: int = 2

    # Derived run-level cost, computed from the trace so it cannot drift.
    @property
    def total_tokens(self) -> int:
        return sum(record.total_tokens for record in self.trace)

    @property
    def total_model_calls(self) -> int:
        return sum(record.model_calls for record in self.trace)

    @property
    def total_duration_ms(self) -> float:
        """Sum of stage durations.

        This equals wall-clock time for a sequential graph. If stages ever
        run in parallel, compute from the first ``started_at`` to the last
        ``finished_at`` instead.
        """

        return sum(record.duration_ms for record in self.trace)
