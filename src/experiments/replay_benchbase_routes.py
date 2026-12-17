"""Đếm site được gateway chọn khi phát lại tập kiểm thử TN1 trên các mảnh TN2."""

import argparse
from contextlib import closing
import hashlib
import json
import os
import re
from pathlib import Path

import psycopg2
from sqlglot import exp, parse_one

from ..min_term.workload import conjuncts
from .replay_benchbase import captured_transactions, transaction_digest


def gateway_sql(statement, stock_template):
    # Delivery chọn đơn cũ nhất. Đánh dấu site của dòng trả về sau LIMIT,
    # tránh đếm luôn các ứng viên bị loại trong lúc sắp xếp.
    delivery = re.fullmatch(
        r"SELECT\s+NO_O_ID\s+FROM\s+new_order\s+WHERE\s+"
        r"(NO_D_ID\s*=\s*\('\d+'::int4\)\s+AND\s+NO_W_ID\s*=\s*\('\d+'::int4\))"
        r"\s+ORDER\s+BY\s+NO_O_ID\s+ASC\s+LIMIT\s+1;?", statement.strip(), re.I)
    if delivery:
        return ("SELECT no_o_id FROM (SELECT no_o_id, placement_site FROM tpcc_source.new_order "
                f"WHERE {delivery[1]} ORDER BY no_o_id ASC LIMIT 1) AS chosen "
                "WHERE public.record_accessed_site(chosen.placement_site)")
    if "AS STOCK_COUNT" not in statement.upper():
        return statement
    node = parse_one(statement, read="postgres")
    terms = list(conjuncts(node.args["where"].this))
    expected = [
        ("OL_W_ID", exp.EQ), ("OL_D_ID", exp.EQ), ("OL_O_ID", exp.LT), ("OL_O_ID", exp.GTE),
        ("S_W_ID", exp.EQ), ("S_I_ID", exp.EQ), ("S_QUANTITY", exp.LT),
    ]
    if (
        {table.name.lower() for table in node.find_all(exp.Table)} != {"order_line", "stock"}
        or [(term.this.name.upper(), type(term)) for term in terms] != expected
        or not isinstance(terms[5].expression, exp.Column)
        or terms[5].expression.name.upper() != "OL_I_ID"
    ):
        raise ValueError("Câu StockLevel trong log khác với mẫu BenchBase")
    values = [term.expression.sql(dialect="postgres") for i, term in enumerate(terms) if i != 5]
    return stock_template.replace("?", "{}").format(*values)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--capture", type=Path, nargs="+", required=True)
    cli.add_argument("--tune-prefix", type=int, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--reference", type=Path, required=True, help="Kết quả SQL đã xác nhận của cùng tập TN1")
    cli.add_argument("--count", type=int)
    args = cli.parse_args()
    transactions = [tx for source in args.capture for tx in captured_transactions(source)]
    if not 0 <= args.tune_prefix < len(transactions):
        cli.error("Tập kiểm thử rỗng hoặc không xác định được")
    if args.count is not None:
        if args.count < 1 or len(transactions) < args.tune_prefix + args.count:
            cli.error("Thiếu giao dịch kiểm thử")
        transactions = transactions[:args.tune_prefix + args.count]
    reference_bytes = args.reference.read_bytes()
    reference = json.loads(reference_bytes)
    fingerprint = hashlib.sha256(reference_bytes).hexdigest()
    stock_template = Path(__file__).with_name("stock_level_gateway.sql").read_text()
    if len(reference) != len(transactions) - args.tune_prefix:
        cli.error("Hai lượt phát lại phải dùng cùng số giao dịch")
    with closing(psycopg2.connect(os.environ["TN2_GATEWAY_DSN"])) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database(), to_regprocedure('public.record_accessed_site(bigint)')")
        db, mark_function = cur.fetchone()
        if not db.startswith("tpcc_gateway_trace_") or mark_function is None:
            raise ValueError("Cần gateway riêng cho lượt đếm site")
        conn.rollback()
        with conn:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS public.tpcc_replay_progress (
                    ordinal integer PRIMARY KEY, mask integer NOT NULL CHECK (mask BETWEEN 1 AND 3),
                    fingerprint text NOT NULL
                )
            """)
            cur.execute("SELECT ordinal, mask, fingerprint FROM public.tpcc_replay_progress ORDER BY ordinal")
            progress = cur.fetchall()
        if len(progress) > len(reference) or any(
            ordinal != i or source != fingerprint for i, (ordinal, _, source) in enumerate(progress, 1)
        ):
            raise RuntimeError("Tiến độ cũ không khớp tập giao dịch đã xác nhận")
        results = [[site for site in (1, 2) if mask & site] for _, mask, _ in progress]
        if progress:
            print(f"{db}: tiếp tục từ giao dịch {len(progress) + 1}", flush=True)
        for number, transaction in enumerate(transactions[args.tune_prefix:], 1):
            if number <= len(progress):
                continue
            try:
                with conn:
                    cur.execute("SET LOCAL tpcc.accessed_sites TO '0'")
                    cur.execute("SET LOCAL statement_timeout TO '45s'")
                    statement_digests = []
                    queries = [gateway_sql(statement, stock_template) for statement in transaction]
                    digest = transaction_digest(cur, queries, statement_digests)
                    expected = reference[number - 1]
                    if digest != expected["result"]:
                        differing = [i for i, (actual, original) in enumerate(
                            zip(statement_digests, expected.get("statement_results", [])), 1
                        ) if actual != original]
                        raise RuntimeError(f"Kết quả giao dịch {number} khác ở câu SQL {differing or 'chưa xác định'}")
                    cur.execute("SELECT current_setting('tpcc.accessed_sites')::int")
                    mask, = cur.fetchone()
                    if mask not in (1, 2, 3):
                        raise RuntimeError(f"Không ghi được site của giao dịch {number}")
                    cur.execute("INSERT INTO public.tpcc_replay_progress VALUES (%s, %s, %s)",
                                (number, mask, fingerprint))
                results.append([site for site in (1, 2) if mask & site])
                if number % 20 == 0:
                    print(f"{db}: đã xác nhận {number}/{len(reference)} giao dịch", flush=True)
            except psycopg2.Error as exc:
                raise RuntimeError(f"{db} lỗi ở giao dịch {number}: {exc.diag.message_primary}") from exc
    cross_count = sum(len(sites) == 2 for sites in results)
    result = {"transactions": len(results), "cross_site": cross_count,
              "cross_site_pct": 100 * cross_count / len(results), "sites": results}
    args.output.write_text(json.dumps(result))
    print(json.dumps({key: value for key, value in result.items() if key != "sites"}), flush=True)


if __name__ == "__main__":
    main()
