"""
Tạo ma trận kề trọng số làm đầu vào của bpg từ datablock.json.
"""
import json
import re
from functools import lru_cache
from pathlib import Path


from scipy.sparse import csr_array
if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __package__ and "." in __package__:
    from ..min_term.com_min import observed_tables
    from ..min_term.parser import latest_log, parse_postgres_log, read_executions, read_session_executions
    from ..min_term.phorizontal import fragment_predicate
    from ..min_term.workload import bound_predicates, query_template_parser, tpcc_schema
else:
    from min_term.com_min import observed_tables
    from min_term.parser import latest_log, parse_postgres_log, read_executions, read_session_executions
    from min_term.phorizontal import fragment_predicate
    from min_term.workload import bound_predicates, query_template_parser, tpcc_schema


def collect_transaction(log_path: str) -> dict[int, str]:
    """Ánh xạ số thứ tự (từ 1) sang câu SQL tương ứng trong log PostgreSQL."""
    return dict(enumerate(parse_postgres_log(log_path), start=1))


def transaction_mapping(transactions: dict[int, str], data_blocks, *, log_path: str | Path | None = None) -> dict[int, list[int]]:
    """
    Ánh xạ ID mỗi lượt SQL sang các block khớp bộ lọc trong snapshot TPC-C.
    Phạm vi truy vấn dữ liệu giống workload.json (SELECT, UPDATE, DELETE).
    Các lệnh khác nhận danh sách rỗng.

    Nói tóm lại, nó thu về một cái dictionary:
    {
        "query": [datablock_id1, datablock_id2] -> Câu query này truy vấn tới 2 cái datablock này.
    }
    """
    if isinstance(data_blocks, (str, Path)):
        blocks_path = Path(data_blocks)
        if log_path is None:
            log_path = blocks_path.with_name("postgres.log")
        data_blocks = json.loads(blocks_path.read_text(encoding="utf-8"))
    if log_path is None:
        raise ValueError("Cần log_path khi truyền danh sách datablock.")
    log = Path(log_path)
    executions = read_executions(log)
    snapshot = json.loads(log.with_name("workload.json").read_text())
    block_ids = {(b["table"], b["predicate"]): b["block_id"] for b in data_blocks}
    rows_by_term = {}
    blocks_by_row = {}
    for table, terms, selected, _ in observed_tables(log):
        signatures = snapshot["tables"][table]["signatures"]
        rows_by_term[table] = {term: set() for term in terms}
        blocks_by_row[table] = []
        for row, signature in enumerate(signatures):
            predicate = fragment_predicate(terms, selected, signature)
            blocks_by_row[table].append(block_ids[table, predicate])
            for i in signature:
                rows_by_term[table][terms[i]].add(row)

    @lru_cache(None)
    def matching_blocks(table, predicates):
        if not predicates:
            return set(blocks_by_row[table])
        rows = set.intersection(*(rows_by_term[table][term] for term in predicates))
        return {blocks_by_row[table][row] for row in rows}

    parse_template = query_template_parser(tpcc_schema())
    result = {}
    for query_id, sql in transactions.items():
        if not 1 <= query_id <= len(executions) or executions[query_id - 1][0] != sql:
            raise ValueError(f"Query {query_id} không khớp với log {log}")
        touched = set()
        if re.match(r"(SELECT|UPDATE|DELETE)\b", sql, re.I):
            filters, reason = parse_template(sql)
            if reason:
                raise ValueError(f"Query {query_id}: {reason}")
            params = executions[query_id - 1][1]
            for table, atoms in (filters or {}).items():
                predicates = bound_predicates(atoms, params)
                touched.update(matching_blocks(table, predicates))
        result[query_id] = sorted(touched)
    return result


def _transaction_blocks(executions, mapping):
    """Gom các query theo transaction của từng phiên PostgreSQL."""
    active = {}
    for query_id, (pid, sql, _) in enumerate(executions, start=1):
        if re.match(r"(?:BEGIN|START\s+TRANSACTION)\b", sql, re.I):
            active.setdefault(pid, set())
        elif re.fullmatch(r"(?:COMMIT|END|ROLLBACK|ABORT)(?:\s+(?:WORK|TRANSACTION))?"
                          r"(?:\s+AND\s+(?:NO\s+)?CHAIN)?\s*;?", sql, re.I):
            yield active.pop(pid, set())
            if re.search(r"\bAND\s+CHAIN\b", sql, re.I):
                active[pid] = set()
        elif pid in active:
            active[pid].update(mapping[query_id])
        else:
            yield set(mapping[query_id])
    yield from active.values()


def build_adjacency_matrix(transaction_mapping: dict[int, list[int]] | dict[int, set[int]], *, num_blocks: int | None = None) -> csr_array:
    """
        Xây dựng ma trận kề có trọng số W kích thước N x N,
        N là num_blocks nếu được truyền, mặc định là block_id lớn nhất cộng 1.

        W[i, j] là số transaction truy cập cả block i và block j.

        Ví dụ:
            B1  B2  B3  B4
        B1  [   0   3   1   0 ]
        B2  [   3   0   1   0 ]
        B3  [   1   1   0   2 ]
        B4  [   0   0   2   0 ]

        B1 và B2 được truy cập cùng nhau trong 3 transaction.
        B3 và B4 được truy cập cùng nhau trong 2 transaction.
        B1 và B4 chưa từng được truy cập cùng nhau.

        Returns:
            csr_array: Ma trận kề có trọng số làm đầu vào cho BPG.
    """
    indices = []
    indptr = [0]
    for blocks in transaction_mapping.values():
        indices.extend(sorted(set(blocks)))
        indptr.append(len(indices))
    if indices and min(indices) < 0:
        raise ValueError("block_id phải là số nguyên không âm.")
    required = max(indices, default=-1) + 1
    n_blocks = required if num_blocks is None else num_blocks
    if n_blocks < required:
        raise ValueError("block_id vượt phạm vi danh mục datablock")

    # Mỗi hàng của A biểu diễn một transaction, mỗi cột biểu diễn một block.
    incidence = csr_array(([1] * len(indices), indices, indptr),
                          shape=(len(indptr) - 1, n_blocks), dtype="int64")
    weights = (incidence.T @ incidence).tocsr()
    weights.setdiag(0)
    weights.eliminate_zeros()
    return weights


def build_matrix_with_transactions(log_path: Path) -> tuple[csr_array, list[set[int]]]:
    datablock_path = log_path.with_name("datablock.json")
    datablocks = json.loads(datablock_path.read_text(encoding="utf-8"))
    transaction_dict = collect_transaction(str(log_path))
    mapping = transaction_mapping(transaction_dict, datablocks, log_path=log_path)
    transactions = [blocks for blocks in _transaction_blocks(read_session_executions(log_path), mapping) if blocks]
    matrix = build_adjacency_matrix(dict(enumerate(transactions)), num_blocks=len(datablocks))
    return matrix, transactions


def build_matrix() -> csr_array:
    matrix, _ = build_matrix_with_transactions(latest_log())
    return matrix


if __name__ == "__main__":
    matrix = build_matrix()
    for row in matrix[:10, :10].toarray():
        print(*row)
