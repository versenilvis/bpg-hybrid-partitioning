"""Chạy các cặp W0/W1 trên một chuỗi giao dịch TPC-C chung."""
import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

import psycopg2
from psycopg2 import sql

from .benchbase_results import summarize
from .elapsed import finish
from .place_initial_tpcc import TABLES
from .prepare_benchbase_tn1 import prepare
from .replay_benchbase import captured_transactions, run_comparison

ROOT = Path(os.environ.get("TPCC_MATRIX_DIR", "src/result/tpcc_matrix")).resolve()
LAYOUTS = ("newsql", "bpg")
TN2 = ("bash", "src/scripts/benchbase_tn2.sh")


def save(path, content):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=2))
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text())


def status(message):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    print(line, flush=True)
    save(ROOT / "status.txt", line + "\n")


def command(*args, **env):
    subprocess.run(args, env={**os.environ, **env}, check=True, timeout=7200)


def retry(name, operation):
    for attempt in range(3):
        try:
            status(f"{name} · lần thử {attempt + 1}")
            return operation()
        except (subprocess.SubprocessError, psycopg2.Error, RuntimeError) as exc:
            if attempt == 2:
                raise
            print(f"{name}: {exc}", flush=True)
            time.sleep(10 * (attempt + 1))


def dsn(db):
    return f"postgresql://root@{os.environ['CRDB_LOCAL_IP']}:26257/{db}?sslmode=disable"


def restore(db):
    with closing(psycopg2.connect(dsn("defaultdb"))) as conn, conn.cursor() as cur:
        conn.autocommit = True
        cur.execute("RESTORE DATABASE tpcc FROM LATEST IN 'nodelocal://1/tpcc_clean' WITH new_db_name = %s", (db,))
        if cur.fetchone()[1] != "succeeded":
            raise RuntimeError(f"Không khôi phục được {db}")
    return dsn(db)


def collect(total):
    manifest = ROOT / "captures.json"
    if manifest.exists():
        logs = read(manifest)
    else:
        logs = []
    transactions = [tx for log in logs for tx in captured_transactions(Path(log))]
    if logs and len(transactions) < total:
        raise ValueError("Log đã lưu không còn đủ giao dịch cho đợt đo này")
    if len(transactions) < total:
        db = "tpcc_initial_capture_" + secrets.token_hex(5)
        restore(db)
        logs, transactions = [], []
        for index in range(10):
            output = ROOT / f"{db}-{index}.log"
            duration = max(25, min(300, total - len(transactions)))
            with output.open("w") as stream:
                subprocess.run(["bash", "src/scripts/crdb_tpcc.sh", "capture", db], check=True,
                               env={**os.environ, "TPCC_SAMPLE_DURATION": str(duration), "TPCC_SAMPLE_RATE": "4"},
                               stdout=stream, stderr=subprocess.STDOUT, timeout=duration + 240)
            log, = re.findall(r"^Log SQL: (.+)$", output.read_text(), re.M)
            logs.append(log)
            transactions.extend(captured_transactions(Path(log)))
            print(f"Đã thu {len(transactions)}/{total} giao dịch.", flush=True)
            if len(transactions) >= total:
                save(manifest, logs)
                break
        else:
            raise RuntimeError("Thiếu giao dịch sau 10 lần thu log")
    selected = transactions[:total]
    fingerprint = hashlib.sha256(json.dumps(selected).encode()).hexdigest()
    checksum = ROOT / "workload.sha256"
    if checksum.exists() and checksum.read_text() != fingerprint:
        raise ValueError("Log đầu vào khác đợt đo đã lưu")
    save(checksum, fingerprint)
    return logs, selected


