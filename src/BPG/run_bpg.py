"""Dựng ma trận trọng số từ workload mới nhất và phân vùng các block bằng BPG."""
import numpy as np
import time

if __package__:
    from .build_matrix import build_matrix
    from .bpg import BregmanProximalGradient
else:
    from build_matrix import build_matrix
    from bpg import BregmanProximalGradient

def run_bpg()-> np.ndarray:
    matrix = build_matrix()
    bpg = BregmanProximalGradient(W=matrix, partitions_num=2, step_size=10000, iterations_num=100, seed=42).run()
    return bpg

if __name__ == "__main__":
    start_time = time.perf_counter()
    label_vector = run_bpg()
    print(label_vector[:20]) # 20 datablock đầu tiên nằm ở đâu
    end_time = time.perf_counter()
    elapsed_time = end_time - start_time
    print(f"Thời gian chạy: {elapsed_time:.6f} giây")
    label_map = {1: "Máy Chương", 2: "Máy Hoàng"}
    values, counts = np.unique(label_vector, return_counts=True)
    result = {label_map.get(v.item(), v.item()): c.item() for v, c in zip(values, counts)}
    print(result)
