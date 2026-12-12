import re
import argparse
from contextlib import closing
from functools import lru_cache
import json
from collections.abc import Callable
from sqlglot import exp
from sqlglot.errors import SqlglotError

if __name__ == "__main__" and not __package__:
    # Khi chạy trực tiếp file, đặt package như khi chạy python -m src.newsql.run_partitioning.
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "src.newsql"

from ..min_term.parser import latest_log, read_session_executions
from ..min_term.sqlgot import _parse_query
from ..min_term.workload import query_template_parser, tpcc_schema
from .partition_scheme import CreatePartitionScheme, PartitionScheme
from .partitioning import Partitioning

class PartitioningPipeline:
    """
    Tóm lại luồng chạy của bài báo hybrid partitioning:
        1. Xây dựng danh sách giao dịch.
        2. Tạo partition scheme từ danh sách giao dịch.
        3. Chạy algo 2 3 4 ra được partition scheme mới.
        4. Từ partition scheme mới, tạo ra ánh xạ cho csdl.
    """
    def build_transaction_list(
        self, max_transactions: int | None = None, *, log_path=None, track_coverage: bool = False,
        customer_ids_by_last: Callable[[int, int, str], list[int]] | None = None,
    ) -> list[dict]:
        """Lấy các lần truy cập có đủ khóa chính từ log TPC-C mới nhất."""
        if max_transactions is not None and max_transactions < 1:
            raise ValueError("max_transactions phải là số nguyên dương")
        log = log_path if log_path is not None else latest_log()
        schema = tpcc_schema()
        ddl = log.with_name("schema.sql").read_text(encoding="utf-8")
        primary_keys = {
            table.lower(): [column.strip().lower() for column in columns.split(",")]
            for table, columns in re.findall(
                r"ALTER TABLE (?:ONLY )?public\.(\w+)\s+ADD CONSTRAINT \w+ PRIMARY KEY\s*\(([^)]+)\)",
                ddl, re.I,
            )
        }
        if not primary_keys:
            raise ValueError("Không tìm thấy khóa chính TPC-C trong schema.sql")
        filters_for = query_template_parser(schema)

        @lru_cache(None)
        def templates(sql):
            """Mỗi mẫu gồm bảng, các cột truy cập và biểu thức khóa theo thứ tự DDL."""
            statement, = _parse_query(sql)
            tables = list(statement.find_all(exp.Table)) # type: ignore
            if len(tables) != 1 or tables[0].db not in ("", "public"):
                return []
            table = tables[0].name.lower()
            if table not in primary_keys:
                return []
            keys = primary_keys[table]
            if isinstance(statement, exp.Insert):
                target = statement.this # type: ignore
                values = statement.expression # type: ignore
                if not isinstance(target, exp.Schema) or not isinstance(values, exp.Values):
                    return []
                attrs = [col.name.lower() for col in target.expressions]
                if not set(keys).issubset(attrs):
                    return []
                positions = [attrs.index(key) for key in keys]
                return [(table, attrs, [row.expressions[i].sql(dialect="postgres") for i in positions], False)
                        for row in values.expressions if len(row.expressions) == len(attrs)]

            filters, _ = filters_for(sql)
            if not filters:
                return []
            equalities = {col: raw for col, op, raw in filters[table] if op == "="}
            expressions = statement.expressions # type: ignore
            if isinstance(statement, exp.Delete) or any(expr.is_star for expr in expressions):
                attrs = sorted(schema[table])
            else:
                attrs = sorted({col.name.lower() for expr in expressions for col in expr.find_all(exp.Column)})
            if not set(keys).issubset(equalities):
                # TPC-C never changes a customer's name or primary key.
                lookup_columns = ("c_w_id", "c_d_id", "c_last")
                if (customer_ids_by_last is not None and isinstance(statement, exp.Select)
                        and table == "customer" and keys == ["c_w_id", "c_d_id", "c_id"]
                        and set(equalities) == set(lookup_columns) and len(filters[table]) == 3
                        and not statement.args.get("limit") and not statement.args.get("offset")):
                    return [(table, attrs or keys, [equalities[col] for col in lookup_columns], True)]
                return []
            return [(table, attrs or keys, [equalities[key] for key in keys], False)]

        active = {}
        unmapped = {}
        transactions = []

        def record(ops, unresolved):
            if ops or (track_coverage and unresolved):
                tx = {"ops": ops}
                if track_coverage:
                    tx["complete"] = not unresolved
                    tx["unresolved"] = unresolved
                transactions.append(tx)

        for pid, sql, params in read_session_executions(log):
            if re.match(r"(?:BEGIN|START\s+TRANSACTION)\b", sql, re.I):
                active.setdefault(pid, [])
                continue
            end = re.fullmatch(r"(COMMIT|END|ROLLBACK|ABORT)(?:\s+(?:WORK|TRANSACTION))?"
                               r"(?:\s+AND\s+(NO\s+)?CHAIN)?\s*;?", sql, re.I)
            if end:
                ops = active.pop(pid, [])
                unresolved = unmapped.pop(pid, [])
                if end[1].upper() in ("COMMIT", "END"):
                    record(ops, unresolved)
                    if len(transactions) == max_transactions:
                        break
                if re.search(r"\bAND\s+CHAIN\b", sql, re.I):
                    active[pid] = []
                continue
            if not re.match(r"(SELECT|UPDATE|DELETE|INSERT)\b", sql, re.I):
                continue
            try:
                patterns = templates(sql)
            except SqlglotError:
                patterns = []
            ops = []
            resolved = 0
            for table, attrs, raw_keys, lookup_customer in patterns:
                # Các khóa chính trong DDL của TPC-C đều là số nguyên.
                values = [params.get(raw[1:], "") if raw.startswith("$") else raw for raw in raw_keys]
                if not lookup_customer and all(re.fullmatch(r"'?[+-]?\d+'?", value) for value in values):
                    key = [int(value.strip("'")) for value in values]
                    ops.append({"table": table, "tuple_id": key[0] if len(key) == 1 else key, "attrs": attrs})
                    resolved += 1
                elif (lookup_customer and customer_ids_by_last is not None
                      and all(re.fullmatch(r"'?\d+'?", value) for value in values[:2])
                      and re.fullmatch(r"'(?:[^']|'')*'", values[2])):
                    warehouse, district = (int(value.strip("'")) for value in values[:2])
                    last = values[2][1:-1].replace("''", "'")
                    ids = customer_ids_by_last(warehouse, district, last)
                    ops.extend({"table": table, "tuple_id": [warehouse, district, customer], "attrs": attrs}
                               for customer in ids)
                    resolved += bool(ids)
            unresolved = []
            if track_coverage and (not patterns or resolved != len(patterns)):
                table_match = re.search(r"\b(?:FROM|UPDATE|INTO)\s+(?:public\.)?([a-z_]\w*)", sql, re.I)
                if table_match and table_match[1].lower() in schema:
                    unresolved.append(f"{sql.split()[0].upper()} {table_match[1].lower()}")
                elif pid in active:
                    unresolved.append(sql.split()[0].upper())
            if pid in active:
                active[pid].extend(ops)
                if unresolved:
                    unmapped.setdefault(pid, []).extend(unresolved)
            else:
                record(ops, unresolved)
                if len(transactions) == max_transactions:
                    break
        return transactions
    
    def get_partitionscheme(self, transactions: list[dict]) -> PartitionScheme:
        """Dựng scheme ban đầu từ các giao dịch có ops ở mức dòng và cột."""
        return CreatePartitionScheme(transactions).run()

    def hybrid_partitioning(self, partition_scheme: PartitionScheme, site_num: int = 2, workload_factor: float = 0.2, use_bpg: bool = True) -> PartitionScheme:
        print(f"Bắt đầu hybrid_partitioning với {site_num} site...", flush=True)
        result = Partitioning(partition_scheme, site_num=site_num, workload_factor=workload_factor, use_bpg = use_bpg).run()
        print(f"Đã chạy xong hybrid_partitioning: {len(result.partitions)} phân vùng.", flush=True)
        return result

    def build_allocation_schema(self, result: PartitionScheme) -> dict[int, dict[str, list[dict]]]:
        """
        Nhóm các cột cần lưu theo site, bảng và khóa chính của dòng.
        Cấu trúc đầu ra:
            - site_id: ID của máy lưu trữ.
            - table: Tên bảng gốc.
            - tuple_id: Giá trị khóa chính của dòng (đơn hoặc kết hợp).
            - attrs: Danh sách thuộc tính được lưu tại site.

            VD:
            {
                "0": { # MÁY CỦA HOÀNG
                    "warehouse": [
                        {
                            "tuple_id": 2, 
                            "attrs": ["w_name", "w_ytd"]
                        }
                    ],
                    "customer": [
                        {
                            "tuple_id": [2, 10, 735],
                            "attrs": ["c_balance", "c_ytd_payment"]
                        }
                    ]
                },
                "1": { # MÁY CỦA CHƯƠNG
                    "customer": [
                        {
                            "tuple_id": [2, 10, 735], 
                            "attrs": ["c_first", "c_last"]
                        }
                    ]
                }
            }
        Lưu ý: Một dòng có thể được phân mảnh dọc và lưu tại nhiều site.
        """
        allocation = {}
        for site, vertices in sorted(result.partitions.items()):
            tables = {}
            for vertex in sorted(vertices):
                node = result.heat_graph.nodes[vertex]
                rows = tables.setdefault(node["table"], {})
                rows.setdefault(node["tuple_id"], set()).update(node["attrs"])
            allocation[site] = {
                table: [{"tuple_id": key, "attrs": sorted(attrs)} for key, attrs in rows.items()]
                for table, rows in tables.items()
            }
        return allocation

    def data_migration(
        self, allocation_schema: dict[int, dict[str, list[dict]]], *,
        dsn: str, fragment_schema: str = "hybrid_fragments",
    ):
        """Thực sự phân mảnh dữ liệu giữa hai máy. Phân bổ lại dữ liệu có trong heatgraph."""
        import psycopg2
        from psycopg2 import sql

        if set(allocation_schema) != {0, 1}:
            raise ValueError("Cần allocation đầy đủ cho site 0 và 1 (site rỗng dùng {}).")
        with closing(psycopg2.connect(dsn)) as connection, connection.cursor() as cur:
            # CockroachDB applies schema and placement changes before the data transaction.
            connection.autocommit = True
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(fragment_schema)))
            targets = {}
            for site in (0, 1):
                target = sql.Identifier(fragment_schema, f"site_{site + 1}")
                targets[site] = target
                cur.execute(sql.SQL("""
                    CREATE TABLE IF NOT EXISTS {} (
                        source_table STRING, tuple_key STRING, attrs JSONB NOT NULL,
                        PRIMARY KEY (source_table, tuple_key)
                    )
                """).format(target))
                cur.execute(sql.SQL("ALTER TABLE {} CONFIGURE ZONE USING "
                                    "num_replicas = 1, constraints = %s").format(target),
                            (f"[+site={site + 1}]",))

            connection.autocommit = False
            counts = {0: 0, 1: 0}
            missing = []
            assigned = {
                (site, table, json.dumps(row["tuple_id"] if isinstance(row["tuple_id"], (tuple, list))
                                         else [row["tuple_id"]])): set(row["attrs"])
                for site, tables in allocation_schema.items()
                for table, rows in tables.items() for row in rows
            }
            with connection:
                for site, tables in sorted(allocation_schema.items()):
                    target = targets[site]
                    for table, rows in tables.items():
                        source_table = table
                        if table == "oorder":
                            cur.execute("""
                                SELECT table_name FROM information_schema.tables
                                WHERE table_schema = 'public' AND table_name IN ('oorder', 'order')
                                ORDER BY (table_name = 'oorder') DESC LIMIT 1
                            """)
                            match = cur.fetchone()
                            if match is None:
                                raise ValueError('Thiếu bảng nguồn public.oorder hoặc public."order"')
                            source_table = match[0]
                        cur.execute("""
                            SELECT k.column_name
                            FROM information_schema.table_constraints AS t
                            JOIN information_schema.key_column_usage AS k
                              USING (constraint_catalog, constraint_schema, constraint_name,
                                     table_catalog, table_schema, table_name)
                            WHERE t.table_schema = 'public' AND t.table_name = %s
                              AND t.constraint_type = 'PRIMARY KEY'
                            ORDER BY k.ordinal_position
                        """, (source_table,))
                        keys = [name for name, in cur.fetchall()]
                        if not keys:
                            raise ValueError(f"Thiếu khóa chính cho bảng {table}")
                        predicate = sql.SQL(" AND ").join(
                            sql.SQL("{} = %s").format(sql.Identifier(key)) for key in keys)
                        for row in rows:
                            values = row["tuple_id"]
                            if not isinstance(values, (list, tuple)):
                                values = [values]
                            if len(values) != len(keys):
                                raise ValueError(f"Sai số cột khóa của {table}: {values}")
                            attrs = row["attrs"]
                            fields = sql.SQL(", ").join(
                                sql.SQL("{}, {}").format(sql.Literal(attr), sql.Identifier(attr))
                                for attr in attrs)
                            cur.execute(sql.SQL("""
                                INSERT INTO {} AS dest (source_table, tuple_key, attrs)
                                SELECT %s, %s, jsonb_build_object({}) FROM {} WHERE {}
                                ON CONFLICT (source_table, tuple_key) DO UPDATE
                                SET attrs = dest.attrs || excluded.attrs
                            """).format(target, fields, sql.Identifier("public", source_table), predicate),
                                        (table, json.dumps(values), *values))
                            if cur.rowcount != 1:
                                missing.append({"site": site, "table": table, "tuple_id": values})
                            else:
                                counts[site] += 1
                                key = json.dumps(values)
                                other = targets[1 - site]
                                remove = set(attrs) - assigned.get((1 - site, table, key), set())
                                for attr in sorted(remove):
                                    cur.execute(sql.SQL("""
                                        UPDATE {} SET attrs = attrs - %s::STRING
                                        WHERE source_table = %s AND tuple_key = %s AND attrs ? %s
                                    """).format(other), (attr, table, key, attr))
                                if remove:
                                    cur.execute(sql.SQL("""
                                        DELETE FROM {} WHERE source_table = %s AND tuple_key = %s
                                        AND attrs = '{{}}'::JSONB
                                    """).format(other), (table, key))
            return {"fragments": counts, "missing_source_rows": missing}
        



if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--migrate-dsn", help="CockroachDB DSN to apply the allocation to")
    args = cli.parse_args()
    pipeline = PartitioningPipeline()
    transactions = pipeline.build_transaction_list(max_transactions=3)
    print(f"Transactions:\n{json.dumps(transactions[:1], indent=2)}")
    partition_scheme = pipeline.get_partitionscheme(transactions)
    print(f"Partitions: {partition_scheme.partitions}")
    print(f"Heat graph: {partition_scheme.heat_graph}")

    result = pipeline.hybrid_partitioning(partition_scheme)
    print(f"Heat graph: {result.heat_graph}")

    print(f"Partition scheme: ")
    for key, value in result.partitions.items():
        print(f"{key}: {sorted(value)[:10]}")
    

    allocation = pipeline.build_allocation_schema(result)
    print(json.dumps(allocation, indent=2, ensure_ascii=False))
    if args.migrate_dsn:
        print(pipeline.data_migration(allocation, dsn=args.migrate_dsn))
