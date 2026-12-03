"""
Áp dụng phân hoạch từ BPG hoặc Algorithm 5 lên cụm CockroachDB 2 node
Gom nhãn datablock theo khóa chính của từng bảng TPC-C và gắn Zone Constraints
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import subprocess
import time

try:
    from .benchmark_tpcc import build_tpcc_graph
    from .bpg import BregmanProximalGradient
    from ..min_term.parser import latest_log
    from ..newsql.partition_scheme import PartitionScheme
    from ..newsql.partitioning import FirstPartitioning
except ImportError:
    from bpg_partitioning.BPG.benchmark_tpcc import build_tpcc_graph
    from bpg_partitioning.BPG.bpg import BregmanProximalGradient
    from bpg_partitioning.min_term.parser import latest_log
    from bpg_partitioning.newsql.partition_scheme import PartitionScheme
    from bpg_partitioning.newsql.partitioning import FirstPartitioning


_TRUE_EQ = re.compile(r"\(([a-z_]+)\s*=\s*'(-?\d+)'\)\s+IS\s+TRUE")

# cấu trúc khóa phân mảnh tương ứng đầu khóa chính của các bảng tpc-c
_TABLE_KEYS: dict[str, tuple[str, ...]] = {
    "warehouse": ("w_id",),
    "stock": ("s_w_id",),
    "district": ("d_w_id", "d_id"),
    "customer": ("c_w_id", "c_d_id"),
    "oorder": ("o_w_id", "o_d_id"),
    "new_order": ("no_w_id", "no_d_id"),
    "order_line": ("ol_w_id", "ol_d_id"),
}


def compute_labels(
    algo: str,
    step_size: float = 100.0,
    iterations: int = 100,
    seed: int = 45,
    log_path: Path | None = None,
) -> tuple[list[dict], list[int], dict[int, float]]:
    """Tính nhãn site (1 hoặc 2) và tải truy cập cho từng datablock"""
    log, heat_graph, W, _ = build_tpcc_graph(log_path)
    datablock = json.loads(log.with_name("datablock.json").read_text(encoding="utf-8"))
    num_blocks = len(datablock)
    node_weights = {i: max(1.0, float(heat_graph.nodes[i]["weight"])) for i in range(num_blocks)}

    if algo == "bpg":
        raw = BregmanProximalGradient(
            W=W, partitions_num=2, step_size=step_size, iterations_num=iterations, seed=seed
        ).run()
        labels = [int(x) for x in raw]
    elif algo == "algo5":
        ps = PartitionScheme(heat_graph.copy(), {0: set(range(num_blocks))})
        res = FirstPartitioning(ps, site_num=2).run()
        labels = [1] * num_blocks
        for pid, nodes in res.partitions.items():
            for n in nodes:
                labels[n] = int(pid) + 1
    else:
        raise ValueError(f"Thuật toán không hợp lệ: {algo}")

    return datablock, labels, node_weights


def _extract_true_values(predicate: str) -> dict[str, int]:
    """Lấy các cặp (cột = giá trị) đang ở trạng thái IS TRUE trong predicate"""
    return {col: int(val) for col, val in _TRUE_EQ.findall(predicate)}


def _majority_site(votes: dict[int, float], default: int = 1) -> int:
    if not votes:
        return default
    return max(votes.items(), key=lambda item: (item[1], -item[0]))[0]


def build_cockroach_sql(
    datablock: list[dict],
    labels: list[int],
    node_weights: dict[int, float],
    warehouses: int = 2,
) -> list[str]:
    """Sinh các câu lệnh ALTER TABLE PARTITION BY và CONFIGURE ZONE cho CockroachDB"""
    sqls: list[str] = []

    # gom điểm bầu chọn theo khóa phân mảnh cho từng bảng
    table_votes: dict[str, dict[tuple[int, ...], dict[int, float]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(float))
    )
    item_bucket_votes: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))
    history_votes: dict[int, float] = defaultdict(float)

    for block in datablock:
        bid = block["block_id"]
        table = block["table"]
        site = labels[bid]
        weight = node_weights[bid]
        vals = _extract_true_values(block["predicate"])

        if table in _TABLE_KEYS:
            key_cols = _TABLE_KEYS[table]
            if all(col in vals for col in key_cols):
                key_tuple = tuple(vals[col] for col in key_cols)
                table_votes[table][key_tuple][site] += weight
        elif table == "item" and "i_id" in vals:
            bucket = min(9, max(0, (vals["i_id"] - 1) // 10000))
            item_bucket_votes[bucket][site] += weight
        elif table == "history":
            history_votes[site] += weight

    # 1. các bảng có w_id hoặc (w_id, d_id)
    for table, key_cols in _TABLE_KEYS.items():
        if len(key_cols) == 1:
            all_keys = [(w,) for w in range(1, warehouses + 1)]
        else:
            all_keys = [(w, d) for w in range(1, warehouses + 1) for d in range(1, 11)]

        site_keys: dict[int, list[tuple[int, ...]]] = {1: [], 2: []}
        for k in all_keys:
            chosen = _majority_site(table_votes[table].get(k, {}), default=1)
            site_keys[chosen].append(k)

        cols_sql = ", ".join(key_cols)
        if not site_keys[1] or not site_keys[2]:
            only_site = 1 if site_keys[1] else 2
            sqls.append(f"ALTER TABLE {table} PARTITION BY NOTHING;")
            sqls.append(f"ALTER TABLE {table} CONFIGURE ZONE USING constraints = '[+site={only_site}]';")
        else:
            def fmt_vals(keys: list[tuple[int, ...]], include_default: bool = False) -> str:
                items = [f"({', '.join(map(str, k))})" if len(k) > 1 else str(k[0]) for k in keys]
                if include_default:
                    items.append("(DEFAULT, DEFAULT)" if len(key_cols) > 1 else "DEFAULT")
                return ", ".join(items)

            sqls.append(
                f"ALTER TABLE {table} PARTITION BY LIST ({cols_sql}) (\n"
                f"  PARTITION p_site1 VALUES IN ({fmt_vals(site_keys[1])}),\n"
                f"  PARTITION p_site2 VALUES IN ({fmt_vals(site_keys[2], include_default=True)})\n"
                f");"
            )
            sqls.append(f"ALTER PARTITION p_site1 OF TABLE {table} CONFIGURE ZONE USING constraints = '[+site=1]';")
            sqls.append(f"ALTER PARTITION p_site2 OF TABLE {table} CONFIGURE ZONE USING constraints = '[+site=2]';")

    # 2. bảng item chia 10 khoảng i_id (1..100000)
    bucket_sites = [_majority_site(item_bucket_votes.get(b, {}), default=1) for b in range(10)]
    if len(set(bucket_sites)) == 1:
        sqls.append("ALTER TABLE item PARTITION BY NOTHING;")
        sqls.append(f"ALTER TABLE item CONFIGURE ZONE USING constraints = '[+site={bucket_sites[0]}]';")
    else:
        part_defs = []
        zone_cmds = []
        for b, site in enumerate(bucket_sites):
            lower = "MINVALUE" if b == 0 else str(b * 10000 + 1)
            upper = "MAXVALUE" if b == 9 else str((b + 1) * 10000 + 1)
            pname = f"p_item_{b}"
            part_defs.append(f"  PARTITION {pname} VALUES FROM ({lower}) TO ({upper})")
            zone_cmds.append(
                f"ALTER PARTITION {pname} OF TABLE item CONFIGURE ZONE USING constraints = '[+site={site}]';"
            )
        sqls.append("ALTER TABLE item PARTITION BY RANGE (i_id) (\n" + ",\n".join(part_defs) + "\n);")
        sqls.extend(zone_cmds)

    # 3. bảng history
    hist_site = _majority_site(history_votes, default=1)
    sqls.append(f"ALTER TABLE history CONFIGURE ZONE USING constraints = '[+site={hist_site}]';")
    return sqls


def apply_cockroach_partition(
    algo: str,
    host: str,
    port: int = 26257,
    warehouses: int = 2,
    step_size: float = 100.0,
    iterations: int = 100,
    seed: int = 45,
) -> None:
    """Thực thi phân hoạch lên CockroachDB và in phân bố range theo site"""
    datablock, labels, node_weights = compute_labels(
        algo=algo, step_size=step_size, iterations=iterations, seed=seed
    )
    block_counts = Counter(labels)
    print(f"[{algo.upper()}] Datablock distribution: Site 1={block_counts[1]}, Site 2={block_counts[2]}")

    sql_statements = build_cockroach_sql(datablock, labels, node_weights, warehouses=warehouses)
    full_sql = "\n".join(sql_statements)

    dsn = f"postgresql://root@{host}:{port}/tpcc?sslmode=disable"
    proc = subprocess.run(
        ["psql", dsn, "-v", "ON_ERROR_STOP=1"],
        input=full_sql,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Lỗi áp partition lên CockroachDB:\n{proc.stderr}")

    print("Đã áp zone constraints thành công, đang chờ CockroachDB tách và chuyển range...")
    summary_sql = (
        "SELECT replica_localities, count(*) AS ranges "
        "FROM [SHOW RANGES FROM DATABASE tpcc] "
        "GROUP BY replica_localities "
        "ORDER BY replica_localities;"
    )
    pending_sql = (
        "SELECT count(*) FROM [SHOW RANGES FROM DATABASE tpcc] "
        "WHERE cardinality(learner_replicas) > 0;"
    )
    prev_out = ""
    for _ in range(15):
        time.sleep(2)
        pending = subprocess.run(["psql", dsn, "-tA", "-c", pending_sql], text=True, capture_output=True)
        res = subprocess.run(["psql", dsn, "-c", summary_sql], text=True, capture_output=True)
        if pending.stdout.strip() == "0" and res.stdout == prev_out and "{site=2}" in res.stdout:
            break
        prev_out = res.stdout
    print(res.stdout)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--algo", choices=["bpg", "algo5"], default="bpg")
    cli.add_argument("--host", default=os.environ.get("CRDB_LOCAL_IP", "127.0.0.1"))
    cli.add_argument("--port", type=int, default=26257)
    cli.add_argument("--warehouses", type=int, default=int(os.environ.get("TPCC_WAREHOUSES", "2")))
    cli.add_argument("--step-size", type=float, default=100.0)
    cli.add_argument("--iterations", type=int, default=100)
    cli.add_argument("--seed", type=int, default=45)
    args = cli.parse_args()

    apply_cockroach_partition(
        algo=args.algo,
        host=args.host,
        port=args.port,
        warehouses=args.warehouses,
        step_size=args.step_size,
        iterations=args.iterations,
        seed=args.seed,
    )
