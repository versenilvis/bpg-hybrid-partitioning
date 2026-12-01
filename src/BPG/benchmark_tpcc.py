"""
Benchmark so sánh đối đầu Algorithm 5 (FirstPartitioning) và BPG trên dữ liệu TPC-C thật
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import time

import networkx as nx
from prettytable import PrettyTable

try:
    from .bpg import BregmanProximalGradient
    from .create_matrix import create_adjacency_matrix, extract_transactions
    from ..min_term.parser import latest_log
    from ..newsql.partition_scheme import PartitionScheme
    from ..newsql.partitioning import FirstPartitioning
except ImportError:
    from bpg_partitioning.BPG.bpg import BregmanProximalGradient
    from bpg_partitioning.BPG.create_matrix import create_adjacency_matrix, extract_transactions
    from bpg_partitioning.min_term.parser import latest_log
    from bpg_partitioning.newsql.partition_scheme import PartitionScheme
    from bpg_partitioning.newsql.partitioning import FirstPartitioning


def build_tpcc_graph(log_path: Path | None = None):
    """Dựng đồ thị nhiệt (heat_graph) và ma trận kề W từ kết quả TPC-C mới nhất"""
    log = log_path if log_path is not None else latest_log()
    datablock = json.loads(log.with_name("datablock.json").read_text(encoding="utf-8"))
    workload_data = json.loads(log.with_name("workload.json").read_text(encoding="utf-8"))

    transactions = extract_transactions(log, workload_data)
    num_blocks = len(datablock)
    W = create_adjacency_matrix(num_blocks, transactions)

    # tải của mỗi datablock tính bằng số lần xuất hiện trong các transaction
    node_loads: Counter[int] = Counter()
    for tx in transactions:
        for block_id in tx:
            node_loads[block_id] += 1

    heat_graph = nx.Graph()
    for i in range(num_blocks):
        heat_graph.add_node(i, weight=float(node_loads[i]))

    coo = W.tocoo()
    for u, v, w in zip(coo.row, coo.col, coo.data):
        if u < v:
            heat_graph.add_edge(int(u), int(v), weight=float(w))

    return log, heat_graph, W, transactions


def evaluate_partition(
    heat_graph: nx.Graph,
    multi_txs: list[set[int]],
    labels: list[int],
) -> dict:
    """Đo cut weight, số transaction phân tán và tải từng site"""
    cut_weight = sum(
        float(d["weight"])
        for u, v, d in heat_graph.edges(data=True)
        if labels[u] != labels[v]
    )
    dist_tx = sum(1 for tx in multi_txs if len({labels[b] for b in tx}) > 1)
    sites = sorted(set(labels))
    loads = [
        sum(float(heat_graph.nodes[i]["weight"]) for i in range(len(labels)) if labels[i] == s)
        for s in sites
    ]
    blocks = [sum(1 for x in labels if x == s) for s in sites]
    return {
        "cut": cut_weight,
        "dist_tx": dist_tx,
        "loads": loads,
        "blocks": blocks,
    }


def run_benchmark(
    runs: int = 5,
    site_num: int = 2,
    step_size: float = 100.0,
    iterations_num: int = 200,
    base_seed: int = 42,
    log_path: Path | None = None,
) -> None:
    """Chạy benchmark nhiều lần giữa Algorithm 5 và BPG rồi in bảng so sánh"""
    log, heat_graph, W, transactions = build_tpcc_graph(log_path)
    num_blocks = heat_graph.number_of_nodes()
    multi_txs = [tx for tx in transactions if len(tx) >= 2]
    total_edge_weight = sum(float(d["weight"]) for _, _, d in heat_graph.edges(data=True))

    print(
        f"Dataset: {log.parent.name} | N={num_blocks} datablocks | "
        f"E={heat_graph.number_of_edges()} | total_edge_weight={total_edge_weight:.0f} | "
        f"multi_block_txs={len(multi_txs)}"
    )
    print(f"Config: runs={runs}, sites={site_num}, BPG(step_size={step_size}, iterations={iterations_num})\n")

    table = PrettyTable()
    table.field_names = [
        "Run",
        "Algo",
        "Time (ms)",
        "Cut Weight",
        "Cut (%)",
        "Dist Txns",
        "Site Loads",
        "Site Blocks",
    ]

    a5_stats: list[dict] = []
    bpg_stats: list[dict] = []

    for idx in range(runs):
        seed = base_seed + idx

        # chạy algorithm 5
        ps = PartitionScheme(heat_graph.copy(), {0: set(range(num_blocks))})
        t0 = time.perf_counter()
        res_a5 = FirstPartitioning(ps, site_num=site_num).run()
        t_a5 = (time.perf_counter() - t0) * 1000
        a5_labels = [0] * num_blocks
        for p, nodes in res_a5.partitions.items():
            for n in nodes:
                a5_labels[n] = p
        m_a5 = evaluate_partition(heat_graph, multi_txs, a5_labels)
        m_a5["time"] = t_a5
        a5_stats.append(m_a5)

        # chạy bpg
        t0 = time.perf_counter()
        bpg_labels = BregmanProximalGradient(
            W=W,
            partitions_num=site_num,
            step_size=step_size,
            iterations_num=iterations_num,
            seed=seed,
        ).run()
        t_bpg = (time.perf_counter() - t0) * 1000
        m_bpg = evaluate_partition(heat_graph, multi_txs, [int(x) for x in bpg_labels])
        m_bpg["time"] = t_bpg
        bpg_stats.append(m_bpg)

        for name, m in (("Algo 5", m_a5), ("BPG", m_bpg)):
            cut_pct = (m["cut"] / total_edge_weight * 100) if total_edge_weight else 0.0
            dist_pct = (m["dist_tx"] / len(multi_txs) * 100) if multi_txs else 0.0
            table.add_row([
                f"#{idx + 1} (s={seed})" if name == "BPG" else f"#{idx + 1}",
                name,
                f"{m['time']:.2f}",
                f"{m['cut']:.0f}",
                f"{cut_pct:.2f}%",
                f"{m['dist_tx']}/{len(multi_txs)} ({dist_pct:.1f}%)",
                str([int(x) for x in m["loads"]]),
                str(m["blocks"]),
            ])

    print(table)

    def avg(items: list[dict], key: str) -> float:
        return sum(x[key] for x in items) / len(items)

    print(
        f"\nTrung bình {runs} lần:\n"
        f"  Algo 5 : time={avg(a5_stats, 'time'):.2f} ms | cut={avg(a5_stats, 'cut'):.1f} | dist_tx={avg(a5_stats, 'dist_tx'):.1f}/{len(multi_txs)}\n"
        f"  BPG    : time={avg(bpg_stats, 'time'):.2f} ms | cut={avg(bpg_stats, 'cut'):.1f} | dist_tx={avg(bpg_stats, 'dist_tx'):.1f}/{len(multi_txs)}"
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--runs", type=int, default=5)
    cli.add_argument("--sites", type=int, default=2)
    cli.add_argument("--step-size", type=float, default=100.0)
    cli.add_argument("--iterations", type=int, default=200)
    cli.add_argument("--seed", type=int, default=42)
    cli.add_argument("--log", type=Path, default=None)
    args = cli.parse_args()
    run_benchmark(
        runs=args.runs,
        site_num=args.sites,
        step_size=args.step_size,
        iterations_num=args.iterations,
        base_seed=args.seed,
        log_path=args.log,
    )
