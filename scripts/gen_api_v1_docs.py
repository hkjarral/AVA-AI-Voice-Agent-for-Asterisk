"""Generate the public v1 Markdown reference using the pinned Admin backend environment."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def _type(schema):
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[1]
    if "anyOf" in schema:
        return " or ".join(_type(choice) for choice in schema["anyOf"])
    if "const" in schema:
        return str(schema["const"]).lower()
    if "enum" in schema:
        return ", ".join(map(str, schema["enum"]))
    kind = schema.get("type", "JSON")
    if kind == "array":
        return "array of " + _type(schema.get("items", {}))
    return schema.get("format", kind)


def _constraints(schema):
    # Optional query types keep their validation bounds inside the non-null branch.
    variants = schema.get("anyOf", [schema])
    limits = []
    for option in variants:
        for key, label in (("minimum", "min"), ("maximum", "max"), ("minLength", "min length"), ("maxLength", "max length")):
            if key in option:
                limits.append(f"{label} {option[key]}")
    if "default" in schema and schema["default"] is not None:
        limits.append(f"default {schema['default']}")
    return ", ".join(limits)


def render(schema):
    lines = [
        "# AVA read API v1", "",
        "API tokens share a budget across v1 and MCP of 120 tool calls per token and 1,200 across the installation per UTC minute. "
        "Limits may tighten within v1. Exhausting either budget returns HTTP 429 with a `Retry-After` delay in seconds. "
        "The private audit keeps at most 10,000 invocation outcomes with tool name, token ID and duration. "
        "Entries older than seven days are removed on use and hourly while Admin runs.", "",
        "Within v1, fields may be added. Existing fields retain their names and remain available.", "",
        "Send a session bearer or a scoped API token in the `Authorization: Bearer <token>` header. "
        "Read your account's API schema at `GET /api/v1/openapi.json`. Its routes and call-content fields reflect your grants.", "",
        "Call transcripts and filtering by caller number also require `calls.content`. "
        "Readers with only `calls.read` see masked phone numbers. Detail reads return `found: false` when a record is absent. "
        "For paged agents or revisions, pass the returned cursor to `after` or `before`, respectively.", "",
        "Call detail returns the latest 30 transcript messages by default. Pass `next_turn` as `turns_from` for the next page. "
        "A turn’s `at_ms` is its recorded message time relative to call start, or null when unavailable. "
        "An oversized turn includes a text prefix, `truncated: true` and the original redacted character count in `original_length`. "
        "The cursor advances past that turn.", "",
        "Scoped tokens and viewer sessions see the agent slug as its display name and can page through agents with public slugs. "
        "Routing fields and their filters use bounded public identifiers. Legacy labels containing private text are hidden. "
        "Revision details use numbered field labels and `{\"values_hidden\": true}` on both sides of each change. "
        "Revision targets containing hidden identifiers cannot be used to search for a match. "
        "Direct administrator sessions can read ordinary operator text. Stored credentials remain redacted.", "",
        "Regenerate this reference with the Admin backend Python environment by running `python scripts/gen_api_v1_docs.py`.", "",
        "## Endpoints", "",
        "| Method and path | Capability | Response | Description |", "| --- | --- | --- | --- |",
    ]
    params = []
    for path, methods in sorted(schema["paths"].items()):
        for method, op in sorted(methods.items()):
            response = op["responses"]["200"]["content"]["application/json"]["schema"]
            lines.append(f'| `{method.upper()} {path}` | `{op["x-capability"]}` | `{_type(response)}` | {op["summary"]} |')
            for param in op.get("parameters", []):
                shape = param["schema"]
                rules = ". ".join(filter(None, [_constraints(shape), param.get("description")]))
                params.append(f'| `{path}` | `{param["name"]}` | {param["in"]} | `{_type(shape)}` | {rules} |')
    lines.extend(["", "## Parameters", "", "| Path | Parameter | Location | Type | Limits and defaults |",
                  "| --- | --- | --- | --- | --- |", *params, "", "## Response models", ""])
    for name, model in sorted(schema["components"]["schemas"].items()):
        if name in ("HTTPValidationError", "ValidationError"):
            continue
        lines += [f"### {name}", ""]
        if "properties" not in model:
            lines.extend([f"`{_type(model)}`", ""])
            continue
        lines += ["| Field | Type | Required |", "| --- | --- | --- |"]
        for field, shape in sorted(model["properties"].items()):
            required = "Yes" if field in model.get("required", ()) else "No"
            lines.append(f'| `{field}` | `{_type(shape)}` | {required} |')
        lines.append("")
    return "\n".join(lines)


def current_schema():
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "admin_ui/backend"))
    from api.v1 import schema_for
    return schema_for(calls_read=True, calls_content=True, config_read=True)


if __name__ == "__main__":
    path = ROOT / "docs/api/v1.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(render(current_schema()), encoding="utf-8")
