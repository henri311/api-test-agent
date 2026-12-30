from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import UTC, datetime
from typing import Protocol

from .models import ServiceSample


class ServiceMetricsProvider(Protocol):
    """Host-side interface for sampling the API service."""

    def sample(self) -> ServiceSample:
        ...


_SIZE_PATTERN = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kKmMgGtT]?i?B)?\s*$"
)
_SIZE_MULTIPLIERS = {
    None: 1,
    "B": 1,
    "kB": 1_000,
    "KB": 1_000,
    "KiB": 1024,
    "MB": 1_000_000,
    "MiB": 1024**2,
    "GB": 1_000_000_000,
    "GiB": 1024**3,
    "TB": 1_000_000_000_000,
    "TiB": 1024**4,
}


def _parse_size(value: str | None) -> int | None:
    if not value:
        return None

    match = _SIZE_PATTERN.match(value)
    if match is None:
        return None

    amount = float(match.group(1))
    unit = match.group(2)
    multiplier = _SIZE_MULTIPLIERS.get(unit)
    if multiplier is None:
        return None

    return int(amount * multiplier)


def _parse_percent(value: str | None) -> float | None:
    if not value:
        return None

    try:
        return float(value.rstrip("%").strip())
    except ValueError:
        return None


def _parse_pair(
    value: str | None,
    parser,
) -> tuple[int | None, int | None]:
    if not value or "/" not in value:
        return None, None

    left, right = value.split("/", 1)
    return parser(left.strip()), parser(right.strip())


class DockerContainerMetricsProvider:
    """Read CPU, memory, and network stats for one Docker container."""

    def __init__(
        self,
        container_name: str,
        *,
        docker_binary: str = "docker",
        timeout_seconds: float = 5.0,
    ) -> None:
        self.container_name = container_name
        self.docker_binary = docker_binary
        self.timeout_seconds = timeout_seconds

    def sample(self) -> ServiceSample:
        timestamp = datetime.now(UTC)
        source = f"docker:{self.container_name}"

        if shutil.which(self.docker_binary) is None:
            return ServiceSample(
                timestamp=timestamp,
                source=source,
                available=False,
                error=f"Docker binary not found: {self.docker_binary}",
            )

        command = [
            self.docker_binary,
            "stats",
            "--no-stream",
            "--format",
            "{{json .}}",
            self.container_name,
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ServiceSample(
                timestamp=timestamp,
                source=source,
                available=False,
                error=f"Docker stats failed: {exc}",
            )

        if completed.returncode != 0:
            return ServiceSample(
                timestamp=timestamp,
                source=source,
                available=False,
                error=(
                    f"Docker stats exited with code "
                    f"{completed.returncode}: "
                    f"{completed.stderr.strip()[:300]}"
                ),
            )

        try:
            payload = json.loads(completed.stdout.strip().splitlines()[0])
        except (IndexError, json.JSONDecodeError) as exc:
            return ServiceSample(
                timestamp=timestamp,
                source=source,
                available=False,
                error=f"Could not parse Docker stats: {exc}",
            )

        memory, limit = _parse_pair(
            payload.get("MemUsage"),
            _parse_size,
        )
        rx, tx = _parse_pair(
            payload.get("NetIO"),
            _parse_size,
        )

        raw_pids = payload.get("PIDs")
        try:
            pids = int(raw_pids) if raw_pids is not None else None
        except (TypeError, ValueError):
            pids = None

        return ServiceSample(
            timestamp=timestamp,
            source=source,
            available=True,
            cpu_percent=_parse_percent(payload.get("CPUPerc")),
            memory_bytes=memory,
            memory_limit_bytes=limit,
            network_rx_bytes=rx,
            network_tx_bytes=tx,
            pids=pids,
        )


class LocalProcessMetricsProvider:
    """Read CPU and memory stats for a local API process."""

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def sample(self) -> ServiceSample:
        timestamp = datetime.now(UTC)
        source = f"process:{self.pid}"

        try:
            completed = subprocess.run(
                [
                    "ps",
                    "-p",
                    str(self.pid),
                    "-o",
                    "%cpu=,rss=",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ServiceSample(
                timestamp=timestamp,
                source=source,
                available=False,
                error=f"Process metrics failed: {exc}",
            )

        values = completed.stdout.strip().split()
        if completed.returncode != 0 or len(values) < 2:
            return ServiceSample(
                timestamp=timestamp,
                source=source,
                available=False,
                error=f"Could not read local process {self.pid}",
            )

        try:
            cpu_percent = float(values[0])
            rss_kib = int(values[1])
        except (TypeError, ValueError) as exc:
            return ServiceSample(
                timestamp=timestamp,
                source=source,
                available=False,
                error=f"Could not parse process metrics: {exc}",
            )

        return ServiceSample(
            timestamp=timestamp,
            source=source,
            available=True,
            cpu_percent=cpu_percent,
            memory_bytes=rss_kib * 1024,
            pids=1,
        )


class NullServiceMetricsProvider:
    """Explicitly record that service-side metrics are unavailable."""

    def sample(self) -> ServiceSample:
        return ServiceSample(
            timestamp=datetime.now(UTC),
            source="none",
            available=False,
            error="No service metrics provider configured",
        )
