from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from api_test_agent.models import (
    AuthConfig,
    AuthType,
    LatencyThreshold,
    LoadProfile,
    RunSettings,
    TestContextFile as ContextFile,
    ThresholdSet,
    Thresholds,
    load_test_context,
)


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CONTEXT = PACKAGE_ROOT / "examples" / "hk_passenger_test_context.yaml"


def _valid_file(**overrides: object) -> ContextFile:
    data: dict[str, object] = {
        "run": RunSettings(
            name="test-run",
            environment="local",
            base_url="http://localhost:8080",
            load_profile="baseline",
        ),
        "auth": AuthConfig(type=AuthType.NONE),
        "load_profiles": {
            "baseline": LoadProfile(
                users=10,
                ramp_up_seconds=10,
                duration_seconds=60,
            )
        },
        "thresholds": Thresholds(
            defaults=ThresholdSet(
                latency=LatencyThreshold(target_ms=500, percentile=95),
            )
        ),
    }
    data.update(overrides)
    return ContextFile.model_validate(data)


def test_example_context_file_loads() -> None:
    context = load_test_context(CONTEXT)

    assert context.run.load_profile == "baseline"
    assert context.run.base_url.host == "localhost"
    assert set(context.load_profiles) == {"baseline", "stress"}
    assert context.auth.type is AuthType.NONE

    latency = context.thresholds.defaults.latency
    assert latency is not None
    assert latency.target_ms == 500
    assert latency.percentile == 95

    post_override = context.thresholds.per_endpoint["addPassengerData"]
    assert post_override.max_error_rate_percent == 0
    assert post_override.latency is not None
    assert post_override.latency.target_ms == 800


def test_selected_profile_must_exist() -> None:
    with pytest.raises(ValidationError, match="not defined"):
        _valid_file(
            run=RunSettings(
                name="test-run",
                environment="local",
                base_url="http://localhost:8080",
                load_profile="spike",
            )
        )


def test_selected_profile_error_lists_available_profiles() -> None:
    with pytest.raises(ValidationError) as excinfo:
        _valid_file(
            run=RunSettings(
                name="test-run",
                environment="local",
                base_url="http://localhost:8080",
                load_profile="spike",
            )
        )

    assert "baseline" in str(excinfo.value)


def test_credentials_are_empty_when_auth_type_is_none() -> None:
    with pytest.raises(ValidationError, match="must be empty"):
        AuthConfig(
            type=AuthType.NONE,
            credentials={"apiKey": "secret"},
        )


def test_credentials_are_stored_as_secret_str() -> None:
    auth = AuthConfig(
        type=AuthType.API_KEY,
        credentials={"apiKey": "sk-live-abc123"},
    )

    stored = auth.credentials["apiKey"]
    assert isinstance(stored, SecretStr)
    assert stored.get_secret_value() == "sk-live-abc123"


def test_credentials_are_redacted_when_serialised() -> None:
    """Credentials must not leak through dumps, reprs, or logs."""

    auth = AuthConfig(
        type=AuthType.API_KEY,
        credentials={"apiKey": "sk-live-abc123"},
    )

    rendered = (
        str(auth.model_dump()),
        auth.model_dump_json(),
        str(auth.model_dump(mode="json")),
        repr(auth),
    )

    for text in rendered:
        assert "sk-live-abc123" not in text

    # The key name may remain, but the value must be masked.
    assert "**********" in auth.model_dump_json()


def test_negative_latency_target_is_rejected() -> None:
    with pytest.raises(ValidationError):
        LatencyThreshold(target_ms=-1, percentile=95)


def test_percentile_above_hundred_is_rejected() -> None:
    with pytest.raises(ValidationError):
        LatencyThreshold(target_ms=100, percentile=101)


def test_percentile_zero_is_rejected() -> None:
    with pytest.raises(ValidationError):
        LatencyThreshold(target_ms=100, percentile=0)


def test_error_rate_above_hundred_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ThresholdSet(max_error_rate_percent=150)


def test_non_mapping_yaml_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "context.yaml"
    path.write_text("- just\n- a\n- list\n", encoding="utf-8")

    with pytest.raises(ValidationError):
        load_test_context(path)


def test_invalid_yaml_raises_value_error(tmp_path: Path) -> None:
    path = tmp_path / "context.yaml"
    path.write_text("run: [unclosed\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid YAML"):
        load_test_context(path)


def test_missing_context_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_test_context(tmp_path / "absent.yaml")
