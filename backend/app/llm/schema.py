"""JSON Schema handling for tools and structured output.

Schemas are authored in a *portable subset* (see :class:`app.llm.types.ToolSpec`) so that the strict modes
of both protocols can be derived mechanically:

* :func:`check_portable` reports what leaves the subset (used by tests of tool definitions and by the
  structured-output flow before a schema is sent anywhere);
* :func:`to_openai_strict` produces the form OpenAI strict mode accepts;
* :func:`to_anthropic_strict` produces the form Anthropic structured outputs and strict tools accept.

The transforms never mutate their input.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterator
from typing import Any

__all__ = [
    "MAX_SCHEMA_DEPTH",
    "MAX_SCHEMA_PROPERTIES",
    "TOOL_NAME_PATTERN",
    "SchemaNotStrictable",
    "check_portable",
    "inline_refs",
    "is_portable",
    "is_valid_tool_name",
    "to_anthropic_strict",
    "to_openai_strict",
]

MAX_SCHEMA_DEPTH = 5
MAX_SCHEMA_PROPERTIES = 100
TOOL_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

_SCALAR_TYPES = frozenset({"string", "integer", "number", "boolean", "null"})
_STRING_FORMATS = frozenset({"date", "date-time"})
_NOT_PORTABLE = ("oneOf", "allOf", "not", "if", "then", "else", "pattern", "patternProperties", "$ref", "$defs")
_OPENAI_UNSUPPORTED = ("allOf", "not", "dependentRequired", "dependentSchemas", "if", "then", "else")
_ANTHROPIC_MOVED_TO_DESCRIPTION = (
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "maxItems",
    "uniqueItems",
)


class SchemaNotStrictable(ValueError):
    """The schema uses a construct the target strict mode does not support."""


def is_valid_tool_name(name: str) -> bool:
    """Tool names valid on both protocols."""
    return TOOL_NAME_PATTERN.fullmatch(name) is not None


def _children(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for key in ("properties", "$defs", "definitions"):
        group = node.get(key)
        if isinstance(group, dict):
            yield from (value for value in group.values() if isinstance(value, dict))
    items = node.get("items")
    if isinstance(items, dict):
        yield items
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        group = node.get(key)
        if isinstance(group, list):
            yield from (value for value in group if isinstance(value, dict))


def _is_object(node: dict[str, Any]) -> bool:
    return node.get("type") == "object" or "properties" in node


def _reject_free_keys(node: dict[str, Any]) -> None:
    """Strict modes only know closed objects. Closing an object that is meant to take any key would leave
    ``{}`` as its only valid value, so such a schema has no strict form."""
    if node.get("additionalProperties") or "patternProperties" in node or "properties" not in node:
        raise SchemaNotStrictable("an object with free keys cannot be expressed in strict mode")


def check_portable(schema: dict[str, Any]) -> list[str]:
    """Problems that keep ``schema`` out of the portable subset; empty when it is portable.

    Portable means: an object root; every property listed in ``required``; ``additionalProperties: false``
    on every object; optional values expressed as ``anyOf`` with ``null``; no ``oneOf`` / ``allOf`` /
    ``not`` / conditionals / references / ``pattern``; at most :data:`MAX_SCHEMA_DEPTH` levels and
    :data:`MAX_SCHEMA_PROPERTIES` properties in total.
    """
    problems: list[str] = []
    property_count = 0

    def walk(node: dict[str, Any], path: str, depth: int) -> None:
        nonlocal property_count
        if depth > MAX_SCHEMA_DEPTH:
            problems.append(f"{path}: nested deeper than {MAX_SCHEMA_DEPTH} levels")
            return
        for keyword in _NOT_PORTABLE:
            if keyword in node:
                problems.append(f"{path}: keyword {keyword!r} is not portable")
        declared = node.get("type")
        if isinstance(declared, list):
            problems.append(f"{path}: use anyOf with null instead of a type list")
        elif isinstance(declared, str) and declared not in _SCALAR_TYPES | {"object", "array"}:
            problems.append(f"{path}: unknown type {declared!r}")
        if declared == "string" and "format" in node and node["format"] not in _STRING_FORMATS:
            problems.append(f"{path}: string format {node['format']!r} is not portable")
        if _is_object(node):
            properties = node.get("properties")
            if not isinstance(properties, dict):
                problems.append(f"{path}: an object needs 'properties'")
                properties = {}
            property_count += len(properties)
            required = node.get("required")
            listed = set(required) if isinstance(required, list) else set()
            missing = [name for name in properties if name not in listed]
            if missing:
                problems.append(f"{path}: properties not listed in 'required': {', '.join(sorted(missing))}")
            if node.get("additionalProperties") is not False:
                problems.append(f"{path}: 'additionalProperties' must be false")
            for name, child in properties.items():
                if isinstance(child, dict):
                    walk(child, f"{path}.{name}", depth + 1)
                else:
                    problems.append(f"{path}.{name}: a property schema must be an object")
        items = node.get("items")
        if declared == "array":
            if isinstance(items, dict):
                walk(items, f"{path}[]", depth + 1)
            else:
                problems.append(f"{path}: an array needs an 'items' schema")
        alternatives = node.get("anyOf")
        if isinstance(alternatives, list):
            for position, alternative in enumerate(alternatives):
                if isinstance(alternative, dict):
                    walk(alternative, f"{path}|{position}", depth)

    if not isinstance(schema, dict) or schema.get("type") != "object":
        return ["$: the root must be an object schema"]
    walk(schema, "$", 1)
    if property_count > MAX_SCHEMA_PROPERTIES:
        problems.append(f"$: more than {MAX_SCHEMA_PROPERTIES} properties in total")
    return problems


def is_portable(schema: dict[str, Any]) -> bool:
    return not check_portable(schema)


def _resolve_pointer(root: dict[str, Any], reference: str) -> dict[str, Any]:
    if not reference.startswith("#/"):
        raise SchemaNotStrictable(f"only local references are supported, got {reference!r}")
    node: Any = root
    for token in reference[2:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or key not in node:
            raise SchemaNotStrictable(f"unresolvable reference {reference!r}")
        node = node[key]
    if not isinstance(node, dict):
        raise SchemaNotStrictable(f"reference {reference!r} does not point to a schema")
    return node


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Replace every local ``$ref`` by the schema it points to and drop ``$defs`` / ``definitions``.

    Schemas generated from nested Pydantic models use references; inlining brings them into the portable
    subset. Keywords written next to a ``$ref`` (a ``description``, for example) are kept. Raises
    :class:`SchemaNotStrictable` for recursive, remote or dangling references.
    """

    def expand_value(value: Any, trail: tuple[str, ...]) -> Any:
        if isinstance(value, list):
            return [expand_value(item, trail) for item in value]
        return expand(value, trail) if isinstance(value, dict) else value

    def expand(node: dict[str, Any], trail: tuple[str, ...]) -> dict[str, Any]:
        reference = node.get("$ref")
        if isinstance(reference, str):
            if reference == "#" or reference in trail:
                raise SchemaNotStrictable("recursive schemas are not supported")
            target = expand(_resolve_pointer(schema, reference), (*trail, reference))
            siblings = {key: expand_value(value, trail) for key, value in node.items() if key != "$ref"}
            return {**target, **siblings}
        return {key: expand_value(value, trail) for key, value in node.items() if key not in ("$defs", "definitions")}

    return expand(schema, ())