def initial(w0, history, tuning, tests):
    checkpoint = ROOT / f"initial-{w0}.json"
    if checkpoint.exists():
        return ROOT / read(checkpoint)["directory"]
    token = secrets.token_hex(5)
    directory = ROOT / f"initial-{w0}-{token}"
    directory.mkdir()
    for layout in LAYOUTS:
        os.environ[f"TN1_{layout.upper()}_DSN"] = restore(f"tpcc_initial_tn1_final_{token}_{layout}")
    os.environ["TPCC_CAPTURE_DSN"] = os.environ["TN1_NEWSQL_DSN"]
    prepare(history, directory / "train", w0)

    def place(layout):
        command(sys.executable, "-Bu", "-m", "src.experiments.place_initial_tpcc",
                "--train", directory / "train/postgres.log", "--algo", layout,
                INITIAL_TPCC_DSN=os.environ[f"TN1_{layout.upper()}_DSN"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(place, LAYOUTS))
    run_comparison(directory, tuning, tests, "tpcc_preopt_" + token)
    save(checkpoint, {"directory": directory.name})
    return directory


def audit(directory, layout, tag):
    with closing(psycopg2.connect(dsn(f"tpcc_initial_tn2_final_{tag}{layout}"))) as conn, conn.cursor() as cur:
        counts = {}
        for table in TABLES:
            cur.execute(sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(table)))
            counts[table] = cur.fetchone()[0]
        allocation = read(directory / f"{layout}-optimized.json")
        sites = {}
        for site in (1, 2):
            cur.execute(sql.SQL("SELECT source_table, tuple_key, attrs FROM tpcc_fragments.{}")
                        .format(sql.Identifier(f"site_{site}")))
            actual = {(table, tuple(json.loads(key))): sorted(attrs) for table, key, attrs in cur}
            expected = {}
            for table, groups in allocation[str(site - 1)].items():
                for group in groups:
                    key = group["tuple_id"]
                    expected[table, tuple(key) if isinstance(key, list) else (key,)] = sorted(group["attrs"])
            if actual != expected:
                raise RuntimeError(f"Mảnh triển khai sai ở {layout} site {site}")
            sites[str(site)] = {"fragments": len(actual)}
    return counts, {"sites": sites}


def setup(directory, source, w1, logs):
    checkpoint = directory / "ready.json"
    if checkpoint.exists():
        # Các đợt đầu lưu trực tiếp mã bản sao dạng văn bản.
        raw = checkpoint.read_text().strip()
        tag = raw if re.fullmatch(r"[0-9a-f]{10}_", raw) else read(checkpoint)["tag"]
        if not re.fullmatch(r"[0-9a-f]{10}_", tag):
            raise ValueError(f"Mã bản sao không hợp lệ trong {checkpoint}")
        return tag
    save(directory / "captures.txt", "".join(f"{path}\n" for path in logs))
    for name in ["tn1-validation.json", *[f"{layout}-{suffix}.json" for layout in LAYOUTS
                                         for suffix in ("baseline", "sites")]]:
        save(directory / name, read(source / name))
    for layout in LAYOUTS:
        name = f"{layout}-tuning-ops.json"
        save(directory / name, read(source / name)[-w1:])
    command(sys.executable, "-Bu", "-m", "src.experiments.optimize_benchbase", "--output", directory)
    tag = secrets.token_hex(5) + "_"
    tables, fragments = {}, {}
    for layout in LAYOUTS:
        command(*TN2, "prepare", layout, TPCC_RUN_TAG=tag)
        counts, fragments[layout] = audit(directory, layout, tag)
        tables[f"tpcc_initial_tn2_final_{layout}"] = counts
    if tables["tpcc_initial_tn2_final_newsql"] != tables["tpcc_initial_tn2_final_bpg"]:
        raise RuntimeError("Số dòng hai pipeline khác nhau")
    save(directory / "tn2-initial-counts-audit.json", tables)
    save(directory / "tn2-materialization-audit.json", fragments)
    save(checkpoint, {"tag": tag})
    return tag


