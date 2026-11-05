from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


_SCHEMA_SINGLE_KEYWORDS = (
    "additionalProperties",
    "contains",
    "propertyNames",
    "not",
)

_SCHEMA_LIST_KEYWORDS = (
    "allOf",
    "anyOf",
    "oneOf",
    "prefixItems",
)


def _validate_schema_node(
    node: Any,
    path: str,
    issues: list[str],
) -> None:
    """Collect structural and project-policy issues recursively.

    Only supported inline schema keywords are traversed.
    References are not resolved.
    """
    if isinstance(node, bool):
        return

    if not isinstance(node, dict):
        issues.append(f"{path} must be a schema object or boolean")
        return

    properties = node.get("properties")

    if "properties" in node and not isinstance(properties, dict):
        issues.append(f"{path}.properties must be an object")

    if "required" in node:
        required = node["required"]

        if not isinstance(required, list) or not all(
            isinstance(name, str) for name in required
        ):
            issues.append(
                f"{path}.required must be a list of strings; "
                "boolean values such as required: true are invalid"
            )
        elif "properties" not in node or isinstance(properties, dict):
            # Project-specific policy, not a JSON Schema requirement:
            # required names must be declared in local properties.
            #
            # If properties is malformed, avoid a secondary
            # undeclared-properties error.
            declared = (
                set(properties)
                if isinstance(properties, dict)
                else set()
            )
            undeclared = sorted(set(required) - declared)

            if undeclared:
                issues.append(
                    f"{path}.required names undeclared properties: "
                    f"{undeclared}"
                )

    if isinstance(properties, dict):
        for name, child in properties.items():
            child_path = f"{path}.properties[{name!r}]"

            if not isinstance(name, str):
                issues.append(
                    f"{child_path} property name must be a string"
                )

            _validate_schema_node(child, child_path, issues)

    if "items" in node:
        items = node["items"]

        # Accept tuple-style items for compatibility with older
        # JSON Schema drafts. This is not dialect-specific validation.
        if isinstance(items, list):
            for index, child in enumerate(items):
                _validate_schema_node(
                    child,
                    f"{path}.items[{index}]",
                    issues,
                )
        else:
            _validate_schema_node(
                items,
                f"{path}.items",
                issues,
            )

    for keyword in _SCHEMA_SINGLE_KEYWORDS:
        if keyword in node:
            _validate_schema_node(
                node[keyword],
                f"{path}.{keyword}",
                issues,
            )

    for keyword in _SCHEMA_LIST_KEYWORDS:
        if keyword not in node:
            continue

        children = node[keyword]
        keyword_path = f"{path}.{keyword}"

        if not isinstance(children, list):
            issues.append(
                f"{keyword_path} must be a list of schemas"
            )
            continue

        for index, child in enumerate(children):
            _validate_schema_node(
                child,
                f"{keyword_path}[{index}]",
                issues,
            )


class SchemaSpec(BaseModel):
    """Lossless storage for an object-valued JSON Schema fragment.

    Construction does not perform JSON Schema meta-schema validation.

    Explicit validation checks selected structural rules and a
    project-specific policy requiring required names to be declared
    in the same node's properties.

    Validation does not resolve references, inspect every schema
    keyword, or enforce a particular JSON Schema/OpenAPI dialect.
    """

    model_config = ConfigDict(extra="ignore")

    raw: dict[str, Any] = Field(default_factory=dict)

    def validation_issues(self) -> list[str]:
        """Return issues with paths without modifying the stored schema."""
        issues: list[str] = []
        _validate_schema_node(self.raw, "$", issues)
        return issues

    def validate_strict(self) -> None:
        """Raise ValueError with the first reported validation issue."""
        issues = self.validation_issues()
        if issues:
            raise ValueError(issues[0])

    @property
    def type(self) -> str | list[str] | None:
        value = self.raw.get("type")
        if value is None or isinstance(value, str):
            return value
        if isinstance(value, list) and all(
            isinstance(item, str) for item in value
        ):
            return value
        raise ValueError("Schema 'type' must be a string or list of strings")

    @property
    def properties(self) -> dict[str, Any]:
        value = self.raw.get("properties", {})
        if not isinstance(value, dict):
            raise ValueError("Schema 'properties' must be an object")
        return value

    @property
    def required(self) -> list[str]:
        value = self.raw.get("required", [])
        if not isinstance(value, list) or not all(
            isinstance(item, str) for item in value
        ):
            raise ValueError("Schema 'required' must be a list of strings")
        return value

    @property
    def items(
        self,
    ) -> dict[str, Any] | list[dict[str, Any] | bool] | bool | None:
        value = self.raw.get("items")
        if value is None or isinstance(value, (dict, bool)):
            return value
        if isinstance(value, list) and all(
            isinstance(item, (dict, bool)) for item in value
        ):
            return value
        raise ValueError(
            "Schema 'items' must be a schema object, boolean, "
            "or list of schema objects/booleans"
        )


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="ignore")

    document: str
    section: str | None = Field(default=None)
    content_hash: str | None = Field(default=None)