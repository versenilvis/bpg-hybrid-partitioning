"""Đánh giá các tổ hợp điều kiện lọc theo từng bảng TPC-C trên ảnh chụp dữ liệu PostgreSQL cuối lượt chạy."""

import argparse
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess

from sqlglot import exp, parse

try:
    from .parser import read_executions
    from .sqlgot import _parse_query
except ImportError:
    from parser import read_executions
    from sqlgot import _parse_query


import os


def tpcc_schema():
    candidates = [
        Path(os.environ["TPCC_DDL_PATH"]) if os.environ.get("TPCC_DDL_PATH") else None,
        Path("/opt/benchbase/ddl-postgres.sql"),
        Path(__file__).resolve().parents[1] / "benchbase-tpcc/src/main/resources/benchmarks/tpcc/ddl-postgres.sql",
    ]
    ddl = next((p for p in candidates if p is not None and p.is_file()), None)
    if ddl is None:
        raise FileNotFoundError("Cannot find BenchBase tpcc ddl-postgres.sql")
    return {
        node.this.this.name: {c.name for c in node.this.expressions if isinstance(c, exp.ColumnDef)}
        for node in parse(ddl.read_text(), read="postgres")
        if isinstance(node, exp.Create) and isinstance(node.this, exp.Schema)
    }


def conjuncts(node):
    if isinstance(node, exp.Paren):
        yield from conjuncts(node.this)
    elif isinstance(node, exp.And):
        yield from conjuncts(node.this)
        yield from conjuncts(node.expression)
    else:
        yield node


def query_template_parser(schema):
    """Tạo hàm parse và cache template điều kiện lọc cho từng câu SQL"""
    @lru_cache(None)
    def template(sql):
        statement, = _parse_query(sql)
        tables = list(statement.find_all(exp.Table))# type: ignore
        if not any(t.name.lower() in schema and t.db in ("", "public") for t in tables):
            return None, None
        if (statement.find(exp.Subquery, exp.CTE) is not None# type: ignore
                or any(t.db not in ("", "public") or t.name.lower() not in schema for t in tables)
                or len({t.name.lower() for t in tables}) != len(tables)):
            return None, "nested or mixed-scope query"
        aliases = {t.alias_or_name.lower(): t.name.lower() for t in tables}
        atoms = {table: [] for table in aliases.values()}
        def owner(column):
            matches = [table for alias, table in aliases.items()
                       if (not column.table or column.table.lower() == alias)
                       and column.name.lower() in schema[table]]
            return matches[0] if len(matches) == 1 else None

        where = statement.args.get("where")# type: ignore
        conditions = [where.this] if where else []# type: ignore
        for join in statement.find_all(exp.Join): # type: ignore
            if join.side or join.args.get("using"):
                return None, "non-inner join"
            if join.args.get("on") is not None:
                conditions.append(join.args["on"])
        for node in (part for condition in conditions for part in conjuncts(condition)):
            if not isinstance(node, (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)):
                return None, "unsupported filter"
            col, value = node.this, node.expression
            table = owner(col) if isinstance(col, exp.Column) else None
            if table is None:
                return None, "unsupported column"
            # Khóa nối trong liên kết hai bảng. Khi phân mảnh mỗi bảng, chỉ xét các bộ lọc của bảng đó.
            if isinstance(value, exp.Column) and owner(value) not in (None, table):
                continue
            if not isinstance(value, (exp.Parameter, exp.Literal, exp.Neg)):
                return None, "non-literal comparison"
            raw = value.sql(dialect="postgres")
            if not re.fullmatch(r"\$\d+|[+-]?\d+(?:\.\d+)?|'(?:[^']|'')*'", raw, re.S):
                return None, "unsupported value"
            op = {exp.EQ: "=", exp.NEQ: "<>", exp.LT: "<", exp.LTE: "<=",
                  exp.GT: ">", exp.GTE: ">="}[type(node)]
            atoms[table].append((col.name.lower(), op, raw))
        return atoms, None

    return template


def bound_predicates(atoms, params):
    """Thay thế tham số $1, $2... bằng giá trị thật và giữ thứ tự không trùng"""
    bound = []
    for column, op, raw in atoms:
        if raw.startswith("$"):
            raw = params[raw[1:]]
        bound.append(f"{column} {op} {raw}")
    return tuple(dict.fromkeys(bound))


def collect(log):
    schema = tpcc_schema()
    groups = {table: {} for table in schema}
    skipped = Counter()
    template = query_template_parser(schema)

    for sql, params in read_executions(log):
        if not re.match(r"(SELECT|UPDATE|DELETE)\b", sql, re.I):
            continue
        filters, reason = template(sql)
        if filters is None:
            if reason:
                skipped[reason] += 1
            continue
        for table, atoms in filters.items():
            try:
                predicates = bound_predicates(atoms, params)
            except KeyError:
                skipped["missing parameters"] += 1
                continue
            templates = groups[table].setdefault(predicates, Counter())
            templates[sql] += 1
    return groups, skipped


def capture(log, psql):
    groups, skipped = collect(log)
    tables = {}
    for table, queries in groups.items():
        terms = list(dict.fromkeys(term for query in queries for term in query))
        indices = {term: i for i, term in enumerate(terms)}
        flags = [f"CASE WHEN ({term}) THEN {i} END" for i, term in enumerate(terms)]
        signature = "array_remove(ARRAY[" + ", ".join(flags) + "]::int[], NULL)"
        sql = f"SELECT DISTINCT to_json({signature})::text FROM public.{table}"
        result = subprocess.run([*psql, "-XAtq", "-v", "ON_ERROR_STOP=1"],
                                input=sql + ";\n", text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError(result.stderr)
        tables[table] = {
            "terms": terms,
            "queries": [{"predicates": [indices[t] for t in query], "templates": templates}
                        for query, templates in queries.items()],
            "signatures": [json.loads(line) for line in result.stdout.splitlines()],
        }
    target = log.with_name("workload.json")
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"tables": tables, "skipped": dict(skipped)}))
    temporary.replace(target)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("log", type=Path)
    cli.add_argument("psql", nargs=argparse.REMAINDER)
    args = cli.parse_args()
    capture(args.log, args.psql)
