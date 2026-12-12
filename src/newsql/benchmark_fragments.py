"""Đo giao dịch đọc và cập nhật cột số trên các mảnh của cụm CockroachDB hai site."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
import json
import math
import os
from pathlib import Path
from random import Random
from statistics import median
from threading import Barrier
from time import perf_counter, sleep

import psycopg2
from psycopg2 import sql
from psycopg2.errors import SerializationFailure
from psycopg2.extras import execute_values

from .run_partitioning import PartitioningPipeline


def fragment_tables(schema):
    return [sql.Identifier(schema, f"site_{site}") for site in (1, 2)]


def read_placement(conn, schema):
    """Ánh xạ mỗi cột của một dòng tới những site đang chứa cột đó."""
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
        keys.update((op["table"], json.dumps(key), attr) for attr in op.get("attrs", ()))
    return keys


def transaction_writes(tx):
    writes = {}
    for op in tx["ops"]:
        key = op["tuple_id"]
        key = json.dumps([key] if isinstance(key, int) else key)
        for attr, amount in op.get("add", {}).items():
            delta = Decimal(str(amount))
            if not delta.is_finite():
                raise ValueError("A write delta must be finite")
            field = (op["table"], key, attr)
            writes[field] = writes.get(field, Decimal(0)) + delta
    return writes


def route(keys, writes, placement):
    """Ưu tiên đọc tại một site nếu đủ dữ liệu và ghi vào mọi bản sao của cột cần cập nhật."""
    local = set.intersection(*(placement[key] for key in keys)) if keys else set()
    requests = {}
    for key in keys:
        site = min(local or placement[key])
        requests.setdefault(site, set()).add(key[:2])
    updates = sorted((site, table, key, attr, amount)
                     for (table, key, attr), amount in writes.items()
                     for site in placement[table, key, attr])
    reads = [(site, tuple(sorted(rows))) for site, rows in sorted(requests.items())]
    return reads, updates


def written_rows(conn, schema, routes):
    rows_by_site = {}
    for _, updates in routes:
        for site, table, key, _, _ in updates:
            rows_by_site.setdefault(site, set()).add((table, key))
    with conn, conn.cursor() as cur:
        baseline = {}
        for site, rows in rows_by_site.items():
            cur.execute(sql.SQL("SELECT source_table, tuple_key, attrs::STRING FROM {} "
                                "WHERE (source_table, tuple_key) IN %s").format(fragment_tables(schema)[site]),
                        (tuple(sorted(rows)),))
            baseline[site] = cur.fetchall()
            if len(baseline[site]) != len(rows):
                raise RuntimeError("Missing writable fragment")
        return baseline


def reset_writes(conn, schema, baseline):
    with conn, conn.cursor() as cur:
        for site, rows in baseline.items():
            execute_values(cur, sql.SQL("""
                UPDATE {} AS dest SET attrs = original.attrs::JSONB
                FROM (VALUES %s) AS original(source_table, tuple_key, attrs)
                WHERE (dest.source_table, dest.tuple_key) = (original.source_table, original.tuple_key)
            """).format(fragment_tables(schema)[site]), rows)


def verify_write_baselines(routes, baselines):
    reference = {}
    for schema, requests in routes.items():
        rows = {(site, table, key): json.loads(attrs, parse_float=Decimal)
                for site, fragments in baselines[schema].items() for table, key, attrs in fragments}
        for _, updates in requests:
            for site, table, key, attr, _ in updates:
                value = rows[site, table, key].get(attr)
                if type(value) not in (int, Decimal):
                    raise RuntimeError(f"{schema} has no numeric value for {table}.{attr}")
                field = (table, key, attr)
                if reference.setdefault(field, value) != value:
                    raise RuntimeError(f"Layouts or replicas disagree on the initial value of {table}.{attr}")


def touched_sites(request):
    reads, writes = request
    return {site for site, _ in reads} | {write[0] for write in writes}


def measure(dsn, schema, routes, clients, per_client):
    start = Barrier(clients, timeout=60)
    queries = [sql.SQL("SELECT attrs FROM {} WHERE (source_table, tuple_key) IN %s").format(table)
               for table in fragment_tables(schema)]
    updates = [sql.SQL("""
        UPDATE {} SET attrs = attrs || jsonb_build_object(%s::STRING, (attrs ->> %s)::DECIMAL + %s)
        WHERE source_table = %s AND tuple_key = %s AND jsonb_typeof(attrs -> %s) = 'number'
    """).format(table) for table in fragment_tables(schema)]

    def worker(worker_id):
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
            jitter = Random(worker_id)

            def transact(request):
                # Đọc và ghi ở cả hai site trong cùng một giao dịch SQL.
                reads, writes = request
                for attempt in range(12):
                    try:
                        with conn:
                            for site, rows in reads:
                                cur.execute(queries[site], (rows,))
                                if len(cur.fetchall()) != len(rows):
                                    raise RuntimeError("Missing fragment during replay")
                            for site, table, key, attr, amount in writes:
                                cur.execute(updates[site], (attr, attr, amount, table, key, attr))
                                if cur.rowcount != 1:
                                    raise RuntimeError(f"Missing numeric fragment field {table}.{attr}")
                        return True, attempt
                    except SerializationFailure:
                        if attempt == 11:
                            return False, attempt
                        sleep(jitter.uniform(0, min(.25, .005 * 2 ** attempt)))

            try:
                # Chia danh sách giao dịch lần lượt cho các client để cả hai layout nhận cùng workload.
                requests = [routes[(worker_id + index * clients) % len(routes)]
                            for index in range(per_client)]
                for request in requests[:5]:
                    transact(request)
                start.wait()
                begin = perf_counter()
                samples = []
                retries = 0
                write_commits = 0
                cross_site_requests = 0
                aborted = 0
                for request in requests:
                    sent = perf_counter()
                    committed, retry_count = transact(request)
                    retries += retry_count
                    cross_site_requests += len(touched_sites(request)) > 1
                    if not committed:
                        aborted += 1
                        continue
                    samples.append((perf_counter() - sent) * 1000)
                    write_commits += bool(request[1])
                return samples, begin, perf_counter(), retries, write_commits, cross_site_requests, aborted
            except BaseException:
                start.abort()
                raise

    with ThreadPoolExecutor(max_workers=clients) as pool:
        results = list(pool.map(worker, range(clients)))
    elapsed, begins, ends, retries, writes, cross, aborted = zip(*results)
    samples = sorted(sample for client in elapsed for sample in client)
    if not samples:
        raise RuntimeError("No transaction committed during measurement")
    seconds = max(ends) - min(begins)
    requested = len(samples) + sum(aborted)
    return {"tps": len(samples) / seconds, "p95_ms": samples[math.ceil(.95 * len(samples)) - 1],
            "commits": len(samples), "write_commits": sum(writes), "retries": sum(retries),
            "aborted": sum(aborted),
            "cross_site_pct": 100 * sum(cross) / requested}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--log", type=Path, help="Build pilot layouts on a shared heat graph")
    source.add_argument("--deployed", nargs=2, metavar=("NEWSQL_SCHEMA", "BPG_SCHEMA"),
                        help="Benchmark layouts already deployed in a scratch database")
    cli.add_argument("--workload", type=Path, help='JSON transactions with "attrs" reads and "add" deltas')
    cli.add_argument("--prefix", help="Fresh schema prefix in a scratch database for --log")
    cli.add_argument("--training-limit", type=int, help="Cap training transactions for a smoke run")
    cli.add_argument("--replay-training", action="store_true", help="Use training requests for a smoke run")
    cli.add_argument("--clients", type=int, nargs="+", default=[4, 16])
    cli.add_argument("--transactions-per-client", type=int, default=30)
    args = cli.parse_args()
    if args.transactions_per_client < 1:
        cli.error("--transactions-per-client must be positive")
    if min(args.clients) < 1:
        cli.error("--clients must be positive")
    if args.deployed:
        if not args.workload or len(set(args.deployed)) != 2:
            cli.error("--deployed requires two different schemas and --workload")
    elif not args.prefix:
        cli.error("--log requires --prefix")

    dsn = os.environ["TN2_DSN"]
    pipeline = PartitioningPipeline()
    replay = json.loads(args.workload.read_text()) if args.workload else None
    training = []
    if args.deployed:
        schemas = args.deployed
    else:
        transactions = pipeline.build_transaction_list(log_path=args.log)
        split = len(transactions) * 2 // 3
        if split < 1:
            cli.error("Need at least two parsed transactions")
        training = transactions[:split]
        if args.training_limit is not None:
            if args.training_limit < 1:
                cli.error("--training-limit must be positive")
            training = training[:args.training_limit]
        if replay is None:
            replay = training if args.replay_training else transactions[split:]
        schemas = [f"{args.prefix}_algo5", f"{args.prefix}_bpg"]

    with closing(psycopg2.connect(dsn)) as conn:
        if training:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name IN %s",
                            (tuple(schemas),))
                if cur.fetchall():
                    cli.error("Choose a fresh --prefix to avoid mixing fragments from separate runs")
            for schema, use_bpg in zip(schemas, (False, True)):
                scheme = pipeline.get_partitionscheme(training)
                result = pipeline.hybrid_partitioning(scheme, use_bpg=use_bpg)
                outcome = pipeline.data_migration(
                    pipeline.build_allocation_schema(result), dsn=dsn, fragment_schema=schema,
                )
                print(json.dumps({"schema": schema, "fragments": outcome["fragments"],
                                  "missing_source_rows": len(outcome["missing_source_rows"])}), flush=True)

        placements = {schema: read_placement(conn, schema) for schema in schemas}
        requests = [(transaction_keys(tx), transaction_writes(tx)) for tx in replay]
        covered = [(keys, writes) for keys, writes in requests
                   if (keys or writes) and all((keys | writes.keys()) <= p.keys() for p in placements.values())]
        print(json.dumps({"training": len(training), "candidates": len(requests), "covered": len(covered),
                          "write_transactions": sum(bool(writes) for _, writes in covered)}), flush=True)
        if args.workload and len(covered) != len(requests):
            raise RuntimeError("Workload is not fully covered by both layouts")
        if not covered:
            raise RuntimeError("No replay transaction fully covered by both placements")
        for schema in schemas:
            wait_for_ranges(conn, schema)
        routes = {schema: [route(keys, writes, placement) for keys, writes in covered]
                  for schema, placement in placements.items()}
        baselines = {schema: written_rows(conn, schema, runs) for schema, runs in routes.items()}
        verify_write_baselines(routes, baselines)

        for clients in args.clients:
            runs = {schema: [] for schema in schemas}
            for rep in range(3):
                for schema in (schemas if rep % 2 == 0 else reversed(schemas)):
                    try:
                        runs[schema].append(measure(dsn, schema, routes[schema], clients,
                                                    args.transactions_per_client))
                    finally:
                        # Bắt đầu lượt sau với cùng giá trị dữ liệu như lúc chưa chạy.
                        reset_writes(conn, schema, baselines[schema])
            for schema, samples in runs.items():
                print(json.dumps({"schema": schema, "clients": clients, "runs": samples,
                                  "median_tps": median(sample["tps"] for sample in samples),
                                  "median_p95_ms": median(sample["p95_ms"] for sample in samples),
                                  "median_cross_site_pct": median(sample["cross_site_pct"] for sample in samples)}),
                      flush=True)


if __name__ == "__main__":
    main()
