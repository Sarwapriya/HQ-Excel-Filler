"""Ask a provider for a mapping, check it against real metadata, then build the SQL.

The AI only proposes structured mappings. All SQL text is produced here, from
identifiers looked up in SQL Server metadata. Nothing here executes SQL.
"""
from dataclasses import dataclass, field
from decimal import Decimal

from .base_provider import BaseProvider
from .schema_analyzer import DatabaseSchema, Table

LOW_CONFIDENCE = 0.6
NUMERIC = {"tinyint", "smallint", "int", "bigint", "decimal", "numeric", "float", "real", "money", "smallmoney"}
TEXT = {"char", "varchar", "nchar", "nvarchar"}


@dataclass
class MappingResult:
    mapping: dict
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)   # headers with no mapping
    sql: str | None = None                             # None when there are errors


class MappingEngine:
    def __init__(self, provider: BaseProvider):
        self.provider = provider

    def generate(self, template: dict, schema: DatabaseSchema) -> MappingResult:
        mapping = self.provider.generate_field_mapping(template, schema.to_prompt())
        return build_result(mapping, template, schema)

    def explain(self, result: MappingResult) -> dict:
        return self.provider.explain_mapping(result.mapping)


class _Invalid(Exception):
    pass


def build_result(mapping: dict, template: dict, schema: DatabaseSchema) -> MappingResult:
    """Validate a mapping. Also call this again after a user edits one."""
    headers = {h["cell"].upper(): h["header"] for h in template["headers"]}
    result = MappingResult({**mapping})
    proposed: dict[str, dict] = {}
    for f in mapping["fields"]:
        if f["cell"] not in headers:
            result.warnings.append(f"Ignored a mapping for {f['cell']}, which is not a template header.")
        elif f["cell"] in proposed:
            result.errors.append(f"{headers[f['cell']]} ({f['cell']}) was mapped more than once.")
        else:
            proposed[f["cell"]] = f

    # Every header appears exactly once, in template order.
    fields = []
    for cell, header in headers.items():
        f = proposed.get(cell) or {"cell": cell, "expression": None, "confidence": 0.0,
                                   "explanation": "The AI returned no mapping for this header."}
        fields.append({**f, "header": header})
        if f["expression"] is None:
            result.missing.append(header)
        elif f["confidence"] < LOW_CONFIDENCE:
            result.warnings.append(f"{header} ({cell}): low confidence ({f['confidence']:.0%}); please review.")
    result.mapping["fields"] = fields

    if all(f["expression"] is None for f in fields):
        result.errors.append("No header could be mapped, so no query was generated.")
        return result
    sql = _SqlBuilder(schema, result).build()
    if not result.errors:
        result.sql = sql
    return result


