"""Read SQL Server metadata (tables, columns, keys) through a DB-API connection."""
from dataclasses import dataclass, field

COLUMNS_SQL = """
SELECT s.name, o.name, c.name, COALESCE(bt.name, t.name)
FROM sys.columns c
JOIN sys.objects o ON o.object_id = c.object_id AND o.type IN ('U', 'V') AND o.is_ms_shipped = 0
JOIN sys.schemas s ON s.schema_id = o.schema_id
JOIN sys.types t ON t.user_type_id = c.user_type_id
LEFT JOIN sys.types bt ON bt.user_type_id = c.system_type_id
ORDER BY s.name, o.name, c.column_id"""

UNIQUE_SQL = """
SELECT s.name, o.name, i.index_id, c.name
FROM sys.indexes i
JOIN sys.objects o ON o.object_id = i.object_id AND o.type = 'U' AND o.is_ms_shipped = 0
JOIN sys.schemas s ON s.schema_id = o.schema_id
JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
    AND ic.is_included_column = 0
JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE i.is_unique = 1 AND i.has_filter = 0 AND i.is_disabled = 0"""

FOREIGN_SQL = """
SELECT ps.name, po.name, pc.name, rs.name, ro.name, rc.name
FROM sys.foreign_key_columns k
JOIN sys.objects po ON po.object_id = k.parent_object_id
JOIN sys.schemas ps ON ps.schema_id = po.schema_id
JOIN sys.columns pc ON pc.object_id = k.parent_object_id AND pc.column_id = k.parent_column_id
JOIN sys.objects ro ON ro.object_id = k.referenced_object_id
JOIN sys.schemas rs ON rs.schema_id = ro.schema_id
JOIN sys.columns rc ON rc.object_id = k.referenced_object_id AND rc.column_id = k.referenced_column_id"""


@dataclass
class Table:
    schema: str
    name: str
    columns: dict[str, str] = field(default_factory=dict)      # column -> SQL type
    unique_keys: list[set[str]] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass
class DatabaseSchema:
    tables: dict[str, Table] = field(default_factory=dict)
    # (from table, from column, to table, to column)
    foreign_keys: list[tuple[str, str, str, str]] = field(default_factory=list)

    def to_prompt(self) -> dict:
        return {
            "tables": [{"table": t.key, "columns": t.columns} for t in self.tables.values()],
            "foreign_keys": [dict(zip(("from_table", "from_column", "to_table", "to_column"), fk))
                             for fk in self.foreign_keys],
        }


def load_schema(connection, only: set[str] | None = None) -> DatabaseSchema:
    """`only` limits the result to the given 'schema.table' names, for large databases."""
    cursor = connection.cursor()
    db = DatabaseSchema()
    for schema, table, column, sql_type in cursor.execute(COLUMNS_SQL).fetchall():
        key = f"{schema}.{table}"
        if only is None or key in only:
            db.tables.setdefault(key, Table(schema, table)).columns[column] = sql_type
    unique: dict[tuple[str, int], set[str]] = {}
    for schema, table, index_id, column in cursor.execute(UNIQUE_SQL).fetchall():
        unique.setdefault((f"{schema}.{table}", index_id), set()).add(column)
    for (key, _), columns in unique.items():
        if key in db.tables:
            db.tables[key].unique_keys.append(columns)
    for ps, pt, pc, rs, rt, rc in cursor.execute(FOREIGN_SQL).fetchall():
        fk = (f"{ps}.{pt}", pc, f"{rs}.{rt}", rc)
        if fk[0] in db.tables and fk[2] in db.tables:
            db.foreign_keys.append(fk)
    return db
