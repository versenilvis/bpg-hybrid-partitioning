"""Sinh điều kiện phân mảnh ngang cho từng quan hệ của workload PostgreSQL."""

import argparse
from collections import defaultdict
from itertools import product


try:
    from .com_min import _ATOM, column_matches, com_min, observed_tables
    from .parser import latest_log
except ImportError:
    from com_min import _ATOM, column_matches, com_min, observed_tables
    from parser import latest_log


def phorizontal(terms: list[str]) -> list[str]:
    """Sinh các vị từ tối tiểu khả thi cho một quan hệ có các cột độc lập, không chứa NULL."""
    columns = defaultdict(list)
    for term in com_min(terms):
        atom = _ATOM.fullmatch(term)
        if atom is None:
            raise ValueError(f"Cần vị từ dạng cột OP hằng số: {term}")
        column, op, raw = atom.groups()
        value = raw[1:-1].replace("''", "'") if raw.startswith("'") else int(raw)
        if isinstance(value, str) and op not in {"=", "!=", "<>"}:
            raise ValueError(f"Cần collation để so sánh thứ tự chuỗi: {term}")
        columns[column.lower()].append((term, op, value))

    patterns = []
    for atoms in columns.values():
        domain, matches = column_matches(atoms)
        signatures = {tuple(v in rows for rows in matches.values()) for v in domain}
        patterns.append([
            " AND ".join(f"({term})" if flag else f"NOT ({term})"
                         for term, flag in zip(matches, signature))
            for signature in sorted(signatures, reverse=True)
        ])

    return [" AND ".join(parts) or "TRUE" for parts in product(*patterns)]


def fragment_predicate(terms, selected, signature) -> str:
    """Ghép các vị từ thành điều kiện SQL của một mảnh quan sát được."""
    positive = {terms[i] for i in signature}
    return " AND ".join(
        f"({term}) IS {'TRUE' if term in positive else 'NOT TRUE'}"
        for term in selected
    ) or "TRUE"


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("table", nargs="?", help="Tên bảng khi nhập vị từ trực tiếp")
    cli.add_argument("terms", nargs="*", help="Vị từ có hằng số của bảng đã chọn")
    cli.add_argument("--detail", action="store_true", help="In điều kiện của từng mảnh")
    args = cli.parse_args()
    try:
        if args.table:
            conditions = phorizontal(args.terms)
            print(f"{args.table}: {len(conditions)} mảnh")
            if args.detail:
                for index, condition in enumerate(conditions, start=1):
                    print(f"  F{index}: {condition}")
        else:
            total = 0
            print(f"{'Bảng':<16} {'Vị từ giữ lại':>14} {'Số mảnh':>10}")
            for table, terms, selected, fragments in observed_tables(latest_log()):
                total += len(fragments)
                print(f"{table:<16} {len(selected):>14} {len(fragments):>10}")
                if not args.detail:
                    continue
                for index, signature in enumerate(fragments, start=1):
                    condition = fragment_predicate(terms, selected, signature)
                    print(f"{table}.F{index}: {condition}")
            print(f"Tổng số mảnh: {total}")
    except (ValueError, OSError) as error:
        cli.exit(1, f"{error}\n")
