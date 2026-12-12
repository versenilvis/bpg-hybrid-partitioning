"""Tạo hai phương án chia cột sau tối ưu từ dấu vết BenchBase."""

import argparse
import json
import math
from pathlib import Path

from ..newsql.partition_scheme import CreatePartitionScheme
from ..newsql.partitioning import Partitioning
from .place_initial_tpcc import TABLES
from ..newsql.run_partitioning import PartitioningPipeline

STRUCTURAL = {
    table: set(keys) | {
        "customer": {"c_last"},
        "oorder": {"o_c_id"},
        "order_line": {"ol_i_id", "ol_supply_w_id"},
    }.get(table, set())
    for table, keys in TABLES.items()
}


def footprints(transactions):
    requests = []
    owners = {}
    for tx in transactions:
        fields = set()
        for op in tx["ops"]:
            for attr in set(op["attrs"]) - STRUCTURAL[op["table"]]:
                field = (op["table"], tuple(op["tuple_id"]), attr)
                fields.add(field)
                if owners.setdefault(field, op["site"] - 1) != op["site"] - 1:
                    raise ValueError(f"Dòng đổi site trong khi lấy dấu vết: {field}")
        requests.append(sorted(fields))
    return requests, owners


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--rounds", type=int, default=2)
    cli.add_argument("--steps", type=int, default=64, help="Số bước cân bằng và số cạnh cắt xét mỗi vòng")
    args = cli.parse_args()
    if args.rounds < 1 or args.steps < 1:
        cli.error("Số vòng và số bước tối ưu phải dương")
    pipeline = PartitioningPipeline()
    reference = None
    for name in ("newsql", "bpg"):
        requests, owners = footprints(json.loads((args.output / f"{name}-tuning-ops.json").read_text()))
        if reference is None:
            reference = requests
        elif requests != reference:
            raise ValueError("Hai layout không có cùng dấu vết dòng/cột để tối ưu")
        common = [{"ops": [{"table": table, "tuple_id": key, "attrs": [attr]}
                           for table, key, attr in fields]} for fields in requests]
        scheme = CreatePartitionScheme(common).run()
        scheme.partitions = {0: set(), 1: set()}
        for vertex, data in scheme.heat_graph.nodes(data=True):
            field = (data["table"], data["tuple_id"], data["attrs"][0])
            scheme.partitions[owners[field]].add(vertex)
        # shortcut: xét một hop với số bước cố định cho cả hai nhánh, tăng giới hạn khi đồ thị đủ nhỏ.
        optimized = Partitioning(scheme, site_num=2, workload_factor=.2, search_hops=1,
                                 optimization_steps=args.steps).run(recursion_depth=args.rounds)
        assigned = set().union(*optimized.partitions.values())
        if assigned != set(scheme.heat_graph):
            raise RuntimeError(f"Phương án {name} làm mất cột")
        capacity = len(assigned)
        replica_budget = math.ceil(.2 * len(assigned))
        site_fields = {site: len(nodes) for site, nodes in optimized.partitions.items()}
        copies = sum(map(len, optimized.partitions.values())) - len(assigned)
        if max(site_fields.values()) > capacity or copies > replica_budget:
            raise RuntimeError(f"Vượt ngân sách chung ở {name}: {site_fields}, {copies} bản sao")
        allocation = pipeline.build_allocation_schema(optimized)
        (args.output / f"{name}-optimized.json").write_text(json.dumps(allocation))
        print(json.dumps({"pipeline": name, "fields": len(assigned), "site_fields": site_fields,
                          "replica_copies": copies, "site_capacity_fields": capacity,
                          "replica_budget_fields": replica_budget, "rounds": args.rounds,
                          "steps_per_round": args.steps, "search_hops": 1}), flush=True)


if __name__ == "__main__":
    main()
