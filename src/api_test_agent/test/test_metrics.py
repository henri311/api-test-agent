from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from api_test_agent.context import build_test_context
from api_test_agent.execution import (
    Engine,
    ExecutionBatch,
    ExecutionResult,
    ExecutionStatus,
)
from api_test_agent.metrics import (
    DockerContainerMetricsProvider,
    LocalProcessMetricsProvider,
    ServiceMetricsSampler,
    ServiceSample,
    build_metrics_snapshot,
    parse_jmeter_jtl,
    parse_pytest_junit_xml,
)
from api_test_agent.orchestration.nodes import make_nodes
from api_test_agent.orchestration.state import RunState
from api_test_agent.models import (
    LatencyThreshold,
    PlannedTest,
    TestPlan,
    load_test_context,
)
from api_test_agent.parsers import load_contract


ROOT = Path(__file__).resolve().parents[1]
OPENAPI = ROOT / "examples" / "hk_passenger_openapi.yaml"
CONTEXT = ROOT / "examples" / "hk_passenger_test_context.yaml"


def _service_sample(
    *,
    cpu: float = 10,
    memory: int = 100,
    rx: int = 100,
    tx: int = 200,
    pids: int = 2,
) -> ServiceSample:
    return ServiceSample(
        timestamp=datetime.now(UTC),
        source="docker:c3322-node",
        cpu_percent=cpu,
        memory_bytes=memory,
        network_rx_bytes=rx,
        network_tx_bytes=tx,
        pids=pids,
    )


def test_docker_provider_parses_docker_stats(monkeypatch) -> None:
    completed = subprocess.CompletedProcess(
        args=["docker", "stats"],
        returncode=0,
        stdout=json.dumps(
            {
                "CPUPerc": "12.50%",
                "MemUsage": "12.5MiB / 7.65GiB",
                "NetIO": "1.2kB / 3.4kB",
                "PIDs": "4",
            }
        ),
        stderr="",
    )
    monkeypatch.setattr(
        "api_test_agent.metrics.providers.shutil.which",
        lambda binary: "/usr/bin/docker",
    )
    monkeypatch.setattr(
        "api_test_agent.metrics.providers.subprocess.run",
        lambda *args, **kwargs: completed,
    )

    sample = DockerContainerMetricsProvider("c3322-node").sample()

    assert sample.available is True
    assert sample.cpu_percent == 12.5
    assert sample.memory_bytes == int(12.5 * 1024**2)
    assert sample.memory_limit_bytes == int(7.65 * 1024**3)
    assert sample.network_rx_bytes == 1200
    assert sample.network_tx_bytes == 3400
    assert sample.pids == 4


def test_local_process_provider_parses_ps(monkeypatch) -> None:
    completed = subprocess.CompletedProcess(
        args=["ps"],
        returncode=0,
        stdout="15.5 2048\n",
        stderr="",
    )
    monkeypatch.setattr(
        "api_test_agent.metrics.providers.subprocess.run",
        lambda *args, **kwargs: completed,
    )

    sample = LocalProcessMetricsProvider(123).sample()

    assert sample.available is True
    assert sample.cpu_percent == 15.5
    assert sample.memory_bytes == 2048 * 1024
    assert sample.pids == 1


def test_sampler_collects_during_context_window() -> None:
    class Provider:
        def __init__(self):
            self.calls = 0

        def sample(self):
            self.calls += 1
            return _service_sample(cpu=self.calls)

    provider = Provider()
    sampler = ServiceMetricsSampler(provider, interval_seconds=0.01)
    sampler.start()
    time.sleep(0.035)
    samples = sampler.stop()

    assert samples
    assert samples[0].cpu_percent == 1


def test_pytest_parser_normalizes_junit_cases(tmp_path: Path) -> None:
    path = tmp_path / "pytest_results.xml"
    path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<testsuites>
  <testsuite tests="3">
    <testcase name="test_get_items_positive" time="0.25"/>
    <testcase name="test_get_items_negative" time="0.10">
      <failure message="expected 200"/>
    </testcase>
    <testcase name="test_get_items_skipped" time="0.00">
      <skipped message="not applicable"/>
    </testcase>
  </testsuite>
