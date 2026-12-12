"""So sánh phân vùng ban đầu của BPG và NewSQL trên một log TPC-C độc lập."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from functools import lru_cache
import json
import os
from pathlib import Path
import re

import psycopg2
from psycopg2 import sql

from ..BPG.run_bpg import run_bpg
from ..min_term.com_min import observed_tables
from .partitioning import FirstPartitioning
from .run_partitioning import PartitioningPipeline


def row_key(op):
    key = op["tuple_id"]
    return (key,) if isinstance(key, int) else tuple(key)


def classify(transactions, owners):
    outcomes = []
    for tx in transactions:
        complete = tx["complete"]
        sites = set()
        for op in tx["ops"]:
            for attr in op["attrs"]:
                site = owners.get((op["table"], row_key(op), attr))
                if site is None:
                    complete = False
                else:
                    sites.add(site)
        outcomes.append("cross_site" if len(sites) > 1 else "local" if complete and sites else "unknown")
    return outcomes


def horizontal_owners(conn, training_log, transactions):
    """Tìm mảnh ngang chứa từng dòng bằng vị từ và nhãn BPG đã học từ log huấn luyện."""
    labels = run_bpg(training_log)
    requested = defaultdict(lambda: defaultdict(set))
    for tx in transactions:
        for op in tx["ops"]:
            requested[op["table"]][row_key(op)].update(op["attrs"])

    owners = {}
    offset = 0
    with conn.cursor() as cur:
        for table, terms, selected, fragments in observed_tables(training_log):
            label_by_signature = {
                tuple(terms[i] for i in signature): int(labels[offset + index])
                for index, signature in enumerate(fragments)
            }
            offset += len(fragments)
            if not requested[table]:
                continue
            cur.execute("""
                SELECT k.column_name FROM information_schema.table_constraints t
                JOIN information_schema.key_column_usage k
                  USING (constraint_catalog, constraint_schema, constraint_name,
                         table_catalog, table_schema, table_name)
                WHERE t.table_schema = 'public' AND t.table_name = %s
                  AND t.constraint_type = 'PRIMARY KEY'
                ORDER BY k.ordinal_position
            """, (table,))
            keys = [sql.Identifier(key) for key, in cur]
            if not keys:
                raise ValueError(f"No primary key for {table}")
            predicates = []
            for term in selected:
                atom = re.fullmatch(
                    r"([a-z_]\w*) (=|<>|<=|>=|<|>) ([-+]?\d+(?:\.\d+)?|'(?:[^']|'')*')", term
                )
                if atom is None:
                    raise ValueError(f"Unsupported partition predicate: {term}")
                col, op, value = atom.groups()
                literal = value[1:-1].replace("''", "'") if value.startswith("'") else Decimal(value)
                predicates.append(sql.SQL("({} {} {}) IS TRUE").format(
                    sql.Identifier(col), sql.SQL(op), sql.Literal(literal),
                ))
            cur.execute(sql.SQL("SELECT {} FROM {} WHERE ({}) IN %s").format(
                sql.SQL(", ").join(keys + predicates), sql.Identifier("public", table),
                sql.SQL(", ").join(keys),
            ), (tuple(sorted(requested[table])),))
            for row in cur:
                key = row[:len(keys)]
                signature = tuple(term for term, matches in zip(selected, row[len(keys):]) if matches)
                site = label_by_signature.get(signature)
                if site is not None:
                    for attr in requested[table][key]:
                        owners[table, key, attr] = site
    if offset != len(labels):
        raise ValueError("Datablock catalog does not match the training labels")
    return owners


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--train", type=Path, required=True)
    cli.add_argument("--holdout", type=Path, required=True)
    args = cli.parse_args()
    if args.train.samefile(args.holdout):
        cli.error("The training and holdout logs must be separate files")
    pipeline = PartitioningPipeline()
    training = pipeline.build_transaction_list(log_path=args.train)
    if not training:
        cli.error("Training log must contain transactions")

    scheme = FirstPartitioning(pipeline.get_partitionscheme(training), site_num=2).run()
    newsql = {(table, row_key(row), attr): site
              for site, tables in pipeline.build_allocation_schema(scheme).items()
              for table, rows in tables.items() for row in rows for attr in row["attrs"]}
    with closing(psycopg2.connect(os.environ["TN1_SNAPSHOT_DSN"])) as conn:
        conn.set_session(readonly=True)

        @lru_cache(None)
        def customer_ids_by_last(warehouse, district, last):
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT c_id FROM public.customer
                    WHERE c_w_id = %s AND c_d_id = %s AND c_last = %s
                """, (warehouse, district, last))
                return [customer for customer, in cur]

        holdout = pipeline.build_transaction_list(
            log_path=args.holdout, track_coverage=True, customer_ids_by_last=customer_ids_by_last,
        )
        if not holdout:
            cli.error("Holdout log must contain transactions")
        bpg = horizontal_owners(conn, args.train, holdout)
    results = {"newsql": classify(holdout, newsql), "bpg": classify(holdout, bpg)}
    paired = [pair for pair in zip(*results.values()) if "unknown" not in pair]
    print(json.dumps({"training_with_mapped_ops": len(training), "holdout": len(holdout),
                      "complete_log_transactions": sum(tx["complete"] for tx in holdout),
                      "unresolved_statements": Counter(reason for tx in holdout for reason in tx["unresolved"]),
                      "jointly_classified": len(paired)}, indent=2))
    for i, (name, outcomes) in enumerate(results.items()):
        counts = Counter(outcomes)
        print(json.dumps({"pipeline": name, "classified": counts,
                          "cross_site_pct_bounds": [
                              100 * counts["cross_site"] / len(holdout),
                              100 * (counts["cross_site"] + counts["unknown"]) / len(holdout),
                          ],
                          "cross_site_pct_paired": (
                              100 * sum(pair[i] == "cross_site" for pair in paired) / len(paired)
                              if paired else None
                          )}, indent=2))


if __name__ == "__main__":
    main()
