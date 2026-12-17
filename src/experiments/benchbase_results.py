"""Tính TPS và p95 từ mẫu BenchBase đã commit trong khoảng đo."""

import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
import re
from statistics import median
from xml.etree import ElementTree as ET


def read_results(log):
    text = log.read_text()
    result_paths = re.findall(r"^Log giao dịch: (.+)$", text, re.M)
    if len(result_paths) != 1:
        raise ValueError(f"Không có thư mục kết quả duy nhất trong {log}")
    summary_file, = Path(result_paths[0]).glob("*.summary.json")
    summary = json.loads(summary_file.read_text())
    raw_file = summary_file.with_name(summary_file.name.replace(".summary.json", ".raw.csv"))
    config_file = summary_file.with_name(summary_file.name.replace(".summary.json", ".config.xml"))
    config = ET.parse(config_file)
    protocol = {
        "clients": int(config.findtext(".//terminals")),
        "seed": int(config.findtext(".//randomSeed")),
        "warmup_seconds": int(config.findtext(".//work/warmup")),
        "measure_seconds": int(config.findtext(".//work/time")),
        "rate": config.findtext(".//work/rate"),
        "weights": [float(value) for value in config.findtext(".//work/weights").split(",")],
    }
    with raw_file.open() as stream:
        reader = csv.DictReader(stream)
        if not {"Transaction Name", "Latency (microseconds)"}.issubset(reader.fieldnames or ()):
            raise ValueError("File mẫu BenchBase thiếu tiêu đề")
        rows = list(reader)
    elapsed = summary["Elapsed Time (nanoseconds)"] / 1e9
    if len(rows) != summary["Measured Requests"] or elapsed <= 0:
        raise ValueError("Số mẫu commit hoặc thời gian đo không hợp lệ")
    # Khi quá tải, cả lượt có thể không ghi nhận được giao dịch nào.
    # Chỉ chấp nhận 0 TPS khi BenchBase thực sự chạy đủ thời gian và kết thúc.
    if not rows and (summary.get("Final State") != "EXIT" or
                     summary.get("Throughput (requests/second)") != 0 or
                     elapsed + 0.001 < protocol["measure_seconds"] or
                     "Warmup complete, starting measurements." not in text or
                     "Waiting for all terminals to finish" not in text):
        raise ValueError("Không đủ bằng chứng BenchBase đã hoàn tất lượt đo không có mẫu")
    latencies = sorted(int(row["Latency (microseconds)"]) / 1000 for row in rows)
    clean = re.sub(r"\x1b\[[0-9;]*m", "", text)
    histogram = re.search(r"Unexpected SQL Errors:\s*(.*?)\n\s*Unknown Status Transactions:", clean, re.S)
    if histogram is None:
        raise ValueError("Thiếu thông tin lỗi giao dịch")
    errors = sum(map(int, re.findall(r"\[\s*(\d+)\s*\]", histogram[1])))
    return {"committed": len(rows), "elapsed_s": elapsed, "tps": len(rows) / elapsed,
            "p95_ms": latencies[math.ceil(.95 * len(rows)) - 1] if rows else None,
            "unexpected_errors": errors,
            "transaction_types": dict(Counter(row["Transaction Name"] for row in rows)),
            "protocol": protocol,
            "raw_samples": str(raw_file)}


def validate_protocol(run):
    expected = {"clients": run["clients"], "seed": 900 + run["repeat"], "warmup_seconds": 10,
                "measure_seconds": 45, "rate": "unlimited", "weights": [45.0, 43.0, 4.0, 4.0, 4.0]}
    if run["protocol"] != expected:
        raise ValueError(f"Cấu hình BenchBase khác lịch đo TN2: {run['protocol']}")


def summarize(directory, client_counts=(4, 16)):
    """Đối chiếu tập kiểm thử và kiểm tra các lượt từ dữ liệu thô trước khi tổng hợp."""
    directory = Path(directory)
    validation = json.loads((directory / "tn1-validation.json").read_text())
    count = validation["transactions"]
    if count < 1 or validation["different_results"]:
        raise ValueError("Hai phương án TN1 chưa cho cùng kết quả SQL")
    base_counts = json.loads((directory / "tn2-initial-counts-audit.json").read_text())
    allocation = json.loads((directory / "tn2-materialization-audit.json").read_text())
    data = {}
    raw_files = set()
    for layout in ("newsql", "bpg"):
        snapshot = {"tables": base_counts[f"tpcc_initial_tn2_final_{layout}"],
                    "fragments": {site: details["fragments"]
                                  for site, details in allocation[layout]["sites"].items()}}
        # Giữ khả năng kiểm tra lại các đợt cũ vốn chỉ có dấu vết KV của TN1.
        gateway = directory / f"{layout}-tn1-routes.json"
        if gateway.exists():
            before = json.loads(gateway.read_text())
            sites_before = before["sites"]
            if before["transactions"] != count or before["cross_site"] != sites_before.count([1, 2]):
                raise ValueError(f"Sai số giao dịch trong kết quả TN1 của {layout}")
        else:
            sites_before = [r["data_sites"] for r in json.loads((directory / f"{layout}-sites.json").read_text())]
        after = json.loads((directory / f"{layout}-tn2-routes.json").read_text())
        samples = (sites_before, after["sites"])
        if any(len(sites) != count or any(site not in ([1], [2], [1, 2]) for site in sites) for sites in samples):
            raise ValueError(f"Thiếu hoặc sai dấu vết site của {layout}")
        cross_before, cross_after = (sum(len(present) == 2 for present in sites) for sites in samples)
        if after["transactions"] != count or after["cross_site"] != cross_after:
            raise ValueError(f"Sai số giao dịch trong kết quả TN2 của {layout}")
        timed = {}
        for clients in client_counts:
            runs = []
            for repeat in (1, 2, 3):
                prefix = directory / f"tn2-{layout}_{clients}_{repeat}"
                deployed = json.loads(prefix.with_name(prefix.name + "-snapshot-audit.json").read_text())
                if deployed != snapshot:
                    raise ValueError(f"Bản sao dùng cho lượt {prefix.name} khác snapshot TN2")
                expected = {"layout": layout, "clients": clients, "repeat": repeat,
                            **read_results(prefix.with_name(prefix.name + "-benchbase.log"))}
                actual = json.loads(prefix.with_suffix(".json").read_text())
                if expected != actual or actual["unexpected_errors"] or actual["raw_samples"] in raw_files:
                    raise ValueError(f"Lượt đo {prefix.name} có lỗi hoặc chưa khớp dữ liệu thô")
                validate_protocol(actual)
                raw_files.add(actual["raw_samples"])
                runs.append(actual)
            p95 = [run["p95_ms"] for run in runs]
            timed[clients] = {"tps": median(run["tps"] for run in runs),
                              "p95_ms": median(p95) if None not in p95 else None, "runs": runs}
        data[layout] = {"transactions": count, "tn1_cross_site": cross_before,
                        "tn2_cross_site": cross_after, "timed": timed}
    return data


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("log", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("layout", choices=("newsql", "bpg"))
    cli.add_argument("clients", type=int, choices=(4, 8, 16))
    cli.add_argument("repeat", type=int, choices=(1, 2, 3))
    args = cli.parse_args()
    result = {"layout": args.layout, "clients": args.clients, "repeat": args.repeat, **read_results(args.log)}
    validate_protocol(result)
    if result["unexpected_errors"]:
        raise RuntimeError(f"Lượt đo có lỗi SQL ngoài dự kiến: {result}")
    temporary = args.output.with_suffix(".tmp")
    temporary.write_text(json.dumps(result))
    temporary.replace(args.output)
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
