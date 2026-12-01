"""
Dựng Heat Graph (PartitionScheme) từ log SQL của một hoặc nhiều máy (site)
Dùng làm đầu vào cho Algorithm 2, 3, 4 (Partitioning) trong NewSQL
"""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

import networkx as nx
import numpy as np

try:
    from .partition_scheme import PartitionScheme
    from .partitioning import PartitioningMinimumCutGraph, PartitioningUnbalancedGraph
    from ..BPG.bpg import BregmanProximalGradient
    from ..BPG.create_matrix import create_adjacency_matrix, extract_transactions
    from ..min_term.parser import latest_log
except ImportError:
    from bpg_partitioning.BPG.bpg import BregmanProximalGradient
    from bpg_partitioning.BPG.create_matrix import create_adjacency_matrix, extract_transactions
    from bpg_partitioning.min_term.parser import latest_log
    from bpg_partitioning.newsql.partition_scheme import PartitionScheme
    from bpg_partitioning.newsql.partitioning import PartitioningMinimumCutGraph, PartitioningUnbalancedGraph


def build_heat_graph(
    log_paths: list[Path] | Path | None = None,
    site_assignments: dict[int, set[int]] | np.ndarray | None = None,
) -> PartitionScheme:
    """Dựng PartitionScheme(heat_graph, partitions) từ log của 1 hoặc nhiều máy

    - log_paths: đường dẫn 1 file log hoặc danh sách [site1.log, site2.log]
    - site_assignments: label_vector từ BPG hoặc dict {site_id: {block_id, ...}}
      Nếu bỏ trống, tất cả datablock nằm chung partition 0 để khởi tạo ban đầu
    """
    if log_paths is None:
        paths = [latest_log()]
    elif isinstance(log_paths, Path):
        paths = [log_paths]
    else:
        paths = list(log_paths)

    if not paths:
        raise ValueError("Cần ít nhất một file postgres.log để dựng heat_graph")

    # dùng datablock.json và workload.json đi kèm log đầu tiên làm chuẩn chung toàn cụm
    primary_log = paths[0]
    datablock = json.loads(primary_log.with_name("datablock.json").read_text(encoding="utf-8"))
    num_blocks = len(datablock)

    all_transactions: list[set[int]] = []
    for path in paths:
        workload_path = path.with_name("workload.json")
        if not workload_path.is_file():
            workload_path = primary_log.with_name("workload.json")
        workload_data = json.loads(workload_path.read_text(encoding="utf-8"))
        all_transactions.extend(extract_transactions(path, workload_data))

    node_loads: Counter[int] = Counter()
    for tx in all_transactions:
        for block_id in tx:
            node_loads[block_id] += 1

    W = create_adjacency_matrix(num_blocks, all_transactions)

    heat_graph = nx.Graph()
    for block_id in range(num_blocks):
        heat_graph.add_node(block_id, weight=float(node_loads[block_id]))

    coo = W.tocoo()
    for u, v, w in zip(coo.row, coo.col, coo.data):
        if u < v:
            heat_graph.add_edge(int(u), int(v), weight=float(w))

    partitions: dict[int, set[int]] = {}
    if site_assignments is None:
        partitions = {0: set(range(num_blocks))}
        for i in range(num_blocks):
            heat_graph.nodes[i]["partition"] = 0
    elif isinstance(site_assignments, dict):
        for site_id, blocks in site_assignments.items():
            partitions[int(site_id)] = set(blocks)
            for block_id in blocks:
                heat_graph.nodes[block_id]["partition"] = int(site_id)
    else:
        for block_id, label in enumerate(site_assignments):
            site_id = int(label)
            partitions.setdefault(site_id, set()).add(block_id)
            heat_graph.nodes[block_id]["partition"] = site_id

    return PartitionScheme(heat_graph, partitions)


if __name__ == "__main__":
    log = latest_log()
    workload_data = json.loads(log.with_name("workload.json").read_text(encoding="utf-8"))
    datablock = json.loads(log.with_name("datablock.json").read_text(encoding="utf-8"))
    txs = extract_transactions(log, workload_data)
    W = create_adjacency_matrix(len(datablock), txs)

    labels = BregmanProximalGradient(
        W=W, partitions_num=2, step_size=100.0, iterations_num=100, seed=42
    ).run()
    scheme = build_heat_graph(log, site_assignments=labels)

    calc = PartitioningMinimumCutGraph(scheme, workload_factor=0.2)
    loads_before = {p: sum(scheme.heat_graph.nodes[v]["weight"] for v in vs) for p, vs in scheme.partitions.items()}
    print(f"Trước Algo 2-4 (sau BPG): loads={loads_before}, cut={calc.calculateMinimumCut(scheme):.0f}")

    balanced = PartitioningUnbalancedGraph(
        scheme, site_num=2, workload_factor=0.2
    ).run()
    loads_after = {p: sum(balanced.heat_graph.nodes[v]["weight"] for v in vs) for p, vs in balanced.partitions.items()}
    print(f"Sau Algo 3 (cân bằng)  : loads={loads_after}, cut={calc.calculateMinimumCut(balanced):.0f}")
