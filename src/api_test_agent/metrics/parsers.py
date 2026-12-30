from __future__ import annotations

import csv
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from .models import (
    JmeterSample,
    PytestCaseMetric,
    PytestMetrics,
)


def parse_pytest_junit_xml(
    path: str | Path,
    *,
    endpoint_by_test_id: dict[str, str] | None = None,
) -> PytestMetrics:
    """Parse pytest's JUnit XML output into normalized case metrics."""

    source_path = Path(path)
    tree = ET.parse(source_path)
    root = tree.getroot()
    mapping = endpoint_by_test_id or {}
    cases: list[PytestCaseMetric] = []

    for case in root.iter("testcase"):
        raw_name = case.attrib.get("name", "unknown")
        test_id = (
            raw_name[5:]
            if raw_name.startswith("test_")
            else raw_name
        )
        duration = float(case.attrib.get("time") or 0)
        failure = case.find("failure")
        error = case.find("error")
        skipped = case.find("skipped")

        if failure is not None:
            outcome = "failed"
        elif error is not None:
            outcome = "error"
        elif skipped is not None:
            outcome = "skipped"
        else:
            outcome = "passed"

        detail = None
        if failure is not None:
            detail = failure.attrib.get("message") or failure.text
        elif error is not None:
            detail = error.attrib.get("message") or error.text
        elif skipped is not None:
            detail = skipped.attrib.get("message") or skipped.text

        cases.append(
            PytestCaseMetric(
                test_id=test_id,
                endpoint_id=mapping.get(test_id),
                outcome=outcome,
                duration_seconds=max(duration, 0),
                error=detail.strip() if isinstance(detail, str) and detail.strip() else None,
            )
        )

    return PytestMetrics(
        source_path=str(source_path),
        total_cases=len(cases),
        passed_cases=sum(case.outcome == "passed" for case in cases),
        failed_cases=sum(case.outcome == "failed" for case in cases),
        error_cases=sum(case.outcome == "error" for case in cases),
        skipped_cases=sum(case.outcome == "skipped" for case in cases),
        duration_seconds=sum(case.duration_seconds for case in cases),
        cases=cases,
    )


def _datetime_from_millis(value: str | None) -> datetime:
    if value:
        try:
            return datetime.fromtimestamp(
                int(float(value)) / 1000,
                tz=UTC,
            )
        except (ValueError, OSError):
            pass
    return datetime.now(UTC)


def _optional_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _optional_int(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def parse_jmeter_jtl(path: str | Path) -> list[JmeterSample]:
    """Parse a JMeter CSV JTL file into normalized request samples."""

    source_path = Path(path)
    samples: list[JmeterSample] = []

    with source_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            if not row.get("label"):
                continue

            success_raw = (row.get("success") or "").strip().lower()
            success = success_raw in {"true", "1", "yes"}
            elapsed = _optional_float(row.get("elapsed")) or 0
            latency = _optional_float(row.get("Latency"))
            connect = _optional_float(row.get("Connect"))

            samples.append(
                JmeterSample(
                    timestamp=_datetime_from_millis(row.get("timeStamp")),
                    label=row["label"],
                    elapsed_ms=max(elapsed, 0),
                    latency_ms=latency,
                    connect_time_ms=connect,
                    success=success,
                    response_code=(row.get("responseCode") or None),
                    bytes_sent=_optional_int(row.get("sentBytes")),
                    bytes_received=_optional_int(row.get("bytes")),
                )
            )

    return samples
