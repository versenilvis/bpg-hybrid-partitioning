"""Dựng và triển khai hai phương án của issue #9 với workload kiểm soát dựa trên TPC-C."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
from random import Random

import psycopg2

from .benchmark_fragments import route, touched_sites, transaction_keys, transaction_writes
from .benchmark_initial import horizontal_owners, row_key
from .partitioning import FirstPartitioning, Partitioning
from .run_partitioning import PartitioningPipeline


def workload(customers, count, seed, remote_pct):
    rng = Random(seed)
    warehouses = sorted(customers)
    transactions = []
    for _ in range(count):
        home = rng.choice(warehouses)
        remote = rng.random() < remote_pct / 100
        destination = rng.choice([site for site in warehouses if site != home]) if remote else home
        customer = rng.choice(customers[destination])
        ops = [
            {"table": "warehouse", "tuple_id": home, "attrs": ["w_name"]},
            {"table": "district", "tuple_id": list(customer[:2]), "attrs": ["d_name"]},
            {"table": "customer", "tuple_id": list(customer), "attrs": ["c_first", "c_balance"]},
        ]
        if rng.random() < .5:
            ops[-1]["add"] = {"c_balance": f"-{rng.randint(1, 100)}.00"}
        transactions.append({"ops": ops})
    return transactions


def field_map(scheme):
    owners = defaultdict(set)
    for site, vertices in scheme.partitions.items():
        for vertex in vertices:
            row = scheme.heat_graph.nodes[vertex]
            for attr in row["attrs"]:
                owners[row["table"], row_key(row), attr].add(site)
    return owners


def cross_site(work, owners):
    placement = {(table, json.dumps(key), attr): sites for (table, key, attr), sites in owners.items()}
    cross = sum(len(touched_sites(route(transaction_keys(tx), transaction_writes(tx), placement))) > 1
                for tx in work)
    return {"cross_site": cross, "total": len(work), "cross_site_pct": 100 * cross / len(work)}


def optimize(pipeline, work, owners):
    # Mỗi đỉnh biểu diễn một cột để giữ đúng vị trí ban đầu khi dựng heat graph tối ưu.
    ops = [[{**op, "attrs": [attr]} for op in tx["ops"] for attr in op["attrs"]] for tx in work]
    scheme = pipeline.get_partitionscheme([{"ops": tx} for tx in ops])
    graph = scheme.heat_graph
    present = {(node["table"], row_key(node), node["attrs"][0]) for node in graph.nodes.values()}
    for table, key, attr in sorted(owners.keys() - present):
        tuple_id = key[0] if len(key) == 1 else key
        graph.add_node(len(graph) + 1, table=table, tuple_id=tuple_id, attrs=[attr], weight=0.0)
    scheme.partitions = {0: set(), 1: set()}
    for vertex, node in graph.nodes.items():
        for site in owners[node["table"], row_key(node), node["attrs"][0]]:
            scheme.partitions[site].add(vertex)
    return Partitioning(scheme, site_num=2, workload_factor=.2).run()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--train", required=True, type=Path, help="Training log with its datablock catalog")
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--prefix", required=True, help="Fresh final-layout schema prefix")
    cli.add_argument("--profile", choices=("balanced", "remote-heavy"), default="balanced")
    cli.add_argument("--site-capacity", type=int, default=128, help="Maximum attribute copies on either site")
    cli.add_argument("--replica-budget", type=int, default=48, help="Maximum extra attribute copies per layout")
    args = cli.parse_args()
    dsn = os.environ["TN2_DSN"]
    args.output.mkdir(parents=True, exist_ok=True)
    pipeline = PartitioningPipeline()
    training = pipeline.build_transaction_list(log_path=args.train)
    customer_heat = Counter(row_key(op) for tx in training for op in tx["ops"]
                            if op["table"] == "customer" and {"c_first", "c_balance"} & set(op["attrs"]))
    hot = tuple(key for home in (1, 2)
                for key, _ in Counter({key: heat for key, heat in customer_heat.items()
                                       if key[0] == home}).most_common(16))
    if not hot:
        cli.error("Training log contains no mapped customer reads or writes")

    # Lấy một phần dòng được truy cập nhiều và bổ sung từ tập dòng cố định trong snapshot.
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT c_w_id, c_d_id, c_id FROM public.customer
            WHERE (c_w_id, c_d_id, c_id) IN %s
               OR (c_d_id IN (1, 2, 3, 4) AND c_id IN (7, 19, 73, 171, 317, 421, 829, 1511))
            ORDER BY c_w_id, c_d_id, c_id
        """, (hot,))
        customers = defaultdict(list)
        for key in cur:
            customers[key[0]].append(key)
        if len(customers) != 2 or any(len(rows) < 32 for rows in customers.values()):
            cli.error("Expected the complete two-warehouse customer set in the scratch snapshot")
        for home, rows in customers.items():
            customers[home] = sorted(rows, key=lambda key: (-customer_heat[key], key))[:32]

        # Chốt tập dữ liệu trước khi sinh workload tối ưu và workload kiểm thử.
        universe = [{
            "ops": [
                {"table": "warehouse", "tuple_id": home, "attrs": ["w_name"]},
                *({"table": "district", "tuple_id": list(key[:2]), "attrs": ["d_name"]}
                  for key in sorted({row[:2] for row in rows})),
                *({"table": "customer", "tuple_id": list(key), "attrs": ["c_first", "c_balance"]}
                  for key in rows),
            ],
        } for home, rows in customers.items()]
        fields = {(op["table"], row_key(op), attr) for tx in universe for op in tx["ops"] for attr in op["attrs"]}
        cur.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name IN %s",
                    ((f"{args.prefix}_newsql", f"{args.prefix}_bpg"),))
        if cur.fetchall():
            cli.error("Choose a fresh prefix for the final layouts")
        bpg = horizontal_owners(conn, args.train, universe)
    initial = {
        "newsql": field_map(FirstPartitioning(pipeline.get_partitionscheme(training), 2).run()),
        "bpg": {field: {site - 1} for field, site in bpg.items()},
    }
    tuning = workload(customers, 100, seed=907, remote_pct=15)
    evaluation = workload(customers, 180, seed=991, remote_pct=15 if args.profile == "balanced" else 60)
    (args.output / "workload.json").write_text(json.dumps(evaluation))
    home_site = {home: site for site, home in enumerate(sorted(customers))}
    allocations = {}
    for name, layout in initial.items():
        ownership = {field: layout.get(field, {home_site[field[1][0]]}) for field in fields}
        initial_sizes = {site: sum(site in sites for sites in ownership.values()) for site in (0, 1)}
        if max(initial_sizes.values()) > args.site_capacity:
            raise RuntimeError(f"Initial {name} layout exceeds the site capacity")
        print(json.dumps({"phase": "TN1", "layout": name, "profile": args.profile,
                          "site_fields": initial_sizes,
                          "cold_fields": len(fields - layout.keys()), **cross_site(evaluation, ownership)}),
              flush=True)
        result = optimize(pipeline, tuning, ownership)
        final = field_map(result)
        if set(final) != fields or any(not sites <= {0, 1} for sites in final.values()):
            raise RuntimeError(f"Final {name} layout must cover the declared universe")
        sizes = {site: len(nodes) for site, nodes in result.partitions.items()}
        copies = sum(sizes.values()) - len(fields)
        if max(sizes.values()) > args.site_capacity or copies > args.replica_budget:
            raise RuntimeError(f"Final {name} layout exceeds a shared capacity or replica budget")
        allocations[name] = pipeline.build_allocation_schema(result)
        print(json.dumps({"phase": "TN2-layout", "layout": name, "profile": args.profile,
                          "site_fields": sizes, "copies": copies,
                          **cross_site(evaluation, final)}), flush=True)
    for name, allocation in allocations.items():
        (args.output / f"{name}-final.json").write_text(json.dumps(allocation))
        outcome = pipeline.data_migration(allocation, dsn=dsn, fragment_schema=f"{args.prefix}_{name}")
        if outcome["missing_source_rows"]:
            raise RuntimeError(f"{name} migration missed source rows")


if __name__ == "__main__":
    main()
