"""Chuẩn bị đầu vào phân vùng từ log BenchBase chạy trên ảnh chụp TPC-C."""

import argparse
from contextlib import closing
import os
from pathlib import Path

import psycopg2
from sqlglot import exp, parse

from ..min_term.datablock import export_datablocks
from ..min_term.workload import capture
from .place_initial_tpcc import TABLES
from .replay_benchbase import captured_transactions


def training_statement(node):
    """Bỏ kiểu JDBC khỏi hằng số để parser phân mảnh đọc được vị từ và khóa."""
    for cast in node.find_all(exp.Cast):
        if not isinstance(cast.this, exp.Literal):
            continue
        if cast.to.is_type("SMALLINT", "INT", "BIGINT") and cast.this.this.lstrip("+-").isdigit():
            cast.replace(exp.Literal.number(cast.this.this))
        elif cast.to.is_type("VARCHAR", "CHAR", "TEXT") and cast.this.is_string:
            cast.replace(cast.this.copy())
    for paren in node.find_all(exp.Paren):
        if isinstance(paren.this, exp.Literal):
            paren.replace(paren.this.copy())
    return node.sql(dialect="postgres")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--capture", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    cli_transactions = captured_transactions(args.capture)
    prepare(cli_transactions, args.output, len(cli_transactions))


def prepare(transactions, output, window):
    """Áp dụng cùng lịch sử, chỉ dùng W0 giao dịch cuối để lập phương án."""
    if not 0 < window <= len(transactions):
        raise ValueError("W0 vượt số giao dịch khởi tạo")
    output.mkdir(parents=True, exist_ok=True)
    log = output / "postgres.log"
    with log.open("w", encoding="utf-8") as stream:
        for transaction in transactions[-window:]:
            statements = ["BEGIN", *(training_statement(node) for statement in transaction
                                     for node in parse(statement, read="postgres") if node), "COMMIT"]
            for statement in statements:
                stream.write("LOG: statement: " + statement.replace("\n", "\n\t") + "\n")
    log.with_name("schema.sql").write_text("\n".join(
        f"ALTER TABLE public.{table} ADD CONSTRAINT {table}_pkey PRIMARY KEY ({', '.join(keys)});"
        for table, keys in TABLES.items() if table != "history"
    ), encoding="utf-8")
    capture(log, ["psql", os.environ["TPCC_CAPTURE_DSN"]])
    _, blocks = export_datablocks(log)
    print(f"Đã tạo {blocks} datablock từ cùng log huấn luyện.", flush=True)

    for name in ("newsql", "bpg"):
        with closing(psycopg2.connect(os.environ[f"TN1_{name.upper()}_DSN"])) as conn, conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            if not cur.fetchone()[0].startswith("tpcc_initial_tn1_final_"):
                raise ValueError("Cần dùng bản sao mới dành riêng cho TN1")
            cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
                        "AND column_name ~ '_site$'")
            if cur.fetchone():
                raise ValueError("Chạy log khởi tạo trước khi đặt dữ liệu lên hai site")
            conn.rollback()
            for transaction in transactions:
                with conn:
                    cur.execute(";\n".join(transaction))
        print(f"Đã áp dụng {len(transactions)} giao dịch khởi tạo cho {name}.", flush=True)


if __name__ == "__main__":
    main()
