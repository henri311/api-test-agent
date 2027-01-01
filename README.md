# API Test Agent

A Python-based workflow for automated REST API testing.

The system accepts an API specification and a hand-authored test context, creates a structured test plan, generates pytest and Apache JMeter artefacts, executes them inside a Docker sandbox, collects normalized metrics, and renders a deterministic Markdown report.

## Current Status

Implemented:

- typed API contract, endpoint, test-plan, execution, and metrics models;
- OpenAPI parsing and context resolution;
- LangGraph orchestration with checkpointing and tracing;
- deterministic template planner;
- DeepSeek LLM planner adapter with structured-output validation;
- pytest and JMeter artefact generation;
- Docker sandbox execution with fixed commands and resource limits;
- pytest JUnit XML and JMeter JTL parsing;
- Docker-container and local-process service metrics;
- p50, p90, p95, and p99 response-time reporting;
- Markdown baseline report generation.

Planned:

- planner validation correction and automatic fallback;
- authenticated sandbox execution;
- runtime target URL propagation;
- MCP adapter for future agent tool use;
- rule-first diagnosis and critic routing;
- evaluation harness and comparative study;
- final demonstration interface.

## Architecture

```text
API specification / documentation
                 |
                 v
          Typed API contract
                 |
                 v
          Test context builder
                 |
                 v
         Test planning layer
          /             \
   template planner   LLM planner
          \             /
                 v
            TestPlan
                 |
                 v
      pytest / JMeter artefacts
                 |
                 v
        Docker execution sandbox
                 |
                 v
          ExecutionBatch
                 |
                 v
        MetricsSnapshot (M9)
                 |
                 v
          Markdown report (M10)
```

The target API service is separate from the execution sandbox. It may run in another Docker container or as a host process.

## Requirements

- Python 3.12+
- Pydantic
- PyYAML
- LangGraph
- LangGraph SQLite checkpointing
- Docker Desktop or Docker Engine
- pytest
- Java and Apache JMeter in the sandbox image
- `requests` if generated pytest files are executed outside the sandbox

## Installation

Install Python dependencies:

```bash
pip install -e ".[dev]"
```

Build the sandbox image:

```bash
docker build -t api-test-agent-sandbox:latest .
```

Run the test suite:

```bash
PYTHONPATH=src python3 -m pytest src/api_test_agent/test -v
```

## Example: Docker API Target

Assume the target API is running in a container named `api-service` on the `api-test-network` Docker network and is reachable at `http://api-service:8080`.

```python
from api_test_agent.execution import (
    DockerSandboxRunner,
    ExecutionGateway,
    SandboxConfig,
)
from api_test_agent.metrics import DockerContainerMetricsProvider
from api_test_agent.orchestration import run_graph

gateway = ExecutionGateway(
    DockerSandboxRunner(
        SandboxConfig(
            image="api-test-agent-sandbox:latest",
            network="api-test-network",
            base_url="http://api-service:8080",
        )
    )
)

state = run_graph(
    "demo-docker-1",
    context_path="path/to/docker_context.yaml",
    spec_path="path/to/openapi.yaml",
    run_root="runs",
    planner="template",
    execution_gateway=gateway,
    metrics_provider=DockerContainerMetricsProvider("api-service"),
    metrics_sample_interval_seconds=1.0,
    allowed_hosts=("api-service",),
)

print(state.completed_stages)
print(state.skipped_stages)
print(state.report)
```

The generated report is written to:

```text
runs/demo-docker-1/report.md
```

## Example: Local API Target

When the API runs on the host, the test execution remains inside Docker. The local API process is measured through its PID.

```python
from api_test_agent.execution import SandboxConfig
from api_test_agent.metrics import LocalProcessMetricsProvider

gateway = ExecutionGateway(
    DockerSandboxRunner(
        SandboxConfig(
            image="api-test-agent-sandbox:latest",
            network="bridge",
            base_url="http://host.docker.internal:8080",
        )
    )
)

state = run_graph(
    "demo-local-1",
    context_path="path/to/local_context.yaml",
    spec_path="path/to/openapi.yaml",
    run_root="runs",
    planner="template",
    execution_gateway=gateway,
    metrics_provider=LocalProcessMetricsProvider(api_pid),
    metrics_sample_interval_seconds=1.0,
    allowed_hosts=("host.docker.internal",),
)
```

Replace `api_pid` with the PID of the local API process. For staged profiles, the target hostname must be present in `allowed_hosts`.

