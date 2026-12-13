"""Đặt các bảng TPC-C ban đầu lên hai site để BenchBase chạy giao dịch gốc."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
import json
import operator
import os
from pathlib import Path
import re
from time import monotonic, sleep

import psycopg2
from psycopg2 import sql
from psycopg2.errors import SerializationFailure, StatementCompletionUnknown
from psycopg2.extras import execute_values

from ..BPG.run_bpg import run_bpg
from ..min_term.com_min import observed_tables
from ..newsql.partitioning import FirstPartitioning
from ..newsql.run_partitioning import PartitioningPipeline


# Thứ tự khóa khớp với schema xuất từ BenchBase. History dùng rowid của CockroachDB.
TABLES = {
    "warehouse": ("w_id",),
    "district": ("d_w_id", "d_id"),
    "customer": ("c_w_id", "c_d_id", "c_id"),
    "item": ("i_id",),
    "stock": ("s_w_id", "s_i_id"),
    "oorder": ("o_w_id", "o_d_id", "o_id"),
    "new_order": ("no_w_id", "no_d_id", "no_o_id"),
    "order_line": ("ol_w_id", "ol_d_id", "ol_o_id", "ol_number"),
    "history": ("rowid", "h_w_id"),
}
RANGES = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
          "<>": operator.ne}


def newsql_labels(log):
    pipeline = PartitioningPipeline()
    scheme = FirstPartitioning(pipeline.get_partitionscheme(pipeline.build_transaction_list(log_path=log)), 2).run()
    labels = defaultdict(dict)
    for site, vertices in scheme.partitions.items():
        for vertex in vertices:
            node = scheme.heat_graph.nodes[vertex]
            key = node["tuple_id"]
            key = (key,) if isinstance(key, int) else tuple(key)
            previous = labels[node["table"]].setdefault(key, site + 1)
            if previous != site + 1:
                raise ValueError("Phương án khởi tạo phải giữ các cột cùng dòng tại một site")
    return labels


def bpg_rules(log):
    labels = run_bpg(log)
    offset = 0
    for table, terms, selected, fragments in observed_tables(log):
        mapping = {frozenset(terms[i] for i in signature): int(labels[offset + index])
                   for index, signature in enumerate(fragments)}
        offset += len(fragments)
        yield table, selected, mapping
    if offset != len(labels):
        raise ValueError("Nhãn BPG không khớp danh mục datablock")


def bpg_classifier(cur, table, selected, mapping):
    cur.execute("SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s", (table,))
    types = dict(cur.fetchall())
    equalities = defaultdict(lambda: defaultdict(list))
    ranges = defaultdict(list)
    for term in selected:
        match = re.fullmatch(r"([a-z_]\w*) (=|<>|<=|>=|<|>) ([-+]?\d+(?:\.\d+)?|'(?:[^']|'')*')", term)
        if not match:
            raise ValueError(f"Vị từ chưa được hỗ trợ: {term}")
        col, op, raw = match.groups()
        value = raw[1:-1].replace("''", "'") if raw.startswith("'") else raw
        if types[col] in ("smallint", "integer", "bigint", "numeric", "decimal"):
            value = Decimal(value)
        elif types[col] == "character":
            value = value.rstrip(" ")
        if op == "=":
            equalities[col][value].append(term)
        else:
            ranges[col].append((RANGES[op], value, term))
    columns = sorted(equalities.keys() | ranges.keys())
    tests = [(equalities[col], ranges[col], types[col] == "character") for col in columns]

    def classify(values):
        signature = set()
        for value, (equals, bounds, char) in zip(values, tests):
            if value is None:
                continue
            if char:
                value = value.rstrip(" ")
            signature.update(equals.get(value, ()))
            signature.update(term for compare, bound, term in bounds if compare(value, bound))
        return mapping.get(frozenset(signature))

    return columns, classify


def place(conn, table, labels, rule):
    keys = TABLES[table]
    primary = keys[:1] if table == "history" else keys
    home_column = keys[-1] if table == "history" else keys[0]
    target = sql.Identifier("public", table)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
                    "AND table_name = %s AND column_name = 'placement_site'", (table,))
        has_site_column = cur.fetchone() is not None
        if rule is None:
            columns, classify = [], None
        else:
            columns, classify = bpg_classifier(cur, table, *rule)
        scan = sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(map(sql.Identifier, (*keys, *columns, *(("placement_site",) if has_site_column else ())))),
            target,
        )
        # Chỉ đọc lại khi luồng dữ liệu giữa hai node bị hủy trước khi phân loại.
        for attempt in range(3):
            try:
                cur.execute(scan)
                break
            except psycopg2.OperationalError as exc:
                if conn.closed or "inbox communication error" not in str(exc) or attempt == 2:
                    raise
                print(f"Gián đoạn khi đọc {table}, thử đọc lại.", flush=True)
                sleep(2 ** attempt)
        rows_by_site = {1: [], 2: []}
        counts = Counter()
        fallback = 0
        for row in cur:
            key = row[:len(keys)]
            site = classify(row[len(keys):len(keys) + len(columns)]) if classify is not None else labels.get(key)
            if site is None:
                # Dòng chưa được gán và dòng sinh mới dùng cùng quy tắc cho hai pipeline.
                site = 2 if key[-1 if table == "history" else 0] % 2 == 0 else 1
                fallback += 1
            counts[site] += 1
            if not has_site_column or site != row[-1]:
                rows_by_site[site].append(key[:len(primary)])

        if not has_site_column:
            default_site = max(rows_by_site, key=lambda site: len(rows_by_site[site]))
            cur.execute(sql.SQL(
                "ALTER TABLE {} ADD COLUMN placement_site INT NOT NULL DEFAULT {} NOT VISIBLE"
            ).format(target, sql.Literal(default_site)))
            rows_by_site[default_site].clear()
        for site, rows in rows_by_site.items():
            if not rows:
                continue
            match = sql.SQL(" AND ").join(
                sql.SQL("dest.{0} = chosen.{0}").format(sql.Identifier(key)) for key in primary
            )
            update = sql.SQL("""
                UPDATE {} AS dest SET placement_site = {}
                FROM (VALUES %s) AS chosen ({}) WHERE {} AND dest.placement_site <> {}
            """).format(target, sql.Literal(site), sql.SQL(", ").join(map(sql.Identifier, primary)),
                        match, sql.Literal(site))
            for start in range(0, len(rows), 3000):
                for attempt in range(6):
                    try:
                        execute_values(cur, update, rows[start:start + 3000], page_size=3000)
                        break
                    except (SerializationFailure, StatementCompletionUnknown):
                        # Gán lại cùng site an toàn kể cả khi kết quả lần trước chưa rõ.
                        if attempt == 5:
                            raise
                        sleep(2 ** attempt)
        cur.execute(sql.SQL("SELECT constraint_name, details FROM [SHOW CONSTRAINTS FROM {}] "
                            "WHERE constraint_type = 'PRIMARY KEY'").format(target))
        index, details = cur.fetchone()
        if "placement_site" not in details:
            cur.execute(sql.SQL("ALTER TABLE {} ALTER PRIMARY KEY USING COLUMNS (placement_site, {})").format(
                target, sql.SQL(", ").join(map(sql.Identifier, primary)),
            ))
            cur.execute(sql.SQL("SELECT constraint_name FROM [SHOW CONSTRAINTS FROM {}] "
                                "WHERE constraint_type = 'PRIMARY KEY'").format(target))
            index, = cur.fetchone()
        cur.execute(sql.SQL("""
            ALTER TABLE {} PARTITION BY LIST (placement_site)
            (PARTITION p_site1 VALUES IN (1), PARTITION p_site2 VALUES IN (2))
        """).format(target))
        for site in (1, 2):
            cur.execute(sql.SQL("ALTER PARTITION {} OF INDEX {}@{} CONFIGURE ZONE USING "
                                "num_replicas = 1, constraints = %s").format(
                                    sql.Identifier(f"p_site{site}"), target, sql.Identifier(index)), (f"[+site={site}]",))
        cur.execute(sql.SQL("ALTER TABLE {} SPLIT AT VALUES (1), (2)").format(target))
        if table in ("oorder", "order_line", "new_order", "history"):
            function = sql.Identifier("public", f"assign_placement_site_{table}")
            # CockroachDB không đưa cột ẩn vào dòng NEW của trigger.
            cur.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN placement_site SET VISIBLE").format(target))
            cur.execute(sql.SQL("DROP TRIGGER IF EXISTS assign_placement_site ON {}").format(target))
            cur.execute(sql.SQL("DROP FUNCTION IF EXISTS {}()").format(function))
            cur.execute(sql.SQL("""
                CREATE FUNCTION {}() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    NEW.placement_site := CASE WHEN NEW.{} % 2 = 0 THEN 2 ELSE 1 END;
                    RETURN NEW;
                END;
                $$
            """).format(function, sql.Identifier(home_column)))
            cur.execute(sql.SQL("CREATE TRIGGER assign_placement_site BEFORE INSERT ON {} "
                                "FOR EACH ROW EXECUTE FUNCTION {}()").format(target, function))
        cur.execute(sql.SQL("SELECT placement_site, count(*) FROM {} GROUP BY placement_site").format(target))
        if dict(cur.fetchall()) != dict(counts):
            raise RuntimeError(f"Số dòng tại từng site của {table} không đúng")
        examples = {}
        ordering = sql.SQL(", ").join(map(sql.Identifier, primary))
        for site in counts:
            cur.execute(sql.SQL("SELECT {} FROM {} WHERE placement_site = %s ORDER BY {} LIMIT 1").format(
                ordering, target, ordering), (site,))
            examples[site] = (site, *cur.fetchone())
    return counts, fallback, examples


def relocate_ranges(conn, fragment_schema=None):
    """Chuyển range đã tách riêng trong bản sao thực nghiệm TN1 hoặc TN2."""
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        db, = cur.fetchone()
        prefix = "tpcc_initial_tn2_" if fragment_schema else "tpcc_initial_tn1_final_"
        if not db.startswith(prefix):
            raise ValueError("Chỉ chuyển range trên bản sao thực nghiệm tương ứng")
        cur.execute("SELECT locality_raw, store_id FROM information_schema.crdb_stores "
                    "JOIN information_schema.crdb_nodes USING (node_id) WHERE is_live = 'YES'")
        store_rows = cur.fetchall()
        stores = dict(store_rows)
        if set(stores) != {"site=1", "site=2"} or len(store_rows) != 2:
            raise RuntimeError("Cần đúng hai store, mỗi site có một store")
        # Chỉ chuyển range nằm trọn trong bảng để tránh tác động sang bảng hoặc database khác.
        cur.execute(sql.SQL("""
            SELECT range_id, schema_name, table_name
            FROM [SHOW RANGES FROM DATABASE {} WITH TABLES, KEYS]
            WHERE cardinality(learner_replicas) = 0 AND raw_start_key = raw_table_start_key AND raw_end_key = raw_table_end_key
        """).format(sql.Identifier(db)))
        isolated = set(cur.fetchall())
        desired = {}
        for table in TABLES:
            target = sql.Identifier("public", table)
            cur.execute(sql.SQL("SELECT constraint_name, details FROM [SHOW CONSTRAINTS FROM {}] "
                                "WHERE constraint_type = 'PRIMARY KEY'").format(target))
            index, details = cur.fetchone()
            if "placement_site" not in details:
                continue
            cur.execute(sql.SQL("SELECT start_key, end_key, range_id, voting_replicas "
                                "FROM [SHOW RANGES FROM INDEX {}@{}]").format(target, sql.Identifier(index)))
            for start, end, range_id, voters in cur:
                start_site = re.match(r"[^/]+/([12])(?:/|$)", start)
                if start_site and (range_id, "public", table) in isolated:
                    site = int(start_site[1])
                    if re.match(rf"[^/]+/{site}/", end) or re.fullmatch(rf"[^/]+/{site + 1}", end):
                        desired[range_id] = (voters, stores[f"site={site}"])
        for site in (1, 2) if fragment_schema else ():
            name = f"site_{site}"
            cur.execute(sql.SQL("SELECT range_id, voting_replicas FROM [SHOW RANGES FROM TABLE {}]")
                        .format(sql.Identifier(fragment_schema, name)))
            for range_id, voters in cur:
                if (range_id, fragment_schema, name) in isolated:
                    desired[range_id] = (voters, stores[f"site={site}"])
    tasks = [(range_id, voters[0], target) for range_id, (voters, target) in desired.items()
             if len(voters) == 1 and target not in voters and voters[0] in stores.values()]

    def move(task):
        range_id, source, target = task
        with closing(psycopg2.connect(conn.dsn)) as worker, worker.cursor() as cur:
            worker.autocommit = True
            cur.execute("SET statement_timeout = '150s'")
            try:
                cur.execute("ALTER RANGE %s RELOCATE VOTERS FROM %s TO %s", (range_id, source, target))
            except psycopg2.errors.QueryCanceled as exc:
                if "statement timeout" not in str(exc):
                    raise
                print(f"Range {range_id} chuyển chậm, sẽ kiểm tra lại vị trí.", flush=True)
                return
            _, _, outcome = cur.fetchone()
            if outcome != "ok":
                print(f"Range {range_id}: {outcome}", flush=True)

    if tasks:
        print(f"{db}: chuyển {len(tasks)} range chưa nằm đúng site.", flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(move, tasks))


def verify_placement(conn, examples, *, fragment_schema=None):
    # Khi CockroachDB tự chuyển replica, tránh phát thêm lệnh cho cùng range.
    deadline = monotonic() + 600
    next_move = monotonic() + 10
    if fragment_schema:
        relocate_ranges(conn, fragment_schema)
    while True:
        pending = []
        with conn.cursor() as cur:
            for table, rows in examples.items():
                for site, row in rows.items():
                    cur.execute(sql.SQL("SELECT replica_localities FROM [SHOW RANGE FROM TABLE {} FOR ROW %s]").format(
                        sql.Identifier("public", table)), (row,))
                    actual = cur.fetchone()[0]
                    if actual != [f"site={site}"]:
                        pending.append((table, site, actual))
        if not pending:
            return
        if monotonic() >= deadline:
            raise RuntimeError(f"Các mảnh chưa đúng vị trí (bảng, site đích, hiện tại): {pending}")
        if monotonic() >= next_move:
            print(f"Kiểm tra lại vị trí: {pending}", flush=True)
            relocate_ranges(conn, fragment_schema)
            next_move = monotonic() + 30
        sleep(3)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--train", type=Path, required=True)
    cli.add_argument("--algo", choices=("newsql", "bpg"), required=True)
    cli.add_argument("--resume", action="store_true", help="Tiếp tục bản sao chưa chạy BenchBase")
    args = cli.parse_args()
    with closing(psycopg2.connect(os.environ["INITIAL_TPCC_DSN"])) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            db, = cur.fetchone()
            if not db.startswith("tpcc_initial_"):
                cli.error("Chỉ áp dụng trên database thử nghiệm có tên bắt đầu bằng tpcc_initial_")
            cur.execute("SELECT DISTINCT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND column_name ~ '_site$'")
            site_columns = {column for column, in cur.fetchall()}
            if site_columns and (not args.resume or site_columns != {"placement_site"}):
                cli.error("Cần bản sao mới của snapshot TPC-C")
        labels = newsql_labels(args.train) if args.algo == "newsql" else {}
        rules = {table: (terms, mapping) for table, terms, mapping in bpg_rules(args.train)} if args.algo == "bpg" else {}
        assigned = {}
        for table in TABLES:
            counts, fallback, examples = place(conn, table, labels.get(table, {}), rules.get(table))
            assigned[table] = examples
            print(json.dumps({"bảng": table, "số dòng theo site": counts, "dòng dùng quy tắc mặc định": fallback},
                             ensure_ascii=False), flush=True)
        verify_placement(conn, assigned)
        print("Các bảng đã nằm đúng site.", flush=True)


if __name__ == "__main__":
    main()
