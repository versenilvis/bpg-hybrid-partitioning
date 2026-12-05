"""Run from the repository root: python -m testing.run_new_workload."""
import argparse
import json
import subprocess
from contextlib import closing
from datetime import datetime
from pathlib import Path

import psycopg2

from src.newsql.run_partitioning import PartitioningPipeline


DB = "tpcc_bpg_testing"
DSN = f"postgresql://root@127.0.0.1:26258/{DB}?sslmode=disable"


def snapshot(cur):
    rows = {}
    for site in (1, 2):
        cur.execute(f"SELECT source_table, tuple_key, attrs FROM hybrid_fragments.site_{site}")
        for table, key, attrs in cur.fetchall():
            for attr, value in attrs.items():
                rows[site, table, key, attr] = value
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--items-per-node", type=int, default=4)
    n = parser.parse_args().items_per_node
    if n < 2:
        parser.error("at least two items per node are needed for paired reads")
    folder = Path(__file__).parent / datetime.now().strftime("workload_%Y%m%d_%H%M%S_%f")
    folder.mkdir()
    log = folder / "committed.log"
    with closing(psycopg2.connect(DSN)) as conn, conn.cursor() as cur:
        conn.autocommit = True
        before = snapshot(cur)
        cur.execute("SELECT max(i_id) FROM public.item")
        base = cur.fetchone()[0]
        # This workload accesses only public.item. Its PK is checked before logging.
        cur.execute("SHOW CONSTRAINTS FROM public.item")
        if not any("PRIMARY KEY (i_id" in str(row) for row in cur.fetchall()):
            raise ValueError("Unexpected item primary key")
        (folder / "schema.sql").write_text(
            "ALTER TABLE public.item ADD CONSTRAINT item_pkey PRIMARY KEY (i_id);")
        with log.open("w", encoding="utf-8") as trace:
            for site in (1, 2):
                first = base + (site - 1) * n + 1
                batches = []
                for index in range(n):
                    key = first + index
                    batches.append([f"INSERT INTO item (i_id,i_name,i_price,i_data,i_im_id) "
                                    f"VALUES ({key},'lab-{site}-{key}',{10 + index},'gateway-{site}',1)"])
                for index in range(n):
                    batches.append([f"SELECT i_name,i_price FROM item WHERE i_id = {key}"
                                    for key in (first + index, first + (index + 1) % n)])
                for statements in batches:
                    batch = ["BEGIN", *statements, "COMMIT"]
                    subprocess.run(["docker", "exec", f"bpg-lab-{site}", "cockroach", "sql",
                                    "--insecure", "--host=localhost:26257", "-d", DB,
                                    "-e", "; ".join(batch)], check=True, stdout=subprocess.DEVNULL)
                    for statement in batch:
                        trace.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{site}] LOG: statement: {statement}\n")
                    trace.flush()

        pipeline = PartitioningPipeline()
        transactions = pipeline.build_transaction_list(log_path=log)
        if sorted(len(tx["ops"]) for tx in transactions) != [1] * (2*n) + [2] * (2*n):
            raise ValueError("Incomplete transaction trace")
        initial = pipeline.get_partitionscheme(transactions)
        graph = initial.heat_graph
        result = pipeline.hybrid_partitioning(initial)
        allocation = pipeline.build_allocation_schema(result)
        report = pipeline.data_migration(allocation, dsn=DSN)
        if report["missing_source_rows"]:
            raise ValueError(report)
        after = snapshot(cur)
        expected = before.copy()
        for site, tables in allocation.items():
            for row in tables.get("item", []):
                key = row["tuple_id"]
                cur.execute("SELECT to_jsonb(i) FROM public.item AS i WHERE i_id=%s", (key,))
                source = cur.fetchone()[0]
                for attr in row["attrs"]:
                    expected[site + 1, "item", json.dumps([key]), attr] = source[attr]
        if after != expected:
            raise ValueError("Fragment values or pre-existing data changed unexpectedly")
        nodes = {}
        for site in (1, 2):
            cur.execute(f"SELECT replica_localities FROM [SHOW RANGES FROM TABLE hybrid_fragments.site_{site}]")
            locations = cur.fetchall()
            if not locations or any(localities != [f"site={site}"] for localities, in locations):
                raise ValueError(f"Unexpected physical placement: {locations}")
            cur.execute(f"SELECT tuple_key, attrs FROM hybrid_fragments.site_{site} "
                        "WHERE source_table='item' AND tuple_key = ANY(%s) ORDER BY tuple_key",
                        ([json.dumps([key]) for key in range(base + 1, base + 2*n + 1)],))
            nodes[site] = cur.fetchall()
        artifacts = {"transactions": transactions, "heatgraph": {"nodes": list(graph.nodes(data=True)),
                     "edges": list(graph.edges(data=True))}, "allocation": allocation, "nodes": nodes}
        for name, data in artifacts.items():
            (folder / f"{name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(folder.name, graph.number_of_nodes(), graph.number_of_edges(), report, nodes)


if __name__ == "__main__":
    main()