The generated report is written to:

```text
runs/demo-local-1/report.md
```

## Test Context Configuration

The OpenAPI specification describes the API. `test_context.yaml` provides the run-scoped configuration that the specification cannot provide, such as:

- target base URL;
- selected load profile;
- authentication settings;
- load profiles;
- performance thresholds.

A minimal template is:

```yaml
run:
  name: "local-baseline"
  environment: "local"
  base_url: "http://api-service:8080"
  load_profile: "baseline"

auth:
  type: "none"
  credentials: {}

load_profiles:
  baseline:
    users: 10
    ramp_up_seconds: 10
    duration_seconds: 60

  stress:
    stages:
      - duration_seconds: 60
        target_users: 10
      - duration_seconds: 60
        target_users: 25
      - duration_seconds: 60
        target_users: 50

thresholds:
  defaults:
    latency:
      target_ms: 500
      percentile: 95
    max_error_rate_percent: 1

  per_endpoint: {}

  per_profile: {}
```

### Selecting a Load Profile

`run.load_profile` selects exactly one profile. A profile may contain multiple stages:

```yaml
load_profile: "stress"
```

This executes the stages inside the `stress` profile. It does not automatically execute every profile in `load_profiles`.

`baseline` uses flat settings:

```yaml
baseline:
  users: 10
  ramp_up_seconds: 10
  duration_seconds: 60
```

`stress` uses stages:

```yaml
stress:
  stages:
    - duration_seconds: 60
      target_users: 10
    - duration_seconds: 60
      target_users: 25
```

Do not mix `stages` with `users`, `ramp_up_seconds`, or `duration_seconds` in the same profile.

### Target Base URL

Use a base URL that is reachable from the Docker sandbox:

- API container on a shared Docker network:
  `http://api-service:8080`
- API running on the host:
  `http://host.docker.internal:8080`

For staged profiles, the target hostname must be authorized through `allowed_hosts` when running the orchestration graph.

### Authentication

For an unauthenticated API:

```yaml
auth:
  type: "none"
  credentials: {}
```

For an authenticated API, the credential key must match the OpenAPI security-scheme name:

```yaml
auth:
  type: "api_key"
  credentials:
    apiKey: "set-this-only-in-a-local-secret-file"
```

Never commit real credentials to the repository.

### Thresholds

Thresholds can be set globally, per endpoint, or per load profile:

```yaml
thresholds:
  defaults:
    latency:
      target_ms: 500
      percentile: 95
    max_error_rate_percent: 1
```

`per_endpoint` keys use the OpenAPI `operationId`, for example:

```yaml
per_endpoint:
  getResource:
    latency:
      target_ms: 300
      percentile: 90
```

The configured latency percentile is included in the generated metrics and report alongside the standard p50, p95, and p99 values.

## LLM Planner

The default runtime planner is deterministic and does not require an API key:

```python
planner="template"
```

To enable the LLM planner:

```bash
export DEEPSEEK_API_KEY="..."
export DEEPSEEK_MODEL="deepseek-flash"
```

Then run with:

```python
planner="llm"
```

The planner returns a validated `TestPlan` and never writes credentials into the plan or generated artefacts.

## Metrics and Report

M9 collects:

- pytest case outcomes;
- JMeter response time, latency, throughput, and error rate;
- per-endpoint metrics;
- per-stage metrics;
- configured response-time percentiles;
- Docker-container or local-process CPU and memory metrics;
- network counters when available.

The report uses normalized M9 results rather than reinterpreting raw logs. Raw evidence remains available under the run directory:

```text
runs/<run-id>/
├── checkpoint.sqlite
├── trace.jsonl
├── generated_tests.py
├── generated_performance.jmx
├── report.md
└── execution/
    ├── pytest_results.xml
    ├── jmeter_results.jtl
    ├── pytest.stdout.txt
    ├── pytest.stderr.txt
    ├── jmeter.stdout.txt
    └── jmeter.stderr.txt
```

## Security Model

- Generated tests run inside a restricted Docker container.
- The sandbox uses fixed pytest or JMeter commands, not arbitrary shell commands.
- Generated artefacts are mounted read-only.
- Only the execution output directory is writable.
- Credentials are not written into generated artefacts.
- Container metrics are sampled from the orchestration host, not from inside the sandbox.

## Limitations

- LLM planner validation failures are not yet retried.
- Authenticated sandbox execution is not yet wired.
- MCP is deferred until an agent requires dynamic tool access.
