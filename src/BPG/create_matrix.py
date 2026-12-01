"""
Tạo ma trận kề trọng số làm đầu vào của bpg từ datablock.json, workload.json và postgres.log
Sau đó chạy bpg để lấy label_vector và phân tán các datablock sang các site
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re

import numpy as np
from scipy.sparse import csr_array

try:
    from .bpg import BregmanProximalGradient
    from ..min_term.com_min import observed_tables
    from ..min_term.parser import latest_log, read_session_executions
    from ..min_term.workload import bound_predicates, query_template_parser, tpcc_schema
except ImportError:
    from bpg_partitioning.BPG.bpg import BregmanProximalGradient
    from bpg_partitioning.min_term.com_min import observed_tables
    from bpg_partitioning.min_term.parser import latest_log, read_session_executions
    from bpg_partitioning.min_term.workload import bound_predicates, query_template_parser, tpcc_schema


_TX_BEGIN = re.compile(r"(?:BEGIN|START\s+TRANSACTION)\b", re.I)
_TX_END = re.compile(
    r"(?:COMMIT|END|ROLLBACK|ABORT)(?:\s+(?:WORK|TRANSACTION))?"
    r"(?:\s+AND\s+(?:NO\s+)?CHAIN)?\s*;?",
    re.I,
)


def _build_table_block_index(
    log_path: Path, workload_data: dict
) -> dict[str, tuple[dict[str, int], dict[int, set[int]], set[int]]]:
    """Tạo bảng tra nhanh từ tập vị từ của câu sql sang các block_id tương ứng

    Trả về dict theo tên bảng gồm:
    - term_to_idx: ánh xạ chuỗi vị từ -> chỉ số vị từ trong workload.json
    - term_to_blocks: ánh xạ chỉ số vị từ -> tập block_id có vị từ đó đúng
    - all_blocks: toàn bộ block_id của bảng
    """
    index: dict[str, tuple[dict[str, int], dict[int, set[int]], set[int]]] = {}
    block_offset = 0

    for table, terms, selected, fragments in observed_tables(log_path):
        frag_to_block = {frag: block_offset + i for i, frag in enumerate(fragments)}
        all_blocks = set(frag_to_block.values())
        block_offset += len(fragments)

        term_to_idx = {term: i for i, term in enumerate(terms)}
        selected_ids = {term_to_idx[term] for term in selected}
        term_to_blocks: dict[int, set[int]] = {i: set() for i in range(len(terms))}

        # dùng lại signatures thực tế đã chụp trong workload.json để biết vị từ nào thuộc mảnh nào
        for raw_sig in workload_data["tables"][table]["signatures"]:
            frag_sig = tuple(i for i in raw_sig if i in selected_ids)
            block_id = frag_to_block.get(frag_sig)
            if block_id is None:
                continue
            for term_idx in raw_sig:
                term_to_blocks[term_idx].add(block_id)

        index[table] = (term_to_idx, term_to_blocks, all_blocks)

    return index


def _extract_statement_blocks(
    sql: str,
    params: dict[str, str],
    table_index: dict[str, tuple[dict[str, int], dict[int, set[int]], set[int]]],
    template_fn,
) -> set[int]:
    """Tìm tập block_id mà một câu sql chạm tới"""
    if not re.match(r"(SELECT|UPDATE|DELETE)\b", sql, re.I):
        return set()

    filters, _ = template_fn(sql)
    if not filters:
        return set()

    touched_blocks: set[int] = set()
    for table, atoms in filters.items():
        if table not in table_index:
            continue
        term_to_idx, term_to_blocks, all_blocks = table_index[table]

        try:
            predicates = bound_predicates(atoms, params)
        except KeyError:
            continue

        matched_blocks: set[int] | None = None
        for term in predicates:
            term_idx = term_to_idx.get(term)
            if term_idx is None:
                matched_blocks = set()
                break
            blocks = term_to_blocks[term_idx]
            matched_blocks = blocks.copy() if matched_blocks is None else (matched_blocks & blocks)

        if matched_blocks is None:
            matched_blocks = all_blocks
        touched_blocks.update(matched_blocks)

    return touched_blocks


def extract_transactions(log_path: Path, workload_data: dict) -> list[set[int]]:
    """Gom các câu sql trong postgres.log theo phiên BEGIN..COMMIT của từng pid

    Mỗi transaction trả về tập các block_id mà transaction đó đã truy cập
    """
    table_index = _build_table_block_index(log_path, workload_data)
    parse_template = query_template_parser(tpcc_schema())

    transactions: list[set[int]] = []
    active_tx: dict[str | None, set[int]] = {}

    for pid, sql, params in read_session_executions(log_path):
        if _TX_BEGIN.match(sql):
            active_tx.setdefault(pid, set())
            continue
        if _TX_END.fullmatch(sql):
            blocks = active_tx.pop(pid, None)
            is_rollback = bool(re.match(r"(?:ROLLBACK|ABORT)\b", sql, re.I))
            if blocks and not is_rollback:
                transactions.append(blocks)
            if re.search(r"\bAND\s+CHAIN\b", sql, re.I):
                active_tx[pid] = set()
            continue

        blocks = _extract_statement_blocks(sql, params, table_index, parse_template)
        if not blocks:
            continue
        if pid in active_tx:
            active_tx[pid].update(blocks)
        else:
            transactions.append(blocks)

    return transactions


def create_adjacency_matrix(num_blocks: int, transactions: list[set[int]]) -> csr_array:
    """Xây dựng ma trận kề trọng số W (N x N) dạng thưa cho bpg

    Mỗi hàng của ma trận liên thuộc A là một transaction, mỗi cột là một block_id
    Tích A^T @ A (bỏ đường chéo chính) cho ra W[i, j] là số transaction cùng chạm i và j
    """
    indices: list[int] = []
    indptr: list[int] = [0]
    for blocks in transactions:
        if len(blocks) < 2:
            continue
        indices.extend(sorted(blocks))
        indptr.append(len(indices))

    if len(indptr) == 1:
        return csr_array((num_blocks, num_blocks), dtype=np.float64)

    incidence = csr_array(
        ([1.0] * len(indices), indices, indptr),
        shape=(len(indptr) - 1, num_blocks),
        dtype=np.float64,
    )
    weights = (incidence.T @ incidence).tocsr()
    weights.setdiag(0.0)
    weights.eliminate_zeros()
    return weights


@dataclass
class Distribute:
    """Lấy kết quả từ bpg và phân tán các datablock sang các máy khác nhau"""

    datablock: list[dict]
    label_vector: np.ndarray

    def datablock_mapping(self) -> dict[int, list[dict]]:
        """Map lại danh sách datablock theo từng nhãn phân hoạch trong label_vector"""
        if len(self.datablock) != len(self.label_vector):
            raise ValueError(
                f"Số datablock ({len(self.datablock)}) không khớp độ dài label_vector ({len(self.label_vector)})"
            )

        partition_scheme: dict[int, list[dict]] = {}
        for block, label in zip(self.datablock, self.label_vector):
            site_id = int(label)
            partition_scheme.setdefault(site_id, []).append(block)
        return partition_scheme

    def distribute(self) -> dict[int, list[dict]]:
        """Phân tán datablock dựa trên label_vector và in thống kê gọn theo từng máy"""
        scheme = self.datablock_mapping()
        for site_id, blocks in sorted(scheme.items()):
            table_counts = Counter(block["table"] for block in blocks)
            print(f"Site {site_id}: {len(blocks)} datablocks | {dict(table_counts)}")
        return scheme


def run_bpg_from_log(
    log_path: Path | None = None,
    site_num: int = 2,
    step_size: float = 100.0,
    iterations_num: int = 200,
    seed: int = 42,
) -> tuple[csr_array, np.ndarray, dict[int, list[dict]]]:
    """Chạy trọn luồng tạo ma trận W -> BPG -> Distribute từ thư mục kết quả mới nhất"""
    log = log_path if log_path is not None else latest_log()
    datablock_path = log.with_name("datablock.json")
    workload_path = log.with_name("workload.json")

    datablock = json.loads(datablock_path.read_text(encoding="utf-8"))
    workload_data = json.loads(workload_path.read_text(encoding="utf-8"))

    transactions = extract_transactions(log, workload_data)
    W = create_adjacency_matrix(len(datablock), transactions)

    solver = BregmanProximalGradient(
        W=W,
        partitions_num=site_num,
        step_size=step_size,
        iterations_num=iterations_num,
        seed=seed,
    )
    label_vector = solver.run()

    distributor = Distribute(datablock=datablock, label_vector=label_vector)
    scheme = distributor.distribute()
    return W, label_vector, scheme


if __name__ == "__main__":
    W, labels, _ = run_bpg_from_log(site_num=2)
    print(f"W shape: {W.shape}, nnz: {W.nnz}, labels shape: {labels.shape}")
