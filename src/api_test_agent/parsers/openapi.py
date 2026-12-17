from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import yaml


HTTP_METHODS = {
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "head",
    "options",
    "trace",
}


def _parse_spec_text(raw_text: str, path: Path) -> dict[str, Any]:
    """Parse an already-read YAML or JSON document.

    Shared by load_spec and load_contract so load_contract reads its
    input file only once.
    """
    suffix = path.suffix.lower()

    if suffix == ".json":
        data = json.loads(raw_text)
    elif suffix in {".yaml", ".yml"}:
        data = yaml.safe_load(raw_text)
    else:
        raise ValueError(
            f"Unsupported file extension for {str(path)!r}: {suffix!r}; "
            "expected .yaml, .yml, or .json"
        )

    if not isinstance(data, dict):
        raise ValueError(
            f"Unexpected document shape in {str(path)!r}: "
            f"expected a top-level object, got {type(data).__name__}"
        )

    return data


def load_spec(path: str | Path) -> dict[str, Any]:
    """Read a YAML or JSON document and return its top-level dictionary."""
    path = Path(path)
    raw_text = path.read_text(encoding="utf-8")
    return _parse_spec_text(raw_text, path)


def sha256_text(text: str) -> str:
    """Hash the UTF-8 encoding of the supplied raw text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def get_by_json_pointer(document: dict[str, Any], pointer: str) -> Any:
    """Resolve a local object-based JSON pointer.

    External references are preserved by resolve_refs rather than loaded.
    """
    if not pointer.startswith("#/"):
        raise ValueError(f"Only local refs are supported right now: {pointer}")

    parts = pointer[2:].split("/")
    current: Any = document

    for part in parts:
        part = part.replace("~1", "/").replace("~0", "~")

        if isinstance(current, dict):
            current = current.get(part)
        else:
            return None

        if current is None:
            return None

    return current


def resolve_refs(
    node: Any,
    document: dict[str, Any],
    max_depth: int = 20,
    current_depth: int = 0,
    seen_refs: set[str] | None = None,
) -> Any:
    """Resolve local references using the existing normalization behavior.

    External references remain unchanged. Circular and missing local
    references retain the existing circular_ref and unresolved markers.
    """
    if seen_refs is None:
        seen_refs = set()

    if current_depth > max_depth:
        return node

    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]

            if not isinstance(ref, str):
                return node

            if not ref.startswith("#/"):
                return node

            if ref in seen_refs:
                return {
                    "$ref": ref,
                    "circular_ref": True,
                }

            target = get_by_json_pointer(document, ref)

            if target is None:
                return {
                    "$ref": ref,
                    "unresolved": True,
                }

            seen_refs.add(ref)

            resolved_target = resolve_refs(
                copy.deepcopy(target),
                document,
                max_depth=max_depth,
                current_depth=current_depth + 1,
                seen_refs=seen_refs,
            )

            seen_refs.remove(ref)

            siblings = {key: value for key, value in node.items() if key != "$ref"}
            if siblings and isinstance(resolved_target, dict):
                resolved_target.update(siblings)

            return resolved_target

        return {
            key: resolve_refs(
                value,
                document,
                max_depth=max_depth,
                current_depth=current_depth + 1,
                seen_refs=seen_refs,
            )
            for key, value in node.items()
        }

    if isinstance(node, list):
        return [
            resolve_refs(
                item,
                document,
                max_depth=max_depth,
                current_depth=current_depth + 1,
                seen_refs=seen_refs,
            )
            for item in node
        ]

    return node


def ref_to_name(ref: str | None) -> str | None:
    """Convert a schema reference to its final path component."""
    if not ref or not isinstance(ref, str):
        return None

    return ref.rstrip("/").split("/")[-1]


def extract_schema_info(
    schema: dict[str, Any] | None,
    spec: dict[str, Any],
) -> dict[str, Any] | None:
    """Preserve reference metadata alongside the resolved schema."""
    if not schema:
        return None

    schema_ref = schema.get("$ref") if isinstance(schema, dict) else None
    schema_name = ref_to_name(schema_ref)
    resolved_schema = resolve_refs(schema, spec)

    return {
        "schema_ref": schema_ref,
        "schema_name": schema_name,
        "schema": resolved_schema,
    }


def extract_content(
    content: dict[str, Any] | None,
    spec: dict[str, Any],
) -> dict[str, Any]:
    """Extract media types, schemas, examples, and encoding."""
    if not content:
        return {}

    extracted = {}

    for content_type, media_obj in content.items():
        schema = None
        examples = {}

        if isinstance(media_obj, dict):
            schema = media_obj.get("schema")

            if "example" in media_obj:
                examples["example"] = media_obj.get("example")

            if "examples" in media_obj:
                examples["examples"] = media_obj.get("examples")

            encoding = media_obj.get("encoding", {})
        else:
            encoding = {}

        extracted[content_type] = {
            "schema_info": extract_schema_info(schema, spec),
            "examples": examples,
            "encoding": encoding,
        }

    return extracted


def choose_preferred_content_type(
    content_map: dict[str, Any],
) -> str | None:
    """Keep the existing media-type preference order."""
    if not content_map:
        return None

    preferred_order = [
        "application/json",
        "application/x-www-form-urlencoded",
        "multipart/form-data",
        "application/octet-stream",
        "application/xml",
    ]

    for item in preferred_order:
        if item in content_map:
            return item

    return next(iter(content_map.keys()))


def normalize_parameter(
    param: dict[str, Any],
    spec: dict[str, Any],
) -> dict[str, Any]:
    """Normalize a parameter without generating test values."""
    resolved_param = resolve_refs(param, spec)

    schema = resolved_param.get("schema", {})
    resolved_schema = resolve_refs(schema, spec) if schema else None

    examples = {}

    if "example" in resolved_param:
        examples["example"] = resolved_param.get("example")

    if "examples" in resolved_param:
        examples["examples"] = resolved_param.get("examples")

    return {
        "name": resolved_param.get("name"),
        "in": resolved_param.get("in"),
        "required": resolved_param.get("required", False),
        "description": resolved_param.get("description"),
        "schema": resolved_schema,
        "style": resolved_param.get("style"),
        "explode": resolved_param.get("explode"),
        "deprecated": resolved_param.get("deprecated", False),
        "allow_empty_value": resolved_param.get("allowEmptyValue", False),
        "allow_reserved": resolved_param.get("allowReserved", False),
        "examples": examples,
    }


def group_parameters(
    parameters: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Group parameters by OpenAPI location."""
    grouped = {
        "path": [],
        "query": [],
        "header": [],
        "cookie": [],
    }

    for param in parameters:
        location = param.get("in", "query")
        grouped.setdefault(location, []).append(param)

    return grouped


