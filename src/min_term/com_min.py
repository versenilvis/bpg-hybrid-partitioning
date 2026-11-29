"""Áp dụng thuật toán com_min để tìm ra tập vị từ tối thiểu."""

import operator
import re
from collections import defaultdict

_IDENT = r"[A-Za-z_][A-Za-z_0-9$]*"
_ATOM = re.compile(
    rf"\s*(?P<column>{_IDENT}(?:\.{_IDENT})*)\s*"
    r"(?P<op><=|>=|<>|!=|=|<|>)\s*(?P<value>[+-]?[0-9]+|'(?:[^']|'')*')\s*"
)
_OPS = {"=": operator.eq, "!=": operator.ne, "<>": operator.ne,
        "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def split_fragments(fragments, matching_rows):
    """Chia từng mảnh theo một vị từ và bỏ các mảnh rỗng."""
    result = []
    for fragment in fragments:
        for part in (fragment & matching_rows, fragment - matching_rows):
            if part:
                result.append(part)
    return result


def com_min_observed(terms, all_rows, predicate_matches, query_accesses):
    """Trong một ảnh chụp dữ liệu, query_accesses chứa tập ID hàng thỏa điều kiện của từng truy vấn."""
    terms = list(dict.fromkeys(terms))
    all_rows = set(all_rows)
    access_sets = [set(rows) for rows in query_accesses]
    matches = {term: set(predicate_matches[term]) for term in terms}
    for rows in [*matches.values(), *access_sets]:
        if not rows <= all_rows:
            raise ValueError("Row IDs must belong to the same relation snapshot.")

    # Trong một mảnh đầy đủ, mỗi truy vấn truy cập tất cả các hàng hoặc không truy cập hàng nào.
    signatures = dict.fromkeys(all_rows, 0)
    for i, rows in enumerate(access_sets):
        for row in rows:
            signatures[row] |= 1 << i

    codes = dict.fromkeys(all_rows, 0)
    for i, term in enumerate(terms):
        for row in matches[term]:
            codes[row] |= 1 << i

    def complete(mask):
        groups = {}
        for row, code in codes.items():
            key = code & mask
            if groups.setdefault(key, signatures[row]) != signatures[row]:
                return False
        return True

    mask = (1 << len(terms)) - 1
    if not complete(mask):
        raise ValueError("Even all candidate predicates cannot distinguish the query accesses.")
    for i in reversed(range(len(terms))):
        trial = mask ^ (1 << i)
        if complete(trial):
            mask = trial
    selected = [term for i, term in enumerate(terms) if mask & (1 << i)]
    return selected


def column_matches(atoms):
    """Trả về các giá trị đại diện khác NULL và tập giá trị thỏa từng vị từ của một cột."""
    values = {value for _, _, value in atoms}
    if all(isinstance(v, int) for v in values):
        # Kết quả so sánh không đổi giữa hai ngưỡng nguyên liên tiếp.
        domain = {v + delta for v in values for delta in (-1, 0, 1)}
    elif all(isinstance(v, str) for v in values):
        domain = values | {object()}  # Đại diện cho chuỗi khác tất cả các hằng chuỗi.
    else:
        raise ValueError("A column must have one consistent literal type.")
    matches = {term: {v for v in domain if _OPS[op](v, value)}
               for term, op, value in atoms}
    return domain, matches


def com_min(terms: list[str]) -> list[str]:
    """Minh họa với danh sách vị từ trên các cột độc lập, không chứa NULL.

    Hỗ trợ so sánh số nguyên và so sánh chuỗi bằng hoặc khác theo giá trị chính xác.
    Các vị từ ngoài phạm vi này được giữ nguyên. Dùng com_min_observed khi có dữ
    liệu thực tế và thông tin nhóm vị từ theo truy vấn.
    """
    by_column = defaultdict(list)
    kept = set()
    for term in dict.fromkeys(terms):
        atom = _ATOM.fullmatch(term)
        if not atom:
            kept.add(term)
            continue
        column, op, raw = atom.groups()
        value = raw[1:-1].replace("''", "'") if raw.startswith("'") else int(raw)
        if isinstance(value, str) and op not in {"=", "!=", "<>"}:
            kept.add(term)
            continue
        by_column[column.lower()].append((term, op, value))

    for atoms in by_column.values():
        domain, matches = column_matches(atoms)
        kept.update(com_min_observed(list(matches), domain, matches, matches.values()))
    return [term for term in dict.fromkeys(terms) if term in kept]


def observed_tables(log):
    """Trả về tên bảng, các vị từ được chọn và chữ ký của các mảnh quan sát được."""
    import json

    snapshot = log.with_name("workload.json")
    if not snapshot.is_file():
        from workload import collect
        _, skipped = collect(log)
        raise ValueError(
            f"Log {log.parent.name} chưa có snapshot workload.json "
            f"({skipped['missing parameters']} lượt truy vấn thiếu tham số). "
            "Chạy lại TPC-C để thu snapshot."
        )
    data = json.loads(snapshot.read_text())
    if data["skipped"]:
        import sys
        print(f"Các lượt truy vấn ngoài phạm vi: {data['skipped']}", file=sys.stderr)
    for table, record in data["tables"].items():
        terms = record["terms"]
        rows = range(len(record["signatures"]))
        matches = {term: set() for term in terms}
        for row, signature in enumerate(record["signatures"]):
            for i in signature:
                matches[terms[i]].add(row)
        accesses = [
            set.intersection(*(matches[terms[i]] for i in group)) if group else set(rows)
            for group in (query["predicates"] for query in record["queries"])
        ]
        selected = com_min_observed(terms, rows, matches, accesses)
        selected_ids = set(terms.index(term) for term in selected)
        fragments = {tuple(i for i in signature if i in selected_ids)
                     for signature in record["signatures"]}
        yield table, terms, selected, sorted(fragments)


if __name__ == "__main__":
    from parser import latest_log
    try:
        for table, terms, selected, _ in observed_tables(latest_log()):
            print(f"{table}: {len(terms)} -> {len(selected)}")
            for term in selected:
                print(f"  {term}")
    except ValueError as error:
        raise SystemExit(str(error))
