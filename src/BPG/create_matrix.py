"""
Không dùng mỗi workload.json vì nó thiếu data quá, đồ thị sẽ rất thưa, không có cạnh nào nối giữa các bảng (ví dụ không biết warehouse 1 hay đi cùng district 1, customer, stock nào)
Nên dùng postgres.log + workload.json và mức transaction (mức transaction là các câu sql nằm giữa BEGIN và COMMIT)

Tạo ma trận kề trọng số làm đầu vào của bpg từ datablock.json, workload.json và postgres.log
Sau đó chạy bpg để lấy label_vector và phân tán các datablock sang các site


Đọc postgres.log -> biết Transaction T gồm các câu SQL nào.
Tra workload.json -> biết mỗi câu SQL chạm vào những block_id nào -> suy ra Transaction T chạm tập {block_id_1, block_id_2, ...}.
Đếm số lần các cặp block_id đi chung transaction -> tạo ma trận W.
Đẩy W vào BregmanProximalGradient -> lấy label_vector -> ghép với datablock.json trong Distribute.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
import json
from pathlib import Path
import re

import numpy as np
from scipy.sparse import coo_array, csr_array
from sqlglot import exp

try:
    from .bpg import BregmanProximalGradient
    from ..min_term.com_min import observed_tables
    from ..min_term.parser import latest_log
    from ..min_term.sqlgot import _parse_query
    from ..min_term.workload import conjuncts, tpcc_schema
except ImportError:
    from bpg_partitioning.BPG.bpg import BregmanProximalGradient
    from bpg_partitioning.min_term.com_min import observed_tables
    from bpg_partitioning.min_term.parser import latest_log
    from bpg_partitioning.min_term.sqlgot import _parse_query
    from bpg_partitioning.min_term.workload import conjuncts, tpcc_schema


_HEADER = re.compile(r"^(?:\d{4}-\d{2}-\d{2} .*? \[(\d+)\] )?([A-Z]+):[ \t]*(.*)$", re.S)
_PARAM = re.compile(r"\$(\d+) = (NULL|'(?:[^']|'')*')(?:, |$)")
_OP_MAP = {exp.EQ: "=", exp.NEQ: "<>", exp.LT: "<", exp.LTE: "<=", exp.GT: ">", exp.GTE: ">="}


def _read_pid_executions(log_path: Path) -> list[tuple[str | None, str, dict[str, str]]]:
    """Đọc postgres.log và giữ lại pid để gom các câu sql theo từng transaction"""
    executions: list[tuple[str | None, str, dict[str, str]]] = []
    pending: dict[str | None, dict[str, str]] = {}

    def consume(lines: list[str]) -> None:
        record = _HEADER.match("\n".join(lines))
        if record is None:
            return
        pid, level, message = record.groups()
        previous = pending.pop(pid, None)
        if level == "LOG":
            sql = re.match(r"(?:statement|execute [^:]+):\s*(.*)", message, re.S)
            if sql:
                params: dict[str, str] = {}
                executions.append((pid, sql[1].strip(), params))
                pending[pid] = params
        elif level == "DETAIL" and previous is not None and message.lower().startswith("parameters: "):
            detail = message[len("parameters: "):]
            pos = 0
            while pos < len(detail):
                match = _PARAM.match(detail, pos)
                if not match:
                    previous.clear()
                    break
                previous[match[1]] = match[2]
                pos = match.end()

    lines: list[str] = []
    with log_path.open(encoding="utf-8") as stream:
        for line in stream:
            line = line.rstrip("\r\n")
            if line.startswith("\t"):
                lines.append(line[1:])
            else:
                if lines:
                    consume(lines)
                lines = [line]
    if lines:
        consume(lines)
    return executions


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
    schema: dict[str, set[str]],
    table_index: dict[str, tuple[dict[str, int], dict[int, set[int]], set[int]]],
    template_fn,
) -> set[int]:
    """Tìm tập block_id mà một câu sql chạm tới"""
    if not re.match(r"(SELECT|UPDATE|DELETE)\b", sql, re.I):
        return set()

    filters = template_fn(sql)
    if not filters:
        return set()

    touched_blocks: set[int] = set()
    for table, atoms in filters.items():
        if table not in table_index:
            continue
        term_to_idx, term_to_blocks, all_blocks = table_index[table]

        matched_blocks: set[int] | None = None
        valid = True
        for column, op, raw in atoms:
            if raw.startswith("$"):
                if raw[1:] not in params:
                    valid = False
                    break
                raw = params[raw[1:]]
            term = f"{column} {op} {raw}"
            term_idx = term_to_idx.get(term)
            if term_idx is None:
                valid = False
                break
            blocks = term_to_blocks[term_idx]
            matched_blocks = blocks.copy() if matched_blocks is None else (matched_blocks & blocks)

        if not valid:
            continue
        if matched_blocks is None:
            matched_blocks = all_blocks
        touched_blocks.update(matched_blocks)

    return touched_blocks


def extract_transactions(log_path: Path, workload_data: dict) -> list[set[int]]:
    """Gom các câu sql trong postgres.log theo phiên BEGIN..COMMIT của từng pid

    Mỗi transaction trả về tập các block_id mà transaction đó đã truy cập
    """
    schema = tpcc_schema()
    table_index = _build_table_block_index(log_path, workload_data)

    @lru_cache(None)
    def parse_template(sql: str) -> dict[str, list[tuple[str, str, str]]] | None:
        (statement,) = _parse_query(sql)
        tables = list(statement.find_all(exp.Table))  # type: ignore
        if not any(t.name.lower() in schema and t.db in ("", "public") for t in tables):
            return None
        if (
            statement.find(exp.Subquery, exp.CTE) is not None  # type: ignore
            or any(t.db not in ("", "public") or t.name.lower() not in schema for t in tables)
            or len({t.name.lower() for t in tables}) != len(tables)
        ):
            return None

        aliases = {t.alias_or_name.lower(): t.name.lower() for t in tables}
        atoms: dict[str, list[tuple[str, str, str]]] = {table: [] for table in aliases.values()}

        def owner(column: exp.Column) -> str | None:
            matches = [
                table
                for alias, table in aliases.items()
                if (not column.table or column.table.lower() == alias)
                and column.name.lower() in schema[table]
            ]
            return matches[0] if len(matches) == 1 else None

        where = statement.args.get("where")  # type: ignore
        conditions = [where.this] if where else []  # type: ignore
        for join in statement.find_all(exp.Join):  # type: ignore
            if join.side or join.args.get("using"):
                return None
            if join.args.get("on") is not None:
                conditions.append(join.args["on"])

        for node in (part for condition in conditions for part in conjuncts(condition)):
            if not isinstance(node, tuple(_OP_MAP)):
                return None
            col, value = node.this, node.expression
            table = owner(col) if isinstance(col, exp.Column) else None
            if table is None:
                return None
            if isinstance(value, exp.Column) and owner(value) not in (None, table):
                continue
            if not isinstance(value, (exp.Parameter, exp.Literal, exp.Neg)):
                return None
            raw = value.sql(dialect="postgres")
            if not re.fullmatch(r"\$\d+|[+-]?\d+(?:\.\d+)?|'(?:[^']|'')*'", raw, re.S):
                return None
            atoms[table].append((col.name.lower(), _OP_MAP[type(node)], raw))
        return atoms

    transactions: list[set[int]] = []
    active_tx: dict[str | None, set[int]] = {}

    for pid, sql, params in _read_pid_executions(log_path):
        head = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        if head == "BEGIN":
            active_tx[pid] = set()
            continue
        if head == "COMMIT":
            blocks = active_tx.pop(pid, None)
            if blocks:
                transactions.append(blocks)
            continue
        if head == "ROLLBACK":
            active_tx.pop(pid, None)
            continue

        blocks = _extract_statement_blocks(sql, params, schema, table_index, parse_template)
        if not blocks:
            continue
        if pid in active_tx:
            active_tx[pid].update(blocks)
        else:
            transactions.append(blocks)

    return transactions


def create_adjacency_matrix(num_blocks: int, transactions: list[set[int]]) -> csr_array:
    """Xây dựng ma trận kề trọng số W (N x N) dạng thưa cho bpg

    W[i, j] là số lần datablock i và datablock j cùng xuất hiện trong một transaction
    """
    edge_weights: Counter[tuple[int, int]] = Counter()
    for blocks in transactions:
        if len(blocks) < 2:
            continue
        for u, v in combinations(sorted(blocks), 2):
            edge_weights[(u, v)] += 1

    if not edge_weights:
        return csr_array((num_blocks, num_blocks), dtype=np.float64)

    rows: list[int] = []
    cols: list[int] = []
    data: list[float] = []
    for (u, v), weight in edge_weights.items():
        w = float(weight)
        rows.extend((u, v))
        cols.extend((v, u))
        data.extend((w, w))

    return coo_array((data, (rows, cols)), shape=(num_blocks, num_blocks), dtype=np.float64).tocsr()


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
    step_size: float = 1.0,
    iterations_num: int = 50,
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
