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

if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "src.BPG"

from .bpg import BregmanProximalGradient
from .create_matrix import build_matrix_with_transactions
from ..min_term.parser import latest_log


def run_bpg(
    log_path: Path | None = None,
    site_num: int = 2,
    step_size: float = 10000.0,
    iterations_num: int = 100,
    seed: int = 42,
    save: bool = False,
) -> np.ndarray:
    """Dựng ma trận W từ workload mới nhất, chạy BPG và trả về label_vector"""
    log = log_path if log_path is not None else latest_log()
    W, _ = build_matrix_with_transactions(log)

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

    return label_vector


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sites", type=int, default=2)
    cli.add_argument("--step-size", type=float, default=10000.0)
    cli.add_argument("--iterations", type=int, default=100)
    cli.add_argument("--seed", type=int, default=42)
    cli.add_argument("--log", type=Path, default=None)
    args = cli.parse_args()

    t0 = time.perf_counter()
    log = args.log or latest_log()
    out_path = log.with_name("label_vector.json")
    labels = run_bpg(
        log_path=log,
        save=True,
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
