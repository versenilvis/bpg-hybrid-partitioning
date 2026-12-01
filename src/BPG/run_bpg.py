"""
Chạy BPG trên dữ liệu TPC-C mới nhất để tạo và lưu label_vector
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import time

import numpy as np

try:
    from .bpg import BregmanProximalGradient
    from .create_matrix import create_adjacency_matrix, extract_transactions
    from ..min_term.parser import latest_log
except ImportError:
    from bpg_partitioning.BPG.bpg import BregmanProximalGradient
    from bpg_partitioning.BPG.create_matrix import create_adjacency_matrix, extract_transactions
    from bpg_partitioning.min_term.parser import latest_log


def run_bpg(
    log_path: Path | None = None,
    site_num: int = 2,
    step_size: float = 100.0,
    iterations_num: int = 100,
    seed: int = 42,
    save: bool = True,
) -> tuple[np.ndarray, Path]:
    """Dựng ma trận W từ workload mới nhất, chạy BPG và trả về label_vector"""
    log = log_path if log_path is not None else latest_log()
    datablock = json.loads(log.with_name("datablock.json").read_text(encoding="utf-8"))
    workload_data = json.loads(log.with_name("workload.json").read_text(encoding="utf-8"))

    transactions = extract_transactions(log, workload_data)
    W = create_adjacency_matrix(len(datablock), transactions)

    label_vector = BregmanProximalGradient(
        W=W,
        partitions_num=site_num,
        step_size=step_size,
        iterations_num=iterations_num,
        seed=seed,
    ).run()

    output_path = log.with_name("label_vector.json")
    if save:
        output_path.write_text(json.dumps(label_vector.tolist()), encoding="utf-8")

    return label_vector, output_path


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sites", type=int, default=2)
    cli.add_argument("--step-size", type=float, default=100.0)
    cli.add_argument("--iterations", type=int, default=100)
    cli.add_argument("--seed", type=int, default=42)
    cli.add_argument("--log", type=Path, default=None)
    args = cli.parse_args()

    t0 = time.perf_counter()
    labels, out_path = run_bpg(
        log_path=args.log,
        site_num=args.sites,
        step_size=args.step_size,
        iterations_num=args.iterations,
        seed=args.seed,
    )
    elapsed = time.perf_counter() - t0

    counts = {f"Site {k}": v for k, v in sorted(Counter(labels.tolist()).items())}
    print(f"label_vector[:20]: {labels[:20].tolist()}")
    print(f"Phân bổ: {counts} (tổng {len(labels)} datablocks)")
    print(f"Đã lưu vào {out_path} ({elapsed:.3f}s)")
