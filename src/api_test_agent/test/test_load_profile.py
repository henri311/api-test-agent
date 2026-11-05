from __future__ import annotations

import pytest
from pydantic import ValidationError

from api_test_agent.models import LoadProfile, LoadStage


def test_flat_profile_is_valid() -> None:
    profile = LoadProfile(
        users=10,
        ramp_up_seconds=10,
        duration_seconds=60,
    )

    assert profile.users == 10
    assert profile.ramp_up_seconds == 10
    assert profile.duration_seconds == 60
    assert profile.stages is None


def test_staged_profile_is_valid() -> None:
    profile = LoadProfile(
        stages=[
            LoadStage(duration_seconds=60, target_users=10),
            LoadStage(duration_seconds=60, target_users=50),
        ],
        abort_on_error_rate_percent=10,
    )

    assert profile.stages is not None
    assert len(profile.stages) == 2
    assert profile.abort_on_error_rate_percent == 10
    assert profile.users is None


def test_empty_profile_is_rejected() -> None:
    with pytest.raises(ValidationError, match="at least one setting"):
        LoadProfile()


def test_abort_only_profile_is_rejected() -> None:
    """An abort rule with no load defines nothing to abort."""

    with pytest.raises(ValidationError, match="at least one setting"):
        LoadProfile(abort_on_error_rate_percent=10)


def test_flat_settings_require_users() -> None:
    with pytest.raises(ValidationError, match="require 'users'"):
        LoadProfile(ramp_up_seconds=10, duration_seconds=60)


def test_mixing_flat_and_staged_is_rejected() -> None:
    with pytest.raises(ValidationError, match="cannot mix stages"):
        LoadProfile(
            users=10,
            stages=[LoadStage(duration_seconds=60, target_users=10)],
        )


def test_zero_users_is_rejected() -> None:
    with pytest.raises(ValidationError):
        LoadProfile(users=0, duration_seconds=60)


def test_empty_stages_list_is_rejected() -> None:
    with pytest.raises(ValidationError):
        LoadProfile(stages=[])


def test_unknown_key_is_rejected() -> None:
    with pytest.raises(ValidationError):
        LoadProfile(users=10, duration_seconds=60, unexpected=1)


def test_abort_rate_outside_zero_to_hundred_is_rejected() -> None:
    with pytest.raises(ValidationError):
        LoadProfile(
            users=10,
            duration_seconds=60,
            abort_on_error_rate_percent=101,
        )
