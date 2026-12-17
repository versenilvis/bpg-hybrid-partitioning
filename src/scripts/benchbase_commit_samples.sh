#!/usr/bin/env bash
set -euo pipefail

output="$(realpath -m "${1:?Cần đường dẫn file JAR đầu ra}")"
image="${APP_IMAGE:-ddbm-app:latest}"
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
source="$repo_root/src/benchbase-tpcc/src/main/java/com/oltpbenchmark/api/Worker.java"
tpcc_source="$repo_root/src/benchbase-tpcc/src/main/java/com/oltpbenchmark/benchmarks/tpcc/TPCCWorker.java"
stock_source="$repo_root/src/benchbase-tpcc/src/main/java/com/oltpbenchmark/benchmarks/tpcc/procedures/StockLevel.java"
stock_sql="$repo_root/src/experiments/stock_level_gateway.sql"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT

if [[ "${TPCC_IN_CONTAINER:-}" == 1 ]]; then
    cp /opt/benchbase/benchbase.jar "$work/"
    ln -s /opt/benchbase/lib "$work/lib"
else
    docker run --rm --network none --entrypoint cat "$image" /opt/benchbase/benchbase.jar > "$work/benchbase.jar"
    docker run --rm --network none --entrypoint tar "$image" -C /opt/benchbase -cf - lib | tar -xf - -C "$work"
fi
python3 - "$source" "$work/Worker.java" "$tpcc_source" "$work/TPCCWorker.java" \
    "$stock_source" "$stock_sql" "$work/StockLevel.java" <<'PY'
from pathlib import Path
import sys

source = Path(sys.argv[1]).read_text()
for original, replacement in (
    ("  private final Histogram<TransactionType> txnSuccess",
     "  private boolean committedForMeasurement;\n  private final Histogram<TransactionType> txnSuccess"),
    ("        doWork(configuration.getDatabaseType(), transactionType);",
     "        committedForMeasurement = false;\n        doWork(configuration.getDatabaseType(), transactionType);"),
    ("if (preState == MEASURE && postPhase.getId() == prePhase.getId()) {",
     "if (committedForMeasurement && preState == MEASURE && postPhase.getId() == prePhase.getId()) {"),
    ("          conn.commit();\n\n          break;",
     "          conn.commit();\n          committedForMeasurement = status == TransactionStatus.SUCCESS;\n\n          break;"),
):
    if source.count(original) != 1:
        raise SystemExit(f"Phiên bản BenchBase không khớp ở đoạn: {original}")
    source = source.replace(original, replacement)
Path(sys.argv[2]).write_text(source)
# CockroachDB tự tạo rowid ẩn cho history. JDBC vẫn liệt kê nó là cột thứ 9.
if Path(sys.argv[3]).with_name("TPCCLoader.java").exists():
    loader = Path(sys.argv[3]).with_name("TPCCLoader.java").read_text()
    original = "getInsertStatement(conn, TPCCConstants.TABLENAME_HISTORY)"
    if loader.count(original) != 1:
        raise SystemExit("Không xác định được câu INSERT history trong TPCCLoader")
    insert = ('conn.prepareStatement("INSERT INTO history '
              '(h_c_id,h_c_d_id,h_c_w_id,h_d_id,h_w_id,h_date,h_amount,h_data) '
              'VALUES (?,?,?,?,?,?,?,?)")')
    Path(sys.argv[4]).with_name("TPCCLoader.java").write_text(loader.replace(original, insert))
tpcc = Path(sys.argv[3]).read_text()
for original, replacement in (
    ("private final Random gen = new Random();", "private final Random gen;"),
    ("    super(benchmarkModule, id);",
     "    super(benchmarkModule, id);\n    int seed = configuration.getRandomSeed();\n"
     "    this.gen = seed == -1 ? new Random() : new Random(((long) seed << 32) | id);"),
):
    if tpcc.count(original) != 1:
        raise SystemExit(f"Phiên bản TPCCWorker không khớp ở đoạn: {original}")
    tpcc = tpcc.replace(original, replacement)
Path(sys.argv[4]).write_text(tpcc)
stock = Path(sys.argv[5]).read_text()
start = stock.index("        SELECT COUNT(DISTINCT (S_I_ID)) AS STOCK_COUNT")
formatted = ".formatted(TPCCConstants.TABLENAME_ORDERLINE, TPCCConstants.TABLENAME_STOCK)"
end = stock.index(formatted, start) + len(formatted)
replacement = Path(sys.argv[6]).read_text().strip()
if replacement.count("?") != 6:
    raise SystemExit("Câu StockLevel cần giữ đúng sáu tham số.")
Path(sys.argv[7]).write_text(stock[:start] + replacement + '\n    """' + stock[end:])
PY

compiler=(docker run --rm --network none -u "$(id -u):$(id -g)" -v "$work:/work" -w /work eclipse-temurin:23-jdk)
if [[ "${TPCC_IN_CONTAINER:-}" == 1 ]]; then
    compiler=()
    cd "$work"
fi
"${compiler[@]}" bash -e -c '
    javac -cp "benchbase.jar:lib/*" -d classes *.java
    jar --update --file benchbase.jar -C classes com/oltpbenchmark/api -C classes com/oltpbenchmark/benchmarks/tpcc
'
install -m 0644 "$work/benchbase.jar" "$output"
