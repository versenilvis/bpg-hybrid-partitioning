"""Run from the repository root with python -m testing.build_plan."""
import json
from pathlib import Path
from shutil import copyfile

from src.BPG.crdb_partition import build_cockroach_sql, compute_labels
from src.min_term.datablock import export_datablocks


def main():
    folder = Path(__file__).resolve().parent
    source = folder.parent / "src/result/tpcc.JU41BR7o"
    for filename in ("postgres.log", "workload.json"):
        copyfile(source / filename, folder / filename)
    log = folder / "postgres.log"
    export_datablocks(log)
    blocks, labels, weights = compute_labels("bpg", step_size=10000, seed=42, log_path=log)
    (folder / "label_vector.json").write_text(json.dumps(labels), encoding="utf-8")
    statements = build_cockroach_sql(blocks, labels, weights, warehouses=2)
    (folder / "placement.sql").write_text("\n".join(statements), encoding="utf-8")
    print({site: labels.count(site) for site in (1, 2)})


if __name__ == "__main__":
    main()