def extract_request_body(
    operation: dict[str, Any],
    spec: dict[str, Any],
) -> dict[str, Any] | None:
    """Extract request-body metadata and content."""
    request_body = operation.get("requestBody")

    if not request_body:
        return None

    request_body = resolve_refs(request_body, spec)

    content_map = extract_content(request_body.get("content", {}), spec)
    preferred = choose_preferred_content_type(content_map)

    return {
        "description": request_body.get("description"),
        "required": request_body.get("required", False),
        "content": content_map,
        "preferred_content_type": preferred,
    }


def extract_responses(
    operation: dict[str, Any],
    spec: dict[str, Any],
) -> list[dict[str, Any]]:
    """Extract response metadata, headers, and content."""
    responses = operation.get("responses", {}) or {}
    normalized_responses = []

    for status_code, response in responses.items():
        response = resolve_refs(response, spec)

        content_map = extract_content(response.get("content", {}), spec)
        preferred = choose_preferred_content_type(content_map)

        normalized_responses.append(
            {
                "status_code": str(status_code),
                "description": response.get("description"),
                "headers": resolve_refs(response.get("headers", {}), spec),
                "content": content_map,
                "preferred_content_type": preferred,
            }
        )

    return normalized_responses


def extract_security_for_operation(
    operation: dict[str, Any],
    global_security: list[dict[str, Any]],
    security_schemes: dict[str, Any],
) -> dict[str, Any]:
    """Preserve OpenAPI security groups.

    Each OpenAPI requirement object is one group of schemes that must all
    be supplied (AND). Multiple objects in the array are alternatives (OR).
    """
    if "security" in operation:
        security_requirements = operation["security"]
    else:
        security_requirements = global_security or []

    if not isinstance(security_requirements, list):
        security_requirements = []

    normalized = []

    for requirement in security_requirements:
        if not isinstance(requirement, dict):
            continue

        group = []
        for scheme_name, scopes in requirement.items():
            if not isinstance(scheme_name, str):
                continue

            scheme = security_schemes.get(scheme_name, {})

            group.append(
                {
                    "scheme_name": scheme_name,
                    "type": scheme.get("type"),
                    "in": scheme.get("in"),
                    "name": scheme.get("name"),
                    "scheme": scheme.get("scheme"),
                    "bearer_format": scheme.get("bearerFormat"),
                    "flows": scheme.get("flows"),
                    "open_id_connect_url": scheme.get("openIdConnectUrl"),
                    "scopes": scopes or [],
                }
            )

        if group:
            normalized.append({"schemes": group})

    return {
        "auth_required": len(normalized) > 0,
        "requirements": normalized,
    }


def normalize_schemas(spec: dict[str, Any]) -> dict[str, Any]:
    """Normalize component schemas without generating test hints."""
    schemas = spec.get("components", {}).get("schemas", {}) or {}
    normalized = {}

    for schema_name, schema in schemas.items():
        normalized[schema_name] = {
            "name": schema_name,
            "schema": resolve_refs(schema, spec),
        }

    return normalized