def _nullable(prop: dict[str, Any]) -> dict[str, Any]:
    """The same property schema, additionally accepting ``null``."""
    if "$ref" in prop or "anyOf" in prop:
        alternatives = prop["anyOf"] if "anyOf" in prop and len(prop) == 1 else [prop]
        if any(isinstance(alt, dict) and alt.get("type") == "null" for alt in alternatives):
            return prop
        return {"anyOf": [*alternatives, {"type": "null"}]}
    declared = prop.get("type")
    types = declared if isinstance(declared, list) else [declared] if declared else []
    if "null" not in types:
        prop["type"] = [*types, "null"]
    if "enum" in prop and None not in prop["enum"]:
        prop["enum"] = [*prop["enum"], None]
    return prop


def to_openai_strict(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema in OpenAI strict form (``function.strict`` / ``response_format.json_schema.strict``).

    Every property is listed in ``required`` (previously optional ones become nullable), every object
    gets ``additionalProperties: false`` and ``oneOf`` is rewritten to ``anyOf``. Raises
    :class:`SchemaNotStrictable` for a non-object root, for objects with free keys and for keywords outside
    the documented subset.
    """
    out = copy.deepcopy(schema)
    if out.get("type") != "object" or "anyOf" in out:
        raise SchemaNotStrictable("the root schema must be an object (not anyOf)")

    def walk(node: dict[str, Any]) -> None:
        unsupported = [keyword for keyword in _OPENAI_UNSUPPORTED if keyword in node]
        if unsupported:
            raise SchemaNotStrictable(f"unsupported keyword(s) for strict mode: {', '.join(unsupported)}")
        if "oneOf" in node:
            node["anyOf"] = node.pop("oneOf")
        if _is_object(node):
            _reject_free_keys(node)
            properties = node["properties"]
            required = set(node.get("required") or [])
            for name in list(properties):
                if name not in required and isinstance(properties[name], dict):
                    properties[name] = _nullable(properties[name])
            node["required"] = list(properties)
            node["additionalProperties"] = False
        for child in _children(node):
            walk(child)

    walk(out)
    return out


def to_anthropic_strict(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema in the form Anthropic structured outputs and strict tools accept.

    Every object gets ``additionalProperties: false``; numeric, string-length and item-count bounds are
    moved into ``description`` (they stay guidance for the model and are enforced by application-side
    validation). Raises :class:`SchemaNotStrictable` for recursive or unresolvable references and for
    objects with free keys.
    """
    inline_refs(schema)  # raises for recursive references; the references themselves are kept
    out = copy.deepcopy(schema)

    def walk(node: dict[str, Any]) -> None:
        notes = [f"{keyword}={node.pop(keyword)!r}" for keyword in _ANTHROPIC_MOVED_TO_DESCRIPTION if keyword in node]
        min_items = node.get("minItems")
        if isinstance(min_items, int) and min_items > 1:
            notes.append(f"minItems={node.pop('minItems')!r}")
        if notes:
            described = str(node.get("description", ""))
            node["description"] = f"{described} Constraints: {', '.join(notes)}".strip()
        if _is_object(node):
            _reject_free_keys(node)
            node["additionalProperties"] = False
        for child in _children(node):
            walk(child)

    walk(out)
    return out
