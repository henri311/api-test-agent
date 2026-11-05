from __future__ import annotations

import hashlib
from pathlib import Path

from api_test_agent.models import APIContract, SourceRef

from .normalized import from_normalized_dict
from .openapi import _parse_spec_text, normalize_openapi_spec


def load_contract(path: Path) -> APIContract:
    """Load an OpenAPI specification and return a validated APIContract.

    Accepts .yaml, .yml, or .json containing an OpenAPI document.
    The file is read once; parsing and normalization happen in memory.
    """
    path = Path(path)
    raw_text = path.read_text(encoding="utf-8")
    data = _parse_spec_text(raw_text, path)

    if not isinstance(data, dict):
        raise ValueError(
            f"Unexpected document shape in {str(path)!r}: "
            f"top-level keys are unavailable "
            f"(got {type(data).__name__}, not an object). "
            "Expected an OpenAPI document with openapi or swagger plus paths"
        )

    is_openapi = (
        ("openapi" in data or "swagger" in data)
        and "paths" in data
    )

    if not is_openapi:
        keys = ", ".join(sorted(repr(key) for key in data)) or "(none)"
        raise ValueError(
            f"Unexpected document shape in {str(path)!r}: "
            f"top-level keys are {keys}. "
            "Expected an OpenAPI document with openapi or swagger plus paths"
        )

    content_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

    normalized = normalize_openapi_spec(
        spec=data,
        source_path=str(path),
        raw_text=raw_text,
    )

    source = SourceRef(
        document=str(path),
        content_hash=content_hash,
    )

    return from_normalized_dict(normalized, source=source)