def report(pairs, clients, test_count):
    def latency(result):
        if any(run["committed"] < 20 for run in result["runs"]):
            return "-"
        return f"{result['p95_ms']/1000:.2f}"

    missing = []
    lines = ["# Kết quả TPC-C trên hai site", "",
             f"Cùng {test_count} giao dịch kiểm thử. TPS và p95 là trung vị của ba lượt.", "",
             "## Giao dịch liên máy (%)", "",
             "Cả hai giai đoạn đếm site dữ liệu do cùng gateway ghi nhận. "
             "Chỉ số này không đo số gói tin hay các lần đọc chỉ mục.", "",
             "| W0 | W1 | TN1 NewSQL | TN1 BPG | TN2 NewSQL | TN2 BPG |", "|---:|---:|---:|---:|---:|---:|"]
    timing = ["", "## Hiệu năng sau tối ưu", "",
              "| W0 | W1 | Client | p95 NewSQL (s) | p95 BPG (s) | TPS NewSQL | TPS BPG |",
              "|---:|---:|---:|---:|---:|---:|---:|"]
    for w0, w1 in pairs:
        result = ROOT / f"w{w0}_{w1}" / "tn2-verified-results.json"
        if not result.exists():
            continue
        data = read(result)
        ratios = [100 * data[k][stage + "_cross_site"] / test_count for stage in ("tn1", "tn2") for k in LAYOUTS]
        lines.append(f"| {w0} | {w1} | " + " | ".join(f"{x:.2f}" for x in ratios) + " |")
        for client in clients:
            left, right = [data[k]["timed"][str(client)] for k in LAYOUTS]
            timing.append(f"| {w0} | {w1} | {client} | {latency(left)} | {latency(right)} "
                          f"| {left['tps']:.3f} | {right['tps']:.3f} |")
            for layout, result in zip(LAYOUTS, (left, right)):
                for run in result["runs"]:
                    if run["committed"] < 20:
                        missing.append(f"- W0={w0}, W1={w1}, {layout}, {client} client, "
                                       f"lượt {run['repeat']} có {run['committed']} mẫu")
    if missing:
        timing.extend(["", "Dấu - nghĩa là có lượt dưới 20 mẫu, khi đó p95 chính là giá trị lớn nhất. "
                       "TPS vẫn tính cả các lượt 0 mẫu.", "", *missing])
    save(ROOT / "report.md", "\n".join(lines + timing) + "\n")


