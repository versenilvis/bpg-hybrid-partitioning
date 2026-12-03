import re
from functools import lru_cache
import json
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
    def build_transaction_list(self, max_transactions: int | None = None) -> list[dict]:
        """Lấy các lần truy cập có đủ khóa chính từ log TPC-C mới nhất."""
        if max_transactions is not None and max_transactions < 1:
            raise ValueError("max_transactions phải là số nguyên dương")
        log = latest_log()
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
                return [(table, attrs, [row.expressions[i].sql(dialect="postgres") for i in positions])
                        for row in values.expressions if len(row.expressions) == len(attrs)]

            filters, _ = filters_for(sql)
            if not filters:
                return []
            equalities = {col: raw for col, op, raw in filters[table] if op == "="}
            if not set(keys).issubset(equalities):
                return []
            expressions = statement.expressions # type: ignore
            if isinstance(statement, exp.Delete) or any(expr.is_star for expr in expressions):
                attrs = sorted(schema[table])
            else:
                attrs = sorted({col.name.lower() for expr in expressions for col in expr.find_all(exp.Column)})
            return [(table, attrs or keys, [equalities[key] for key in keys])]

        active = {}
        transactions = []
        for pid, sql, params in read_session_executions(log):
            if re.match(r"(?:BEGIN|START\s+TRANSACTION)\b", sql, re.I):
                active.setdefault(pid, [])
                continue
            end = re.fullmatch(r"(COMMIT|END|ROLLBACK|ABORT)(?:\s+(?:WORK|TRANSACTION))?"
                               r"(?:\s+AND\s+(NO\s+)?CHAIN)?\s*;?", sql, re.I)
            if end:
                ops = active.pop(pid, [])
                if ops and end[1].upper() in ("COMMIT", "END"):
                    transactions.append({"ops": ops})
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
                continue
            ops = []
            for table, attrs, raw_keys in patterns:
                # Các khóa chính trong DDL của TPC-C đều là số nguyên.
                values = [params.get(raw[1:], "") if raw.startswith("$") else raw for raw in raw_keys]
                if all(re.fullmatch(r"'?[+-]?\d+'?", value) for value in values):
                    key = [int(value.strip("'")) for value in values]
                    ops.append({"table": table, "tuple_id": key[0] if len(key) == 1 else key, "attrs": attrs})
            if pid in active:
                active[pid].extend(ops)
            elif ops:
                transactions.append({"ops": ops})
                if len(transactions) == max_transactions:
                    break
        return transactions
    
    def get_partitionscheme(self, transactions: list[dict]) -> PartitionScheme:
        """Dựng scheme ban đầu từ các giao dịch có ops ở mức dòng và cột."""
        return CreatePartitionScheme(transactions).run()

    def hybrid_partitioning(self, partition_scheme: PartitionScheme, site_num: int = 2, workload_factor: float = 0.2) -> PartitionScheme:
        print(f"Bắt đầu hybrid_partitioning với {site_num} site...", flush=True)
        result = Partitioning(partition_scheme, site_num=site_num, workload_factor=workload_factor).run()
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


if __name__ == "__main__":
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