def normalize_security_schemes(spec: dict[str, Any]) -> dict[str, Any]:
    """Normalize components.securitySchemes."""
    schemes = spec.get("components", {}).get("securitySchemes", {}) or {}
    normalized = {}

    for name, scheme in schemes.items():
        normalized[name] = resolve_refs(scheme, spec)

    return normalized


def normalize_servers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize API-level servers."""
    servers = spec.get("servers", []) or []

    return [
        {
            "url": server.get("url"),
            "description": server.get("description"),
            "variables": server.get("variables", {}),
        }
        for server in servers
        if isinstance(server, dict)
    ]


def build_url_template(base_url: str | None, path: str) -> str:
    """Join the base URL and operation path."""
    if not base_url:
        return path

    return base_url.rstrip("/") + "/" + path.lstrip("/")


def build_endpoint_id(
    method: str,
    path: str,
    operation: dict[str, Any],
) -> str:
    """Use operationId or the existing normalized fallback identifier."""
    if operation.get("operationId"):
        return operation["operationId"]

    cleaned_path = (
        path.strip("/")
        .replace("/", "_")
        .replace("{", "")
        .replace("}", "")
        .replace("-", "_")
    )

    if not cleaned_path:
        cleaned_path = "root"

    return f"{method.lower()}_{cleaned_path}"


def normalize_endpoint(
    path: str,
    method: str,
    operation: dict[str, Any],
    path_item: dict[str, Any],
    spec: dict[str, Any],
    base_url: str | None,
    global_security: list[dict[str, Any]],
    security_schemes: dict[str, Any],
) -> dict[str, Any]:
    """Normalize an operation without changing the artifact structure."""
    path_level_params = path_item.get("parameters", []) or []
    operation_params = operation.get("parameters", []) or []
    raw_params = path_level_params + operation_params

    normalized_params = [
        normalize_parameter(param, spec)
        for param in raw_params
    ]

    endpoint_id = build_endpoint_id(method, path, operation)

    security = extract_security_for_operation(
        operation=operation,
        global_security=global_security,
        security_schemes=security_schemes,
    )

    return {
        "endpoint_id": endpoint_id,
        "method": method.upper(),
        "path": path,
        "url_template": build_url_template(base_url, path),
        "tags": operation.get("tags", []),
        "summary": operation.get("summary"),
        "description": operation.get("description"),
        "operation_id": operation.get("operationId"),
        "deprecated": operation.get("deprecated", False),
        "parameters": group_parameters(normalized_params),
        "request_body": extract_request_body(operation, spec),
        "responses": extract_responses(operation, spec),
        "security": security,
        "external_docs": operation.get("externalDocs"),
        "callbacks": resolve_refs(operation.get("callbacks", {}), spec),
        "vendor_extensions": {
            key: value
            for key, value in operation.items()
            if key.startswith("x-")
        },
    }


def normalize_openapi_spec(
    spec: dict[str, Any],
    source_path: str | None = None,
    raw_text: str | None = None,
) -> dict[str, Any]:
    """Produce the existing normalized OpenAPI dictionary.

    This function performs no file I/O and generates no test cases.
    """
    servers = normalize_servers(spec)
    base_url = servers[0]["url"] if servers else None

    security_schemes = normalize_security_schemes(spec)
    global_security = spec.get("security", []) or []

    paths = spec.get("paths", {}) or {}
    endpoints = []

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue

        for method, operation in path_item.items():
            method_lower = method.lower()

            if method_lower not in HTTP_METHODS:
                continue

            if not isinstance(operation, dict):
                continue

            endpoint = normalize_endpoint(
                path=path,
                method=method_lower,
                operation=operation,
                path_item=path_item,
                spec=spec,
                base_url=base_url,
                global_security=global_security,
                security_schemes=security_schemes,
            )
            endpoints.append(endpoint)

    return {
        "source": {
            "path": source_path,
            "content_hash": sha256_text(raw_text) if raw_text is not None else None,
        },
        "api": {
            "openapi_version": spec.get("openapi") or spec.get("swagger"),
            "title": spec.get("info", {}).get("title"),
            "description": spec.get("info", {}).get("description"),
            "version": spec.get("info", {}).get("version"),
            "terms_of_service": spec.get("info", {}).get("termsOfService"),
            "contact": spec.get("info", {}).get("contact"),
            "license": spec.get("info", {}).get("license"),
            "external_docs": spec.get("externalDocs"),
            "servers": servers,
            "base_url": base_url,
            "tags": spec.get("tags", []),
        },
        "security_schemes": security_schemes,
        "schemas": normalize_schemas(spec),
        "endpoints": endpoints,
        "stats": {
            "endpoint_count": len(endpoints),
            "schema_count": len(spec.get("components", {}).get("schemas", {}) or {}),
            "security_scheme_count": len(security_schemes),
        },
    }
