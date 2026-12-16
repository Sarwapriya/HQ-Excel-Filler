"""Turn model text into normalized structures. Anything off-format is rejected."""
import json
import math

from .errors import InvalidResponseError

AGGREGATES = {"SUM", "AVG", "MIN", "MAX", "COUNT", "COUNT_DISTINCT"}
OPERATORS = {"+", "-", "*", "/"}
MAX_DEPTH = 12


def _bad(what: str) -> InvalidResponseError:
    return InvalidResponseError(f"The AI response was not usable: {what}.")


def extract_json(text: str) -> dict:
    """Parse the first JSON object in the text, tolerating code fences and prose."""
    if not isinstance(text, str) or not text.strip():
        raise _bad("it was empty")
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            return decoder.raw_decode(text, start)[0]
        except ValueError:
            start = text.find("{", start + 1)
        except RecursionError:
            break
    raise _bad("no valid JSON object was found")


def _list(data: dict, key: str) -> list[dict]:
    items = data.get(key)
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise _bad(f"'{key}' is missing or is not a list of objects")
    return items


def _str(data: dict, key: str, required: bool = False) -> str:
    value = data.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if required:
        raise _bad(f"'{key}' is missing")
    return ""


def _confidence(value) -> float:
    """Unreadable confidence counts as none, so the field is flagged for review."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        return 0.0
    return float(value)


def _column(data) -> dict:
    if not isinstance(data, dict):
        raise _bad("a column reference is malformed")
    return {"table": _str(data, "table", True), "column": _str(data, "column", True)}


def _expression(data, depth: int = 0) -> dict:
    if not isinstance(data, dict) or depth > MAX_DEPTH:
        raise _bad("an expression is malformed")
    kind = data.get("kind")
    if kind == "column":
        return {"kind": kind, **_column(data)}
    if kind == "aggregate":
        function = _str(data, "function", True).upper()
        if function not in AGGREGATES:
            raise _bad("an aggregate function is not supported")
        return {"kind": kind, "function": function, "argument": _expression(data.get("argument"), depth + 1)}
    if kind == "calc":
        op = _str(data, "op", True)
        if op not in OPERATORS:
            raise _bad("a calculation operator is not supported")
        return {"kind": kind, "op": op,
                "left": _expression(data.get("left"), depth + 1),
                "right": _expression(data.get("right"), depth + 1)}
    if kind == "literal":
        value = data.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise _bad("a literal is malformed")
        if isinstance(value, float) and not math.isfinite(value):
            raise _bad("a literal is not a finite number")
        return {"kind": kind, "value": value}
    raise _bad("an expression kind is not supported")


def parse_mapping(data: dict) -> dict:
    joins = []
    for j in _list(data, "joins") if data.get("joins") is not None else []:
        kind = (_str(j, "type") or "LEFT").upper()
        if kind not in ("LEFT", "INNER"):
            raise _bad("a join type is not supported")
        on = [{"left": _column(c.get("left")), "right": _column(c.get("right"))} for c in _list(j, "on")]
        if not on:
            raise _bad("a join has no condition")
        joins.append({"type": kind, "table": _str(j, "table", True), "on": on, "reason": _str(j, "reason")})
    fields = []
    for f in _list(data, "fields"):
        expression = f.get("expression")
        fields.append({
            "cell": _str(f, "cell", True).upper(),
            "expression": None if expression is None else _expression(expression),
            "confidence": _confidence(f.get("confidence")),
            "explanation": _str(f, "explanation"),
        })
    return {"base_table": _str(data, "base_table"), "joins": joins, "fields": fields}


def parse_template_analysis(data: dict) -> dict:
    return {"fields": [{
        "cell": _str(f, "cell", True).upper(), "meaning": _str(f, "meaning"),
        "expected_type": _str(f, "expected_type") or "unknown",
    } for f in _list(data, "fields")]}


def parse_schema_analysis(data: dict) -> dict:
    keys = ("from_table", "from_column", "to_table", "to_column")
    return {
        "tables": [{"table": _str(t, "table", True), "purpose": _str(t, "purpose")}
                   for t in _list(data, "tables")],
        "relationships": [{**{k: _str(r, k, True) for k in keys}, "reason": _str(r, "reason")}
                          for r in _list(data, "relationships")],
    }


def parse_explanation(data: dict) -> dict:
    return {"summary": _str(data, "summary", True),
            "fields": [{"cell": _str(f, "cell", True).upper(), "explanation": _str(f, "explanation")}
                       for f in _list(data, "fields")]}
