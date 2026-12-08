"""A small JSON Schema (draft 2020-12) checker for the vendored Waypoint contract.

Only the keywords the contract uses are supported. Any other keyword fails the
check, so a later contract change cannot be silently ignored here.
"""
import json
from pathlib import Path
import re

CONTRACT = Path(__file__).resolve().parents[1] / "contract" / "waypoint-v1"
SCHEMAS = ("feature-owner-map.schema.json", "feature-plan-proposals.schema.json",
           "waypoint-suggestions.schema.json", "addon-checks.schema.json",
           "ah-prices.schema.json", "daily-snapshot.schema.json", "profession-cooldowns.schema.json",
           "profession-skills.schema.json", "raid-readiness.schema.json")
KEYWORDS = {
    "$schema", "$id", "$defs", "$ref", "title", "description", "type", "properties", "required",
    "additionalProperties", "items", "enum", "const", "minLength", "maxLength", "minItems", "maxItems",
    "minimum", "maximum", "pattern", "anyOf", "allOf", "oneOf", "not", "if", "then", "else", "uniqueItems",
}


def load_schemas():
    return {name: json.loads((CONTRACT / name).read_text(encoding="utf-8")) for name in SCHEMAS if (CONTRACT / name).exists()}


def walk_schema(schema, path="$"):
    """Fail on an unsupported keyword or on a pattern that is not anchored at both ends."""
    if isinstance(schema, list):
        for index, child in enumerate(schema):
            walk_schema(child, f"{path}[{index}]")
        return
    if not isinstance(schema, dict):
        return
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise AssertionError(f"{path} unknown keywords {unknown}")
    if "pattern" in schema:
        # fullmatch below is only equivalent to JSON Schema's search because every pattern is ^...$.
        if not (schema["pattern"].startswith("^") and schema["pattern"].endswith("$")):
            raise AssertionError(f"{path} pattern is not anchored")
        re.compile(schema["pattern"])
    for key in ("properties", "$defs"):
        for name, child in schema.get(key, {}).items():
            walk_schema(child, f"{path}.{key}.{name}")
    for key in ("items", "not", "if", "then", "else", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            walk_schema(schema[key], f"{path}/{key}")
    for key in ("anyOf", "allOf", "oneOf"):
        walk_schema(schema.get(key, []), f"{path}/{key}")


def type_ok(instance, name):
    return {
        "object": lambda: isinstance(instance, dict),
        "array": lambda: isinstance(instance, list),
        "string": lambda: isinstance(instance, str),
        "boolean": lambda: isinstance(instance, bool),
        # JSON Schema 2020-12: any number with a zero fractional part is an integer, so 5.0 counts.
        "integer": lambda: not isinstance(instance, bool) and (isinstance(instance, int)
                                                                or (isinstance(instance, float) and instance.is_integer())),
        "number": lambda: isinstance(instance, (int, float)) and not isinstance(instance, bool),
        "null": lambda: instance is None,
    }[name]()


def deref(schema, root):
    while isinstance(schema, dict) and "$ref" in schema:
        if not schema["$ref"].startswith("#/"):
            raise AssertionError(schema["$ref"])
        node = root
        for part in schema["$ref"][2:].split("/"):
            node = node[part]
        schema = node
    return schema


def passes(instance, schema, root, path):
    try:
        assert_schema(instance, schema, root, path)
    except AssertionError:
        return False
    return True


def canonical(value):  # const, enum, uniqueItems: 2020-12 compares numbers by value, so 1.0 equals 1
    plain = lambda v: int(v) if isinstance(v, float) and v.is_integer() else {k: plain(c) for k, c in v.items()} \
        if isinstance(v, dict) else [plain(c) for c in v] if isinstance(v, list) else v
    return json.dumps(plain(value), sort_keys=True)


def assert_schema(instance, schema, root=None, path="$"):
    if root is None:
        root = schema
    schema = deref(schema, root)
    if schema is True or schema == {}:
        return
    if schema is False:
        raise AssertionError(f"{path} is not allowed")
    if "anyOf" in schema and not any(passes(instance, option, root, path) for option in schema["anyOf"]):
        raise AssertionError(f"{path} anyOf")
    if "oneOf" in schema and sum(passes(instance, option, root, path) for option in schema["oneOf"]) != 1:
        raise AssertionError(f"{path} oneOf")
    for option in schema.get("allOf", []):
        assert_schema(instance, option, root, path)
    if "not" in schema and passes(instance, schema["not"], root, path):
        raise AssertionError(f"{path} not")
    if "if" in schema:
        branch = schema.get("then") if passes(instance, schema["if"], root, path) else schema.get("else")
        if branch is not None:
            assert_schema(instance, branch, root, path)
    if "const" in schema and canonical(instance) != canonical(schema["const"]):
        raise AssertionError(f"{path} const {instance!r}")
    if "enum" in schema and canonical(instance) not in {canonical(item) for item in schema["enum"]}:
        raise AssertionError(f"{path} enum {instance!r}")
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(type_ok(instance, name) for name in types):
            raise AssertionError(f"{path} type {instance!r}")
    if isinstance(instance, str):
        if len(instance) < schema.get("minLength", 0) or len(instance) > schema.get("maxLength", 10**9):
            raise AssertionError(f"{path} length")
        # Anchored match. Python's search would let "$" match before a trailing newline.
        if "pattern" in schema and re.fullmatch(schema["pattern"].removeprefix("^").removesuffix("$"), instance) is None:
            raise AssertionError(f"{path} pattern {instance!r}")
    if isinstance(instance, list):
        if len(instance) < schema.get("minItems", 0) or len(instance) > schema.get("maxItems", 10**9):
            raise AssertionError(f"{path} items")
        if schema.get("uniqueItems") and len({canonical(item) for item in instance}) != len(instance):
            raise AssertionError(f"{path} uniqueItems")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(instance):
                assert_schema(item, schema["items"], root, f"{path}[{index}]")
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                raise AssertionError(f"{path} missing {key}")
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, item in instance.items():
            if key in properties:
                assert_schema(item, properties[key], root, f"{path}.{key}")
            elif additional is False:
                raise AssertionError(f"{path} extra {key}")
            elif isinstance(additional, dict):
                assert_schema(item, additional, root, f"{path}.{key}")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            raise AssertionError(f"{path} minimum")
        if "maximum" in schema and instance > schema["maximum"]:
            raise AssertionError(f"{path} maximum")