def _quote(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


class _SqlBuilder:
    def __init__(self, schema: DatabaseSchema, result: MappingResult):
        self.schema = schema
        self.result = result
        self.used: dict[str, Table] = {}
        self.fan_out: list[str] = []

    # -- lookups: only names that exist in the metadata get past these

    def _table(self, key: str) -> Table:
        if key in self.schema.tables:
            return self.schema.tables[key]
        matches = [t for k, t in self.schema.tables.items() if k.lower() == key.lower()]
        if len(matches) != 1:
            raise _Invalid(f"table '{key}' does not exist")
        return matches[0]

    def _column(self, ref: dict) -> tuple[Table, str]:
        table = self._table(ref["table"])
        if table.key not in self.used:
            raise _Invalid(f"table '{table.key}' is used but not joined")
        name = ref["column"]
        if name not in table.columns:
            matches = [c for c in table.columns if c.lower() == name.lower()]
            if len(matches) != 1:
                raise _Invalid(f"column '{name}' does not exist in {table.key}")
            name = matches[0]
        return table, name

    @staticmethod
    def _sql_table(t: Table) -> str:
        return f"{_quote(t.schema)}.{_quote(t.name)}"

    def _sql_column(self, t: Table, column: str) -> str:
        return f"{self._sql_table(t)}.{_quote(column)}"

    # -- expressions: return (sql, type), where type is number/text/other

    def _expr(self, x: dict, in_aggregate: bool = False) -> tuple[str, str]:
        kind = x["kind"]
        if kind == "column":
            table, column = self._column(x)
            sql_type = table.columns[column].lower()
            family = "number" if sql_type in NUMERIC else "text" if sql_type in TEXT else "other"
            return self._sql_column(table, column), family
        if kind == "literal":
            value = x["value"]
            if isinstance(value, str):
                return "N'" + value.replace("'", "''") + "'", "text"
            return format(Decimal(str(value)), "f"), "number"
        if kind == "aggregate":
            if in_aggregate:
                raise _Invalid("an aggregate cannot contain another aggregate")
            sql, family = self._expr(x["argument"], True)
            function = x["function"]
            if function in ("SUM", "AVG") and family != "number":
                raise _Invalid(f"{function} needs a numeric value")
            if function == "COUNT_DISTINCT":
                return f"COUNT(DISTINCT {sql})", "number"
            if function == "AVG":  # AVG of an integer column would truncate
                return f"AVG(1.0 * {sql})", "number"
            return f"{function}({sql})", "number" if function == "COUNT" else family
        left, left_type = self._expr(x["left"], in_aggregate)
        right, right_type = self._expr(x["right"], in_aggregate)
        op = x["op"]
        if left_type == right_type == "number":
            if op == "/":  # avoid integer truncation and divide-by-zero
                return f"(1.0 * {left} / NULLIF({right}, 0))", "number"
            return f"({left} {op} {right})", "number"
        if op == "+" and left_type == right_type == "text":
            return f"({left} + {right})", "text"
        raise _Invalid(f"'{op}' cannot combine these column types")

    # -- statement

    def _join(self, j: dict) -> str:
        table = self._table(j["table"])
        if table.key in self.used:
            raise _Invalid(f"table '{table.key}' is joined more than once")
        self.used[table.key] = table
        conditions, joined_columns, pairs = [], set(), []
        for c in j["on"]:
            a, b = self._column(c["left"]), self._column(c["right"])
            if (a[0] is table) == (b[0] is table):
                raise _Invalid(f"the join to '{table.key}' does not link it to an earlier table")
            joined_columns.add(a[1] if a[0] is table else b[1])
            pairs.append(frozenset([(a[0].key, a[1]), (b[0].key, b[1])]))
            conditions.append(f"{self._sql_column(*a)} = {self._sql_column(*b)}")
        known = {frozenset([(t1, c1), (t2, c2)]) for t1, c1, t2, c2 in self.schema.foreign_keys}
        if any(p not in known for p in pairs):
            self.result.warnings.append(f"The join to {table.key} is not backed by a foreign key; please review.")
        if not any(key <= joined_columns for key in table.unique_keys):
            self.fan_out.append(table.key)
        return f"{j['type']} JOIN {self._sql_table(table)} ON " + " AND ".join(conditions)

    def build(self) -> str | None:
        mapping, errors = self.result.mapping, self.result.errors
        try:
            base = self._table(mapping["base_table"])
            self.used[base.key] = base
            joins = [self._join(j) for j in mapping["joins"]]
        except _Invalid as ex:
            errors.append(f"Tables and joins: {ex}.")
            return None

        select, group, has_aggregate = [], [], False
        for f in mapping["fields"]:
            alias = _quote(f["cell"])  # the cell is unique even when headers repeat
            x = f["expression"]
            if x is None:
                select.append(f"NULL AS {alias}")
                continue
            try:
                select.append(f"{self._expr(x)[0]} AS {alias}")
                has_aggregate = has_aggregate or _has_aggregate(x)
                group += [self._expr(c)[0] for c in _bare_columns(x)]
            except _Invalid as ex:
                errors.append(f"{f['header']} ({f['cell']}): {ex}.")
        if errors:
            return None
        if self.fan_out:
            effect = "totals may be double-counted" if has_aggregate else "rows may repeat"
            self.result.warnings.append(
                f"Joining {', '.join(self.fan_out)} can match several rows, so {effect}; please review.")
        lines = ["SELECT " + ",\n       ".join(select), f"FROM {self._sql_table(base)}", *joins]
        if has_aggregate and group:
            lines.append("GROUP BY " + ", ".join(dict.fromkeys(group)))
        return "\n".join(lines) + ";"


def _has_aggregate(x: dict) -> bool:
    return x["kind"] == "aggregate" or any(_has_aggregate(x[k]) for k in ("left", "right") if k in x)


def _bare_columns(x: dict) -> list[dict]:
    """Columns outside any aggregate: these are what GROUP BY needs."""
    if x["kind"] == "column":
        return [x]
    if x["kind"] == "calc":
        return _bare_columns(x["left"]) + _bare_columns(x["right"])
    return []
