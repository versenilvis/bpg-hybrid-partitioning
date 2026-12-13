"""Đưa các cột được chọn vào mảnh CockroachDB trên hai site."""

import argparse
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
from time import perf_counter, sleep

import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values

from .optimize_benchbase import STRUCTURAL
from .place_initial_tpcc import TABLES, relocate_ranges, verify_placement


FRAGMENT_SCHEMA = "tpcc_fragments"


def wait_for_ranges(conn, schema):
    deadline = perf_counter() + 600
    next_move = perf_counter() + 10
    while perf_counter() < deadline:
        with conn, conn.cursor() as cur:
            for site in (1, 2):
                table = sql.Identifier(schema, f"site_{site}")
                cur.execute(sql.SQL(
                    "SELECT replica_localities FROM [SHOW RANGES FROM TABLE {}]"
                ).format(table))
                ranges = cur.fetchall()
                if not ranges or any(localities != [f"site={site}"] for localities, in ranges):
                    break
            else:
                return
        if perf_counter() >= next_move:
            relocate_ranges(conn, schema)
            next_move = perf_counter() + 30
        sleep(2)
    raise RuntimeError(f"{schema}.site_{site} chưa đúng vị trí, lần kiểm tra cuối: {ranges}")


def audit_trial_counts(conn, directory, layout):
    """Kiểm tra số dòng nguồn và số mảnh trên bản sao ngay trước lượt đo."""
    source = json.loads((directory / "tn2-initial-counts-audit.json").read_text())
    expected = source[f"tpcc_initial_tn2_final_{layout}"]
    fragments = json.loads((directory / "tn2-materialization-audit.json").read_text())
    names = [sql.Identifier("public", name) for name in expected]
    names.extend(sql.Identifier(FRAGMENT_SCHEMA, f"site_{site}") for site in (1, 2))
    query = sql.SQL("SELECT {}").format(sql.SQL(", ").join(
        sql.SQL("(SELECT count(*) FROM {})").format(name) for name in names
    ))
    with conn.cursor() as cur:
        cur.execute(query)
        *rows, first, second = cur.fetchone()
    source_rows = dict(zip(expected, rows))
    fragment_rows = {"1": first, "2": second}
    expected_fragments = {str(site): fragments[layout]["sites"][str(site)]["fragments"] for site in (1, 2)}
    if source_rows != expected or fragment_rows != expected_fragments:
        raise RuntimeError(f"Bản sao khác snapshot đã kiểm tra: bảng={source_rows}, mảnh={fragment_rows}")
    return {"tables": source_rows, "fragments": fragment_rows}


def deploy(conn, allocation, schema):
    moved = defaultdict(lambda: defaultdict(set))
    for tables in allocation.values():
        for table, groups in tables.items():
            for group in groups:
                keys = group["tuple_id"]
                key = tuple(keys) if isinstance(keys, (list, tuple)) else (keys,)
                attrs = set(group["attrs"])
                if len(key) != len(TABLES[table]) or not attrs or attrs & STRUCTURAL[table]:
                    raise ValueError(f"Mảnh {table} có khóa hoặc danh sách cột không hợp lệ")
                moved[table][key].update(attrs)
    with conn.cursor() as cur:
        conn.autocommit = True
        cur.execute("SELECT current_database()")
        if not cur.fetchone()[0].startswith("tpcc_initial_tn2_"):
            raise ValueError("Chỉ triển khai trên bản sao riêng của TN2")
        cur.execute("SELECT table_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND column_name = 'placement_site' AND is_hidden = 'YES'")
        for table, in cur.fetchall():
            cur.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN placement_site SET VISIBLE").format(
                sql.Identifier("public", table)))
        cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        for site in ("1", "2"):
            table = sql.Identifier(schema, f"site_{site}")
            cur.execute(sql.SQL("CREATE TABLE {} (source_table STRING, tuple_key STRING, attrs JSONB NOT NULL, "
                                "PRIMARY KEY (source_table, tuple_key))").format(table))
            cur.execute(sql.SQL("ALTER TABLE {} CONFIGURE ZONE USING num_replicas = 1, constraints = %s")
                        .format(table), (f"[+site={site}]",))
        for table, keys in moved.items():
            cols = set().union(*keys.values())
            cur.execute("SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = %s AND is_nullable = 'NO'", (table,))
            drop = [sql.SQL("ALTER COLUMN {} DROP NOT NULL").format(sql.Identifier(col))
                    for col, in cur if col in cols]
            if drop:
                cur.execute(sql.SQL("ALTER TABLE {} {}").format(sql.Identifier("public", table),
                                                               sql.SQL(", ").join(drop)))

        conn.autocommit = False
        with conn:
            for site, tables in allocation.items():
                fragment = sql.Identifier(schema, f"site_{int(site) + 1}")
                for table, groups in tables.items():
                    keys = TABLES[table]
                    key_names = sql.SQL(", ").join(map(sql.Identifier, keys))
                    query = sql.SQL("""
                        INSERT INTO {} (source_table, tuple_key, attrs)
                        SELECT {}, wanted.tuple_key,
                            (SELECT jsonb_object_agg(key, value) FROM jsonb_each(to_jsonb(base))
                             WHERE key = ANY(wanted.attrs::STRING[]))
                        FROM {} AS base JOIN (VALUES %s) AS wanted ({}, tuple_key, attrs) USING ({})
                        RETURNING tuple_key
                    """).format(fragment, sql.Literal(table), sql.Identifier("public", table), key_names, key_names)
                    values = []
                    for group in groups:
                        raw = group["tuple_id"]
                        key = tuple(raw) if isinstance(raw, (tuple, list)) else (raw,)
                        values.append((*key, json.dumps(key), group["attrs"]))
                    copied = {key for key, in execute_values(cur, query, values, page_size=250, fetch=True)}
                    if copied != {row[-2] for row in values}:
                        raise RuntimeError(f"Thiếu dòng nguồn trong các mảnh của {table} trên site {site}")

            # Bảng gốc giữ khóa và cột nguyên vẹn, giá trị đã chuyển chỉ còn trong các mảnh.
            for table, rows in moved.items():
                by_attrs = defaultdict(list)
                for keys, attrs in rows.items():
                    by_attrs[tuple(sorted(attrs))].append(keys)
                cols = sql.SQL(", ").join(map(sql.Identifier, TABLES[table]))
                for attrs, keys in by_attrs.items():
                    setters = sql.SQL(", ").join(sql.SQL("{} = NULL").format(sql.Identifier(col)) for col in attrs)
                    query = sql.SQL("UPDATE {} SET {} WHERE ({}) IN (VALUES %s) RETURNING {}").format(
                        sql.Identifier("public", table), setters, cols, cols)
                    cleared = set(execute_values(cur, query, keys, page_size=250, fetch=True))
                    if cleared != set(keys):
                        raise RuntimeError(f"Thiếu dòng khi xác nhận chuyển cột {table}")
    wait_for_ranges(conn, schema)
    return {table: sum(map(len, rows.values())) for table, rows in moved.items()}


