"""Phát lại cùng giao dịch BenchBase trên hai cách chia và đếm node đọc/ghi."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
from xml.etree import ElementTree as ET

import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values
from sqlglot import exp, parse

from .place_initial_tpcc import TABLES


def captured_transactions(log):
    # Dùng thread JDBC để tách giao dịch khi có nhiều terminal.
    source = log.read_text()
    if source.startswith("<?xml"):
        log_rows = ((row.findtext("thread"), row.findtext("message", ""))
                    for row in ET.fromstring(source).findall("record"))
    else:
        message = r'FE=> SimpleQuery\(query=".*?"\)|<=BE CommandStatus\(COMMIT\)'
        log_rows = (("1", row[1]) for row in re.finditer(rf"^FINEST:[ \t]+({message})\s*$", source, re.M | re.S))
    transactions = []
    pending = {}
    committing = set()
    for thread, message in log_rows:
        message = message.strip()
        if message.startswith("<=BE CommandStatus(COMMIT)") and thread in committing:
            transactions.append(pending.pop(thread))
            committing.remove(thread)
            continue
        match = re.fullmatch(r'FE=> SimpleQuery\(query="(.*)"\)', message, re.S)
        if not match:
            continue
        statement = match[1].strip()
        upper = statement.upper().rstrip(";")
        if upper == "BEGIN":
            if thread in pending:
                raise ValueError(f"Gặp hai BEGIN liên tiếp ở terminal {thread}")
            pending[thread] = []
        elif upper == "ROLLBACK":
            pending.pop(thread, None)
            committing.discard(thread)
        elif upper == "COMMIT":
            if pending.get(thread):
                committing.add(thread)
        elif thread in pending:
            parsed = [node for node in parse(statement, read="postgres") if node is not None]
            for node in parsed:
                tables = list(node.find_all(exp.Table))
                if (not isinstance(node, (exp.Select, exp.Insert, exp.Update, exp.Delete))
                        or not tables or any(t.name.lower() not in TABLES or t.db not in ("", "public")
                                             or t.catalog for t in tables)):
                    raise ValueError(f"Câu SQL ngoài phạm vi TPC-C: {statement[:160]}")
            pending[thread].append(statement)
    if not transactions:
        raise ValueError("Không tìm thấy giao dịch commit trong log BenchBase")
    return transactions


RANGE_SITE = re.compile(r"\[n(\d+),s\d+,r\d+/\d+:/Table/(\d+)/(\d+)(?:/|\])")


def transaction_digest(cur, transaction, statement_digests=None):
    digest = hashlib.sha256()
    for statement in transaction:
        cur.execute(statement)
        if cur.description:
            rows = sorted(repr(row) for row in cur.fetchall())
            result = repr(rows).encode()
        else:
            result = str(cur.rowcount).encode()
        if statement_digests is not None:
            statement_digests.append(hashlib.sha256(result).hexdigest())
        digest.update(result)
        digest.update(b"\0")
    return digest.hexdigest()


def replay(dsn, transactions):
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        conn.autocommit = True
        cur.execute("SELECT current_database()")
        db, = cur.fetchone()
        if not db.startswith("tpcc_initial_tn1_"):
            raise ValueError("Chỉ phát lại trên bản sao TN1 có tên bắt đầu bằng tpcc_initial_tn1_")
        cur.execute("SELECT name::REGCLASS::OID FROM unnest(%s::STRING[]) AS t(name)",
                    ([f"public.{name}" for name in TABLES],))
        user_tables = {table for table, in cur}
        cur.execute("SELECT table_id, index_id FROM information_schema.crdb_indexes "
                    "WHERE index_type = 'primary' AND table_id IN %s", (tuple(user_tables),))
        primary_keys = set(cur.fetchall())
        if len(primary_keys) != len(user_tables):
            raise RuntimeError(f"Không xác định được chỉ mục chứa dữ liệu của {db}")
        for number, transaction in enumerate(transactions, 1):
            statement_digests = []
            cur.execute("SET tracing = on, kv")
            try:
                # Giữ nguyên ranh giới và thứ tự các câu SQL do BenchBase tạo.
                cur.execute("BEGIN")
                result = transaction_digest(cur, transaction, statement_digests)
                cur.execute("COMMIT")
            except psycopg2.Error as exc:
                cur.execute("ROLLBACK")
                raise RuntimeError(f"{db}, giao dịch {number}: {exc.diag.message_primary}") from exc
            finally:
                cur.execute("SET tracing = off")
            cur.execute("SELECT tag FROM [SHOW TRACE FOR SESSION] WHERE message LIKE 'evaluated %'")
            data_sites = set()
            index_sites = set()
            for tag, in cur:
                match = RANGE_SITE.search(tag or "")
                if match:
                    site, table, index = map(int, match.groups())
                    if table in user_tables:
                        index_sites.add(site)
                    if (table, index) in primary_keys:
                        data_sites.add(site)
            if not data_sites or not index_sites <= {1, 2}:
                raise RuntimeError(f"{db}, giao dịch {number}: không xác định được hai site từ dấu vết KV")
            yield {"data_sites": sorted(data_sites), "with_indexes": sorted(index_sites), "result": result,
                   "statement_results": statement_digests}
            if number % 20 == 0:
                print(f"{db}: đã phát lại {number}/{len(transactions)} giao dịch", flush=True)


def tuning_footprint(cur, statement, schema):
    """Chạy SQL gốc và ghi các dòng/cột cần dùng để dựng heat graph."""
    ops = []
    for node in parse(statement, read="postgres"):
        if node is None:
            continue
        tables = list(node.find_all(exp.Table))
        if isinstance(node, exp.Insert):
            table = tables[0].name.lower()
            # History không có khóa chính ổn định từ BenchBase. Giữ nó theo quy tắc site mặc định.
            if table == "history":
                cur.execute(node.sql(dialect="postgres"))
                continue
            keys = TABLES[table]
            cols = [col.name.lower() for col in node.this.expressions]
            node.set("returning", exp.Returning(expressions=[exp.column(pk) for pk in (*keys, "placement_site")]))
            cur.execute(node.sql(dialect="postgres"))
            ops.extend({"table": table, "tuple_id": key, "attrs": cols, "site": site}
                       for *key, site in cur.fetchall())
            continue
        if isinstance(node, exp.Select):
            query = node.copy()
            if node.args.get("group") or node.args.get("having") or node.args.get("distinct"):
                raise ValueError("Truy vấn nhóm dòng cần ánh xạ riêng trước khi tối ưu")
            query.set("locks", None)
        else:
            query = exp.select().from_(tables[0].copy())
            query.set("where", node.args.get("where"))
        if any(t.name.lower() == "history" for t in tables):
            raise ValueError("Phát hiện đọc hoặc sửa history chưa có khóa ổn định")
        columns = [schema[table.name.lower()] for table in tables]
        attrs = [set() for _ in tables]
        for col in node.find_all(exp.Column):
            if col.is_star:
                continue
            matches = [i for i, table in enumerate(tables) if col.name.lower() in columns[i]
                       and (not col.table or col.table.lower() == table.alias_or_name.lower())]
            if len(matches) != 1:
                raise ValueError(f"Không xác định được bảng của cột {col}")
            attrs[matches[0]].add(col.name.lower())
        if (isinstance(node, exp.Delete)
                or isinstance(node, exp.Select) and any(item.is_star for item in node.expressions)):
            attrs = columns
        key_lists = [TABLES[table.name.lower()] for table in tables]
        query.set("expressions", [exp.column(key, table=table.alias_or_name)
                                  for table, keys in zip(tables, key_lists) for key in (*keys, "placement_site")])
        cur.execute(query.sql(dialect="postgres"))
        for row in cur.fetchall():
            offset = 0
            for table, keys, selected in zip(tables, key_lists, attrs):
                end = offset + len(keys)
                ops.append({"table": table.name.lower(), "tuple_id": list(row[offset:end]), "site": row[end],
                            "attrs": sorted(selected or set(keys))})
                offset = end + 1
        cur.execute(node.sql(dialect="postgres"))
        if cur.description:
            cur.fetchall()
    return ops


def prepare_tuning(dsn, transactions):
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        schema = {name: set() for name in TABLES}
        with conn:
            cur.execute("SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name IN %s "
                        "AND column_name <> 'placement_site'", (tuple(schema),))
            for table, column in cur:
                schema[table].add(column)
        workload = []
        for transaction in transactions:
            ops = []
            with conn:
                for statement in transaction:
                    ops.extend(tuning_footprint(cur, statement, schema))
            workload.append({"ops": ops})
        candidates = defaultdict(set)
        for tx in workload:
            for op in tx["ops"]:
                candidates[op["table"]].add(tuple(op["tuple_id"]))
        with conn:
            for table, rows in candidates.items():
                keys = sql.SQL(", ").join(map(sql.Identifier, TABLES[table]))
                query = sql.SQL("SELECT {} FROM {} WHERE ({}) IN (VALUES %s)").format(
                    keys, sql.Identifier("public", table), keys,
                )
                candidates[table] = set(execute_values(cur, query, sorted(rows), page_size=500, fetch=True))
        # Mảnh phải tồn tại ở thời điểm triển khai, sau các lệnh DELETE của log tối ưu.
        for tx in workload:
            tx["ops"] = [op for op in tx["ops"] if tuple(op["tuple_id"]) in candidates[op["table"]]]
        return workload


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--capture", type=Path, nargs="+", required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--tune-prefix", type=int, default=0, help="Giữ các giao dịch đầu để dựng heat graph TN2")
    cli.add_argument("--backup-prefix", help="Tên thư mục backup sau khi lấy log tối ưu, trước lúc đo")
    args = cli.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    transactions = [tx for log in args.capture for tx in captured_transactions(log)]
    if not 0 <= args.tune_prefix < len(transactions):
        cli.error("--tune-prefix phải nhỏ hơn số giao dịch đã ghi")
    tuning, transactions = transactions[:args.tune_prefix], transactions[args.tune_prefix:]
    run_comparison(args.output, tuning, transactions, args.backup_prefix)


def run_comparison(output, tuning, transactions, backup_prefix):
    print(json.dumps({"transactions": len(transactions), "sql_statements": sum(map(len, transactions))}), flush=True)
    def run(name):
        dsn = os.environ[f"TN1_{name.upper()}_DSN"]
        if tuning:
            workload = prepare_tuning(dsn, tuning)
            (output / f"{name}-tuning-ops.json").write_text(json.dumps(workload))
        if backup_prefix:
            if not re.fullmatch(r"[a-z0-9_]+", backup_prefix):
                raise ValueError("Tên thư mục backup chỉ dùng chữ thường, số và dấu gạch dưới")
            with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
                conn.autocommit = True
                cur.execute("SELECT current_database()")
                db, = cur.fetchone()
                if not db.startswith("tpcc_initial_tn1_"):
                    raise ValueError("Cần kết nối bản sao TN1")
                path = f"nodelocal://1/{backup_prefix}_{name}"
                cur.execute(sql.SQL("BACKUP DATABASE {} INTO %s").format(sql.Identifier(db)), (path,))
                job = cur.fetchone()
                if job is None or job[1] != "succeeded":
                    raise RuntimeError(f"Backup {db} chưa hoàn tất: {job}")
                (output / f"{name}-baseline.json").write_text(json.dumps({"database": db, "backup": path}))
        outcomes = list(replay(dsn, transactions))
        cross = sum(len(tx["data_sites"]) == 2 for tx in outcomes)
        cross_with_indexes = sum(len(tx["with_indexes"]) == 2 for tx in outcomes)
        (output / f"{name}-sites.json").write_text(json.dumps(outcomes))
        print(json.dumps({"pipeline": name, "completed": len(outcomes), "cross_site": cross,
                          "cross_site_with_indexes": cross_with_indexes,
                          "cross_site_pct": 100 * cross / len(outcomes)}), flush=True)
        return [tx["result"] for tx in outcomes]

    with ThreadPoolExecutor(max_workers=2) as pool:
        newsql, bpg = pool.map(run, ("newsql", "bpg"))
    differences = [i for i, (left, right) in enumerate(zip(newsql, bpg), 1) if left != right]
    (output / "tn1-validation.json").write_text(json.dumps({"transactions": len(newsql),
                                                                "different_results": differences}))
    if differences:
        raise RuntimeError(f"Kết quả SQL khác giữa hai cách chia ở các giao dịch {differences}")


if __name__ == "__main__":
    main()