def run_trials(directory, clients, label):
    started = time.monotonic()
    completed = 0
    schedule = [(layout, client, repeat) for client in clients for repeat in (1, 2, 3)
                for layout in (LAYOUTS if repeat % 2 else LAYOUTS[::-1])]
    pending = [(layout, client, rep) for layout, client, rep in schedule
               if not (directory / f"tn2-{layout}_{client}_{rep}.json").exists()]
    for layout, client, repeat in pending:
        trial = f"{layout}_{client}_{repeat}"
        eta = ""
        if completed:
            seconds = (time.monotonic() - started) * (len(pending) - completed) / completed
            eta = f" · còn khoảng {seconds / 60:.0f} phút cho cặp này"
        progress = len(schedule) - len(pending) + completed
        retry(f"{label} · TN2 {progress}/{len(schedule)} đã xong · {trial}{eta}",
              lambda: command(*TN2, "bench", layout, str(client), str(repeat),
                              TN2_ATTEMPT=str(secrets.randbelow(900000) + 100000)))
        completed += 1
    result = summarize(directory, clients)
    save(directory / "tn2-verified-results.json", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", nargs="+", default=["20:16", "20:64", "80:16", "80:64"])
    parser.add_argument("--clients", nargs="+", type=int, choices=(4, 8, 16), default=[4, 8, 16])
    parser.add_argument("--test-count", type=int, default=119)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    if not all(re.fullmatch(r"[1-9]\d*:[1-9]\d*", item) for item in args.pairs) or args.test_count < 1:
        parser.error("Cần W0:W1 và số giao dịch kiểm thử dương")
    pairs = [tuple(map(int, item.split(":"))) for item in args.pairs]
    if len(set(pairs)) != len(pairs) or len(set(args.clients)) != len(args.clients):
        parser.error("Cấu hình bị lặp")
    history_count = max(w0 for w0, _ in pairs)
    offset = history_count + max(w1 for _, w1 in pairs)
    total = offset + args.test_count
    print(f"{pairs} · {args.clients} client · {total} giao dịch đầu vào · "
          f"{len(pairs) * len(args.clients) * 6} lượt đo")
    if args.plan:
        return
    if os.environ.get("TPCC_WAREHOUSES", "2") != "2":
        raise ValueError("Snapshot của đợt này cần TPCC_WAREHOUSES=2")
    ROOT.mkdir(parents=True, exist_ok=True)
    config = ROOT / "config.json"
    args.gateway_version = 2
    if config.exists() and read(config) != vars(args):
        raise ValueError("Cấu hình khác đợt đang lưu. Dùng TPCC_MATRIX_DIR mới.")
    save(config, vars(args))
    if not (ROOT / "started-at").exists():
        save(ROOT / "started-at", str(time.time()))
    status("Kiểm tra cụm CockroachDB, gateway và BenchBase")
    with closing(psycopg2.connect(dsn("defaultdb"))) as conn, conn.cursor() as cur:
        cur.execute("SELECT node_id, locality_raw FROM information_schema.crdb_nodes WHERE is_live = 'YES'")
        if dict(cur.fetchall()) != {1: "site=1", 2: "site=2"}:
            raise RuntimeError("Cần node 1 tại site 1 và node 2 tại site 2")
    container = os.environ.get("TPCC_IN_CONTAINER") == "1"
    if not container:
        command("docker", "exec", "ddbm-postgres-1", "pg_isready", "-U", "benchbase", "-d", "tpcc_smoke")
    jar = ROOT / "benchbase-commits.jar"
    if not container and not jar.exists():
        command("bash", "src/scripts/benchbase_commit_samples.sh", jar.with_suffix(".tmp"))
        jar.with_suffix(".tmp").replace(jar)
    logs, transactions = retry("Thu giao dịch BenchBase", lambda: collect(total))
    os.environ.update(TPCC_TEST_OFFSET=str(offset), TPCC_TEST_COUNT=str(args.test_count))
    for index, (w0, w1) in enumerate(pairs, 1):
        label = f"[{index}/{len(pairs)}] W0={w0}, W1={w1}"
        directory = ROOT / f"w{w0}_{w1}"
        directory.mkdir(exist_ok=True)
        os.environ["TPCC_RESULTS_DIR"] = str(directory)
        if not container and not (directory / jar.name).exists():
            (directory / jar.name).symlink_to(jar)
        source = retry(f"{label} · chia dữ liệu và đo TN1", lambda: initial(
            w0, transactions[:history_count], transactions[history_count:offset], transactions[offset:]))
        tag = retry(f"{label} · triển khai TN2", lambda: setup(directory, source, w1, logs))
        os.environ["TPCC_RUN_TAG"] = tag
        for layout in LAYOUTS:
            # Các cặp cùng W0 có chung dữ liệu trước tối ưu và tập kiểm thử.
            baseline = source / f"{layout}-tn1-routes.json"
            if not baseline.exists():
                retry(f"{label} · kiểm tra TN1 qua gateway {layout}", lambda: command(
                    *TN2, "trace-before", layout, TN2_TRACE_ATTEMPT=str(secrets.randbelow(900000) + 100000)))
                save(baseline, read(directory / baseline.name))
            else:
                save(directory / baseline.name, read(baseline))
            if not (directory / f"{layout}-tn2-routes.json").exists():
                retry(f"{label} · kiểm tra giao dịch {layout}", lambda: command(
                    *TN2, "trace", layout, TN2_TRACE_ATTEMPT=str(secrets.randbelow(900000) + 100000)))
        run_trials(directory, args.clients, label)
        report(pairs, args.clients, args.test_count)
    status(f"Hoàn tất · {ROOT / 'report.md'}")
    finish(ROOT)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        status(f"Dừng do lỗi: {error}")
        if (ROOT / "started-at").exists():
            finish(ROOT)
        raise