</testsuites>
""",
        encoding="utf-8",
    )

    parsed = parse_pytest_junit_xml(
        path,
        endpoint_by_test_id={"get_items_positive": "get_items"},
    )

    assert parsed.total_cases == 3
    assert parsed.passed_cases == 1
    assert parsed.failed_cases == 1
    assert parsed.skipped_cases == 1
    assert parsed.cases[0].endpoint_id == "get_items"
    assert parsed.cases[1].outcome == "failed"


def test_jmeter_parser_normalizes_jtl_samples(tmp_path: Path) -> None:
    path = tmp_path / "jmeter_results.jtl"
    path.write_text(
        "timeStamp,elapsed,label,responseCode,responseMessage,threadName,"
        "dataType,success,failureMessage,bytes,sentBytes,grpThreads,"
        "allThreads,URL,Latency,IdleTime,Connect\n"
        "1700000000000,250,stage-1 \u00b7 get_items_positive,200,OK,"
        "thread-1,text,true,,100,20,1,1,http://node-dev:8080/items,200,0,10\n"
        "1700000001000,700,stage-1 \u00b7 get_items_positive,500,Error,"
        "thread-2,text,false,boom,0,20,1,1,http://node-dev:8080/items,650,0,10\n",
        encoding="utf-8",
    )

    samples = parse_jmeter_jtl(path)

    assert len(samples) == 2
    assert samples[0].label == "stage-1 \u00b7 get_items_positive"
    assert samples[0].success is True
    assert samples[1].success is False
    assert samples[1].elapsed_ms == 700


def test_metrics_snapshot_combines_all_sources(tmp_path: Path) -> None:
    pytest_path = tmp_path / "pytest_results.xml"
    pytest_path.write_text(
        '<testsuite><testcase name="test_get_items_positive" '
        'time="0.1"/></testsuite>',
        encoding="utf-8",
    )
    jmeter_path = tmp_path / "jmeter_results.jtl"
    jmeter_path.write_text(
        "timeStamp,elapsed,label,responseCode,responseMessage,threadName,"
        "dataType,success,failureMessage,bytes,sentBytes,grpThreads,"
        "allThreads,URL,Latency,IdleTime,Connect\n"
        "1700000000000,250,stage-1 \u00b7 get_items_positive,200,OK,"
        "thread-1,text,true,,100,20,1,1,url,200,0,10\n",
        encoding="utf-8",
    )
    now = datetime.now(UTC)
    results = [
        ExecutionResult(
            run_id="r1",
            engine=Engine.PYTEST,
            status=ExecutionStatus.COMPLETED,
            exit_code=0,
            started_at=now,
            finished_at=now,
            duration_ms=100,
            result_path=str(pytest_path),
        ),
        ExecutionResult(
            run_id="r1",
            engine=Engine.JMETER,
            status=ExecutionStatus.COMPLETED,
            exit_code=0,
            started_at=now,
            finished_at=now,
            duration_ms=1000,
            result_path=str(jmeter_path),
        ),
    ]
    plan = TestPlan(
        plan_id="p",
        contract_ref="c",
        tests=[
            PlannedTest(
                test_id="get_items_positive",
                endpoint_id="get_items",
                category="functional",
                description="test",
            )
        ],
    )

    snapshot = build_metrics_snapshot(
        run_id="r1",
        execution=ExecutionBatch(run_id="r1", results=results),
        test_plan=plan,
        service_samples=[
            _service_sample(cpu=10, memory=100, rx=100, tx=200, pids=2),
            _service_sample(cpu=30, memory=300, rx=150, tx=300, pids=4),
        ],
    )

    assert snapshot.complete is True
    assert snapshot.pytest_metrics is not None
    assert snapshot.jmeter_metrics[0].summary.requests == 1
    assert snapshot.jmeter_metrics[0].endpoints[0].endpoint_id == "get_items"
    assert snapshot.service_metrics is not None
    assert snapshot.service_metrics.cpu_percent_avg == 20
    assert snapshot.service_metrics.cpu_percent_max == 30
    assert snapshot.service_metrics.memory_bytes_max == 300


def test_metrics_include_configured_latency_percentile(
    tmp_path: Path,
) -> None:
    contract = load_contract(OPENAPI)
    context = build_test_context(contract, load_test_context(CONTEXT))
    context.endpoints[0].thresholds.latency = LatencyThreshold(
        target_ms=300,
        percentile=90,
    )
    jmeter_path = tmp_path / "jmeter_results.jtl"
    rows = [
        "timeStamp,elapsed,label,responseCode,responseMessage,threadName,"
        "dataType,success,failureMessage,bytes,sentBytes,grpThreads,"
        "allThreads,URL,Latency,IdleTime,Connect",
        "1700000000000,100,stage-1 \u00b7 getPassengerDataByDate_performance,"
        "200,OK,thread-1,text,true,,100,20,1,1,url,90,0,5",
        "1700000001000,200,stage-1 \u00b7 getPassengerDataByDate_performance,"
        "200,OK,thread-1,text,true,,100,20,1,1,url,180,0,5",
        "1700000002000,300,stage-1 \u00b7 getPassengerDataByDate_performance,"
        "200,OK,thread-1,text,true,,100,20,1,1,url,270,0,5",
        "1700000003000,400,stage-1 \u00b7 getPassengerDataByDate_performance,"
        "200,OK,thread-1,text,true,,100,20,1,1,url,360,0,5",
        "1700000004000,500,stage-1 \u00b7 getPassengerDataByDate_performance,"
        "200,OK,thread-1,text,true,,100,20,1,1,url,450,0,5",
    ]
    jmeter_path.write_text("\n".join(rows), encoding="utf-8")
    now = datetime.now(UTC)
    plan = TestPlan(
        plan_id="p",
        contract_ref="c",
        tests=[
            PlannedTest(
                test_id="getPassengerDataByDate_performance",
                endpoint_id="getPassengerDataByDate",
                category="performance",
                description="performance",
            )
        ],
    )
    snapshot = build_metrics_snapshot(
        run_id="r1",
        execution=ExecutionBatch(
            run_id="r1",
            results=[
                ExecutionResult(
                    run_id="r1",
                    engine=Engine.JMETER,
                    status=ExecutionStatus.COMPLETED,
                    exit_code=0,
                    started_at=now,
                    finished_at=now,
                    duration_ms=5000,
                    result_path=str(jmeter_path),
                )
            ],
        ),
        test_plan=plan,
        test_context=context,
    )

    percentiles = {
        item.percentile: item.response_ms
        for item in snapshot.jmeter_metrics[0].summary.response_percentiles_ms
    }
    endpoint_percentiles = {
        item.percentile: item.response_ms
        for item in snapshot.jmeter_metrics[0].endpoints[
            0
        ].response_percentiles_ms
    }

    assert percentiles[50.0] == 300
    assert percentiles[90.0] == 460
    assert percentiles[95.0] == 480
    assert percentiles[99.0] == 496
    assert endpoint_percentiles[90.0] == 460


def test_collect_metrics_node_populates_typed_snapshot(tmp_path: Path) -> None:
    pytest_path = tmp_path / "pytest_results.xml"
    pytest_path.write_text(
        '<testsuite><testcase name="test_x_positive" time="0.1"/></testsuite>',
        encoding="utf-8",
    )
    now = datetime.now(UTC)
    state = RunState(
        run_id="r1",
        context_path="ctx.yaml",
        execution=ExecutionBatch(
            run_id="r1",
            results=[
                ExecutionResult(
                    run_id="r1",
                    engine=Engine.PYTEST,
                    status=ExecutionStatus.COMPLETED,
                    exit_code=0,
                    started_at=now,
                    finished_at=now,
                    duration_ms=100,
                    result_path=str(pytest_path),
                )
            ],
        ),
    )
    nodes = make_nodes(trace_root=tmp_path)

    nodes["collect_metrics"](state)

    assert state.metrics is not None
    assert state.metrics.pytest_metrics is not None
    assert state.trace[-1].stage == "collect_metrics"
    assert state.trace[-1].status == "completed"
