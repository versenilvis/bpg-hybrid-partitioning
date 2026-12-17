"""Đối chiếu mục tiêu trên W1 với những giao dịch đổi số site ở tập kiểm thử."""

import argparse
from collections import defaultdict
from itertools import combinations
import json
from pathlib import Path

from .optimize_benchbase import footprints


def graph_stats(requests, owners):
    # Mỗi lần đồng truy cập hai cột khác dòng đóng góp một đơn vị trọng số.
    # Cột có bản sao chỉ bị tách khi hai cột không có site chung.
    cut = sum(owners[x].isdisjoint(owners[y])
              for fields in requests for x, y in combinations(fields, 2) if x[:2] != y[:2])
    loads = [sum(site in owners[field] for fields in requests for field in fields) for site in (0, 1)]
    return {"cut": cut, "loads": loads}


def audit(directory, layout):
    def read(suffix):
        return json.loads((directory / f"{layout}-{suffix}.json").read_text())

    requests, source = footprints(read("tuning-ops"))
    before = {field: {site} for field, site in source.items()}
    after = defaultdict(set)
    for site, tables in read("optimized").items():
        for table, rows in tables.items():
            for row in rows:
                for attr in row["attrs"]:
                    after[table, tuple(row["tuple_id"]), attr].add(int(site))
    if before.keys() != after.keys() or any(not sites <= {0, 1} for sites in after.values()):
        raise ValueError("Phương án sau tối ưu không khớp các cột của W1")

    changes = {"one_to_two": [], "two_to_one": []}
    baseline = (read("tn1-routes")["sites"] if (directory / f"{layout}-tn1-routes.json").exists()
                else [row["data_sites"] for row in read("sites")])
    for i, (original, route) in enumerate(zip(baseline, read("tn2-routes")["sites"], strict=True), 1):
        if len(original) != len(route):
            changes["one_to_two" if len(route) == 2 else "two_to_one"].append(i)
    return {"w1_before": graph_stats(requests, before), "w1_after": graph_stats(requests, after), **changes}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directories", nargs="+", type=Path)
    for directory in cli.parse_args().directories:
        for layout in ("newsql", "bpg"):
            print(directory.name, layout, json.dumps(audit(directory, layout)))