def verify_restored_layout(conn):
    """Đặt lại zone cho bản restore và kiểm tra range dữ liệu trước khi đo."""
    conn.autocommit = True
    examples = {}
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        if not cur.fetchone()[0].startswith("tpcc_initial_tn2_"):
            raise ValueError("Chỉ xác nhận vị trí trên bản sao riêng của TN2")
        for table, columns in TABLES.items():
            target = sql.Identifier("public", table)
            keys = sql.SQL(", ").join(map(sql.Identifier, columns[:1] if table == "history" else columns))
            cur.execute(sql.SQL("SELECT constraint_name FROM [SHOW CONSTRAINTS FROM {}] "
                                "WHERE constraint_type = 'PRIMARY KEY'").format(target))
            index, = cur.fetchone()
            for site in (1, 2):
                cur.execute(sql.SQL("ALTER PARTITION {} OF INDEX {}@{} CONFIGURE ZONE "
                                    "USING num_replicas = 1, constraints = %s").format(
                    sql.Identifier(f"p_site{site}"), target, sql.Identifier(index)), (f"[+site={site}]",))
                cur.execute(sql.SQL("SELECT {} FROM {} WHERE placement_site = %s ORDER BY {} LIMIT 1").format(
                    keys, target, keys), (site,))
                row = cur.fetchone()
                if row is not None:
                    examples.setdefault(table, {})[site] = (site, *row)
            cur.execute(sql.SQL("ALTER TABLE {} SPLIT AT VALUES (1), (2)").format(target))
        for site in (1, 2):
            cur.execute(sql.SQL("ALTER TABLE {} CONFIGURE ZONE USING num_replicas = 1, constraints = %s").format(
                sql.Identifier(FRAGMENT_SCHEMA, f"site_{site}")), (f"[+site={site}]",))
    verify_placement(conn, examples, fragment_schema=FRAGMENT_SCHEMA)
    conn.autocommit = False
    wait_for_ranges(conn, FRAGMENT_SCHEMA)
    print("Đã xác nhận các bảng nguồn và mảnh nằm đúng hai site.", flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("allocation", type=Path, nargs="?")
    cli.add_argument("--verify-restored", action="store_true")
    cli.add_argument("--relocate-restored", action="store_true")
    args = cli.parse_args()
    if args.relocate_restored:
        with closing(psycopg2.connect(os.environ["TN2_FRAGMENT_DSN"])) as conn:
            relocate_ranges(conn, FRAGMENT_SCHEMA)
        return
    if args.verify_restored:
        with closing(psycopg2.connect(os.environ["TN2_FRAGMENT_DSN"])) as conn:
            verify_restored_layout(conn)
        return
    if args.allocation is None:
        cli.error("Cần đường dẫn phương án tối ưu")
    allocation = json.loads(args.allocation.read_text())
    if set(allocation) != {"0", "1"}:
        cli.error("Cần hai site 0 và 1 trong phương án tối ưu")
    with closing(psycopg2.connect(os.environ["TN2_FRAGMENT_DSN"])) as conn:
        print(json.dumps(deploy(conn, allocation, FRAGMENT_SCHEMA)), flush=True)


if __name__ == "__main__":
    main()
