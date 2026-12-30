from __future__ import annotations

import threading
from datetime import UTC, datetime

from .models import ServiceSample
from .providers import ServiceMetricsProvider


class ServiceMetricsSampler:
    """Sample a service provider in a background thread during execution."""

    def __init__(
        self,
        provider: ServiceMetricsProvider,
        *,
        interval_seconds: float = 1.0,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")

        self.provider = provider
        self.interval_seconds = interval_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._samples: list[ServiceSample] = []

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="api-test-agent-metrics-sampler",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._samples.append(self.provider.sample())
            except Exception as exc:
                self._samples.append(
                    ServiceSample(
                        timestamp=datetime.now(UTC),
                        source="sampler",
                        available=False,
                        error=f"Metrics sample failed: {exc}",
                    )
                )

            if self._stop_event.wait(self.interval_seconds):
                break

    def stop(self) -> list[ServiceSample]:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval_seconds + 1.0)
        return list(self._samples)

    def __enter__(self) -> ServiceMetricsSampler:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
