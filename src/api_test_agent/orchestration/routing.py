from __future__ import annotations

from typing import Literal

from .state import RunState


def route_input(
    state: RunState,
) -> Literal["spec", "docs", "invalid"]:
    """Choose the contract-construction path for this run.

    The decision is made here, from the recorded paths, rather than in the
    ``inspect_input`` node. A specification takes precedence when both are
    supplied.
    """

    if state.spec_path:
        return "spec"

    if state.docs_paths:
        return "docs"

    return "invalid"


def route_diagnosis(
    state: RunState,
) -> Literal["retry", "regenerate", "replan", "stop"]:
    """Follow the critic's routing decision, within the loop budget.

    Anything other than an explicit corrective decision stops the run. A
    corrective route is converted to ``stop`` when the overall iteration
    budget or the per-route budget is exhausted.
    """

    decision = state.routing_decision or "stop"

    if decision == "stop":
        return "stop"

    if state.iteration_count >= state.max_iterations:
        return "stop"

    if (
        state.route_counts.get(decision, 0)
        >= state.max_per_route
    ):
        return "stop"

    state.route_counts[decision] = (
        state.route_counts.get(decision, 0) + 1
    )
    state.iteration_count += 1

    # The decision has been consumed: the next stage records it as
    # ``entered_via``, so it must not linger for later stages.
    state.routing_decision = None

    return decision
