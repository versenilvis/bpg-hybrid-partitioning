"""Measure read-only replay against fragments on a two-site CockroachDB cluster."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import cycle, islice
import json
import math
import os
from pathlib import Path
from statistics import median
from threading import Barrier
from time import perf_counter, sleep

import psycopg2
from psycopg2 import sql

from .run_partitioning import PartitioningPipeline


def fragment_tables(schema):
    return [sql.Identifier(schema, f"site_{site}") for site in (1, 2)]


def read_placement(conn, schema):
    with conn, conn.cursor() as cur:
        placement = {}
        for site, table in enumerate(fragment_tables(schema)):
            cur.execute(sql.SQL("SELECT source_table, tuple_key, attrs FROM {}").format(table))
            for name, key, attrs in cur:
                for attr in attrs:
                    placement.setdefault((name, key, attr), set()).add(site)
        return placement


def wait_for_ranges(conn, schema):
    deadline = perf_counter() + 120
    while perf_counter() < deadline:
        with conn, conn.cursor() as cur:
            for site, table in enumerate(fragment_tables(schema), 1):
                cur.execute(sql.SQL(
                    "SELECT replica_localities FROM [SHOW RANGES FROM TABLE {}]"
                ).format(table))
                ranges = cur.fetchall()
                if not ranges or any(localities != [f"site={site}"] for localities, in ranges):
                    break
            else:
                return
        sleep(2)
    raise RuntimeError(f"Ranges in {schema} did not reach their intended sites")


def transaction_keys(tx):
    keys = set()
    for op in tx["ops"]:
        key = op["tuple_id"]
        if isinstance(key, int):
            key = [key]
        keys.update((op["table"], json.dumps(key), attr) for attr in op["attrs"])
    return keys


def route(keys, placement):
    local = set.intersection(*(placement[key] for key in keys))
    requests = {}
    for key in keys:
        site = min(local or placement[key])
        requests.setdefault(site, set()).add(key[:2])
    return [(site, tuple(sorted(rows))) for site, rows in sorted(requests.items())]


def measure(dsn, schema, routes, clients, per_client):
    start = Barrier(clients, timeout=60)
    queries = [sql.SQL("SELECT attrs FROM {} WHERE (source_table, tuple_key) IN %s").format(table)
               for table in fragment_tables(schema)]

    def worker(worker_id):
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
            def read(requests):
                with conn:
                    for site, rows in requests:
                        cur.execute(queries[site], (rows,))
                        if len(cur.fetchall()) != len(rows):
                            raise RuntimeError("Missing fragment during replay")

            try:
                first = worker_id * per_client % len(routes)
                requests = list(islice(cycle(routes), first, first + per_client))
                for request in requests[:5]:
                    read(request)
                start.wait()
                begin = perf_counter()
                samples = []
                for request in requests:
                    sent = perf_counter()
                    read(request)
                    samples.append((perf_counter() - sent) * 1000)
                return samples, begin, perf_counter()
            except BaseException:
                start.abort()
                raise

    with ThreadPoolExecutor(max_workers=clients) as pool:
        results = list(pool.map(worker, range(clients)))
    samples = sorted(sample for elapsed, _, _ in results for sample in elapsed)
    seconds = max(end for _, _, end in results) - min(begin for _, begin, _ in results)
    return {"tps": len(samples) / seconds, "p95_ms": samples[math.ceil(.95 * len(samples)) - 1]}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--log", type=Path, required=True)
    cli.add_argument("--prefix", required=True, help="Fresh schema prefix in a scratch database")
    cli.add_argument("--training-limit", type=int, help="Cap training transactions for a smoke run")
    cli.add_argument("--replay-training", action="store_true", help="Use training requests for a smoke run")
    cli.add_argument("--clients", type=int, nargs="+", default=[4, 16])
    cli.add_argument("--transactions-per-client", type=int, default=30)
    args = cli.parse_args()
    if args.transactions_per_client < 1:
        cli.error("--transactions-per-client must be positive")
    if min(args.clients) < 1:
        cli.error("--clients must be positive")
    dsn = os.environ["TN2_DSN"]
    pipeline = PartitioningPipeline()
    transactions = pipeline.build_transaction_list(log_path=args.log)
    split = len(transactions) * 2 // 3
    training = transactions[:split]
    if args.training_limit is not None:
        if args.training_limit < 1:
            cli.error("--training-limit must be positive")
        training = training[:args.training_limit]
    if split < 1:
        cli.error("Need at least two parsed transactions")
    schemas = {f"{args.prefix}_{name}": use_bpg for name, use_bpg in [("algo5", False), ("bpg", True)]}

    with closing(psycopg2.connect(dsn)) as conn:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name IN %s",
                        (tuple(schemas),))
            if cur.fetchall():
                cli.error("Choose a fresh --prefix to avoid mixing fragments from separate runs")
        placements = {}
        for schema, use_bpg in schemas.items():
            scheme = pipeline.get_partitionscheme(training)
            result = pipeline.hybrid_partitioning(scheme, use_bpg=use_bpg)
            outcome = pipeline.data_migration(
                pipeline.build_allocation_schema(result), dsn=dsn, fragment_schema=schema,
            )
            print(json.dumps({"schema": schema, "fragments": outcome["fragments"],
                              "missing_source_rows": len(outcome["missing_source_rows"])}), flush=True)
            placements[schema] = read_placement(conn, schema)
        replay = [transaction_keys(tx) for tx in (training if args.replay_training else transactions[split:])]
        covered = [keys for keys in replay if keys and all(keys <= p.keys() for p in placements.values())]
        print(json.dumps({"training": len(training), "replay": "training" if args.replay_training else "held_out",
                          "candidates": len(replay), "covered": len(covered)}), flush=True)
        if not covered:
            raise RuntimeError("No replay transaction fully covered by both placements")
        for schema in schemas:
            wait_for_ranges(conn, schema)

    routes = {schema: [route(keys, placement) for keys in covered]
              for schema, placement in placements.items()}
    for clients in args.clients:
        runs = {schema: [] for schema in schemas}
        for rep in range(3):
            for schema in (list(schemas) if rep % 2 == 0 else reversed(schemas)):
                runs[schema].append(measure(dsn, schema, routes[schema], clients, args.transactions_per_client))
        for schema, samples in runs.items():
            print(json.dumps({"schema": schema, "clients": clients, "runs": samples,
                              "median_tps": median(sample["tps"] for sample in samples),
                              "median_p95_ms": median(sample["p95_ms"] for sample in samples),
                              "cross_site_pct": 100 * sum(len(r) > 1 for r in routes[schema]) / len(covered)}),
                  flush=True)


if __name__ == "__main__":
    main()
